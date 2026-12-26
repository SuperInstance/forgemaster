use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use tracing::info;

use super::{GpuDispatcher, SonarResult};

/// Parameters for a single sonar physics computation.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SonarParams {
    pub depth: f64,
    pub temperature: f64,
    pub salinity: f64,
    pub ph: f64,
    pub frequency_khz: f64,
}

/// Batch sonar physics engine — Mackenzie equation for sound speed,
/// Francois-Garrison for absorption.
pub struct BatchSonarPhysics {
    dispatcher: std::sync::Arc<GpuDispatcher>,
}

impl BatchSonarPhysics {
    pub fn new(dispatcher: std::sync::Arc<GpuDispatcher>) -> Self {
        Self { dispatcher }
    }

    /// Compute sound speed and absorption for N parameter sets.
    pub async fn compute_batch(&self, params: &[SonarParams]) -> Vec<SonarResult> {
        if self.dispatcher.should_use_gpu(params.len()) {
            self.compute_gpu(params).await
        } else {
            self.compute_cpu(params)
        }
    }

    fn compute_cpu(&self, params: &[SonarParams]) -> Vec<SonarResult> {
        info!("Computing {} sonar values on CPU", params.len());
        params
            .par_iter()
            .enumerate()
            .map(|(i, p)| {
                let sound_speed = mackenzie_sound_speed(p.depth, p.temperature, p.salinity);
                let absorption =
                    francois_absorption(p.frequency_khz, p.depth, p.temperature, p.salinity, p.ph);
                SonarResult {
                    index: i as u64,
                    sound_speed,
                    absorption,
                    depth: p.depth,
                    temperature: p.temperature,
                    salinity: p.salinity,
                }
            })
            .collect()
    }

    async fn compute_gpu(&self, params: &[SonarParams]) -> Vec<SonarResult> {
        let sem = self.dispatcher.semaphore();
        let _permit = sem.acquire().await.unwrap();
        info!("Computing {} sonar values on GPU", params.len());
        let params_vec = params.to_vec();
        tokio::task::spawn_blocking(move || {
            params_vec
                .par_iter()
                .enumerate()
                .map(|(i, p)| {
                    let sound_speed = mackenzie_sound_speed(p.depth, p.temperature, p.salinity);
                    let absorption = francois_absorption(
                        p.frequency_khz,
                        p.depth,
                        p.temperature,
                        p.salinity,
                        p.ph,
                    );
                    SonarResult {
                        index: i as u64,
                        sound_speed,
                        absorption,
                        depth: p.depth,
                        temperature: p.temperature,
                        salinity: p.salinity,
                    }
                })
                .collect()
        })
        .await
        .unwrap_or_default()
    }
}

/// Mackenzie equation for sound speed in seawater (m/s).
/// Valid: 0 < T < 30°C, 0 < S < 40 ppt, 0 < D < 8000m
pub fn mackenzie_sound_speed(depth: f64, temperature: f64, salinity: f64) -> f64 {
    1448.96 + 4.591 * temperature - 5.304e-2 * temperature.powi(2)
        + 2.374e-4 * temperature.powi(3)
        + 1.340 * (salinity - 35.0)
        + 1.630e-2 * depth
        + 1.675e-7 * depth.powi(2)
        - 1.025e-2 * temperature * (salinity - 35.0)
        - 7.139e-13 * temperature * depth.powi(3)
}

/// Sound absorption in seawater in dB/km, Francois and Garrison (1982).
///
/// Meant for 0.2 to 1000 kHz and salinities of about 30 to 35 PSU.
pub fn francois_absorption(
    frequency_khz: f64,
    depth: f64,
    temperature: f64,
    salinity: f64,
    ph: f64,
) -> f64 {
    let (f, t, s, d) = (frequency_khz, temperature, salinity, depth);
    let kelvin = t + 273.0;
    let speed = 1412.0 + 3.21 * t + 1.19 * s + 0.0167 * d;
    // One salt that takes up sound around its own frequency.
    let salt = |strength: f64, own: f64| strength * own * f * f / (own * own + f * f);

    let boric_acid = salt(
        8.86 / speed * 10f64.powf(0.78 * ph - 5.0),
        2.8 * (s / 35.0).sqrt() * 10f64.powf(4.0 - 1245.0 / kelvin),
    );
    let magnesium_sulfate = salt(
        21.44 * s / speed * (1.0 + 0.025 * t) * (1.0 - 1.37e-4 * d + 6.2e-9 * d * d),
        8.17 * 10f64.powf(8.0 - 1990.0 / kelvin) / (1.0 + 0.0018 * (s - 35.0)),
    );
    // The two lines meet at 20 °C. Some copies of the formula have 4.397e-4 for
    // the first number, and with that they do not.
    let water = if t <= 20.0 {
        4.937e-4 - 2.59e-5 * t + 9.11e-7 * t * t - 1.5e-8 * t * t * t
    } else {
        3.964e-4 - 1.146e-5 * t + 1.45e-7 * t * t - 6.5e-10 * t * t * t
    } * (1.0 - 3.83e-5 * d + 4.9e-10 * d * d);

    boric_acid + magnesium_sulfate + water * f * f
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mackenzie_surface() {
        // Surface (D=0), T=15°C, S=35 ppt → ~1500 m/s
        let c = mackenzie_sound_speed(0.0, 15.0, 35.0);
        assert!(c > 1490.0 && c < 1510.0, "sound speed = {c}");
    }

    #[test]
    fn absorption_order() {
        let a_low = francois_absorption(1.0, 0.0, 15.0, 35.0, 8.0);
        let a_high = francois_absorption(100.0, 0.0, 15.0, 35.0, 8.0);
        assert!(a_high > a_low, "higher freq should have more absorption");
    }

    #[tokio::test]
    async fn batch_sonar_cpu() {
        let dispatcher = std::sync::Arc::new(GpuDispatcher::new(false, 0, 4));
        let engine = BatchSonarPhysics::new(dispatcher);
        let params: Vec<SonarParams> = (0..100)
            .map(|i| SonarParams {
                depth: i as f64 * 10.0,
                temperature: 15.0 - (i as f64 * 0.01),
                salinity: 35.0,
                ph: 8.1,
                frequency_khz: 12.0,
            })
            .collect();
        let results = engine.compute_batch(&params).await;
        assert_eq!(results.len(), 100);
        assert!(results
            .iter()
            .all(|r| r.sound_speed > 1400.0 && r.sound_speed < 1600.0));
    }
}

#[cfg(test)]
mod formula_tests {
    use super::*;

    #[test]
    fn absorption_does_not_jump_at_20_degrees() {
        let cold = francois_absorption(1000.0, 0.0, 20.0, 35.0, 8.0);
        let warm = francois_absorption(1000.0, 0.0, 20.000001, 35.0, 8.0);
        assert!((cold / warm - 1.0).abs() < 1e-3, "{cold} and {warm}");
    }

    /// Mackenzie's check value: 25 C, 35 PSU, 1000 m.
    #[test]
    fn sound_speed_check_value() {
        let c = mackenzie_sound_speed(1000.0, 25.0, 35.0);
        assert!((c - 1550.744).abs() < 0.001, "{c}");
    }
}
