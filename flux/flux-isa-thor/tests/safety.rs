use flux_isa_thor::cuda::solver::{BatchCspSolver, ConstraintRelation, CspConstraint, CspInstance};
use flux_isa_thor::cuda::sonar::{BatchSonarPhysics, SonarParams};
use flux_isa_thor::cuda::GpuDispatcher;
use flux_isa_thor::fleet::{FleetHandle, FleetNode, NodeRole, NodeStatus};
use flux_isa_thor::plato::{cache::TileCache, client::PlatoClient, PlatoHandle};
use flux_isa_thor::vm::{ThorVm, VmConfig, VmStatus};
use std::sync::Arc;

fn vm() -> ThorVm {
    let client = Arc::new(PlatoClient::new(
        "http://localhost:1",
        1,
        std::time::Duration::from_secs(1),
    ));
    let cache = Arc::new(tokio::sync::RwLock::new(TileCache::new(1)));
    let fleet = Arc::new(FleetHandle::new(FleetNode {
        id: "t".into(),
        hostname: "t".into(),
        role: NodeRole::Thor,
        gpu_available: false,
        gpu_memory_mb: 0,
        status: NodeStatus::Online,
        last_heartbeat: 0,
    }));
    ThorVm::new(
        VmConfig::default(),
        Arc::new(GpuDispatcher::new(false, 0, 1)),
        Arc::new(PlatoHandle::new(client, cache)),
        fleet,
    )
}

fn push(x: f64) -> Vec<u8> {
    [&[0x01u8][..], &x.to_be_bytes()].concat()
}

#[tokio::test]
async fn call_returns_to_the_next_instruction() {
    // 0: CALL 6; 5: HALT; 6: RET
    let out = vm().execute(&[0x43, 0, 0, 0, 6, 0x45, 0x44]).await;
    assert_eq!(out.status, VmStatus::Halted, "{:?}", out.stack);
    assert_eq!(out.metrics.instructions_executed, 3);
}

#[tokio::test]
async fn an_endless_loop_stops() {
    let run = async { vm().execute(&[0x40, 0, 0, 0, 0]).await };
    let out = tokio::time::timeout(std::time::Duration::from_secs(20), run)
        .await
        .unwrap();
    assert_eq!(out.status, VmStatus::Timeout);
}

#[tokio::test]
async fn what_cannot_be_done_is_an_error() {
    let mut programs: Vec<Vec<u8>> = [
        0x51, 0x52, 0x53, 0x54, 0x80, 0x81, 0x82, 0x83, 0x84, 0x85, 0x86,
    ]
    .iter()
    .map(|&op| vec![op, 0, 0, 0, 1, 0x45])
    .collect();
    programs.extend([
        vec![],
        vec![0x00],
        vec![0x02, 0x45],
        vec![0x10, 0x45],
        vec![0x41, 0, 0, 0, 5, 0x45],
        vec![0x40, 0, 0, 0, 100],
        vec![0x44, 0x45],
        [push(f64::NAN), vec![0x45]].concat(),
        [push(1.0), push(0.0), vec![0x13, 0x45]].concat(),
    ]);
    for p in programs {
        // Each yields to the same rule: never Ok or Halted.
        let run = tokio::time::timeout(std::time::Duration::from_secs(5), async {
            vm().execute(&p).await
        });
        assert_eq!(run.await.unwrap().status, VmStatus::Error, "{p:?}");
    }
}

fn instance(relation: ConstraintRelation, params: Vec<f64>, domains: Vec<Vec<f64>>) -> CspInstance {
    let n = domains.len();
    CspInstance {
        id: 1,
        variables: (0..n).map(|i| format!("v{i}")).collect(),
        domains,
        constraints: vec![CspConstraint {
            var_indices: (0..n).collect(),
            relation,
            params,
        }],
    }
}

#[tokio::test]
async fn solver_answers_are_real() {
    use ConstraintRelation::*;
    let solver = BatchCspSolver::new(Arc::new(GpuDispatcher::new(false, 0, 1)));
    let sum = instance(SumEquals, vec![300.3], vec![vec![100.1], vec![200.2]]);
    assert!(solver.solve_batch(&[sum]).await[0].satisfied);
    let mut short = instance(Equal, vec![], vec![vec![1.0]]);
    short.domains.clear();
    for bad in [
        instance(Custom(1), vec![], vec![vec![1.0]]),
        instance(LessThan, vec![], vec![vec![1.0]]),
        instance(NotEqual, vec![], vec![vec![1.0], vec![2.0], vec![1.0]]),
        instance(Equal, vec![], vec![]),
        short,
    ] {
        assert!(!solver.solve_batch(&[bad]).await[0].satisfied);
    }
}

/// Ainslie and McColm (1998), pH 8: another fit of the same measurements.
fn ainslie_mccolm(f: f64, t: f64, s: f64, depth: f64) -> f64 {
    let z = depth / 1000.0;
    let f1 = 0.78 * (s / 35.0).sqrt() * (t / 26.0).exp();
    let f2 = 42.0 * (t / 17.0).exp();
    let part = |own: f64| own * f * f / (own * own + f * f);
    0.106 * part(f1)
        + 0.52 * (1.0 + t / 43.0) * (s / 35.0) * part(f2) * (-z / 6.0).exp()
        + 0.00049 * f * f * (-(t / 27.0 + z / 17.0)).exp()
}

#[tokio::test]
async fn sonar_agrees_with_an_independent_formula() {
    let engine = BatchSonarPhysics::new(Arc::new(GpuDispatcher::new(false, 0, 1)));
    let mut params = Vec::new();
    for frequency_khz in [1.0, 3.0, 10.0, 30.0, 50.0, 100.0, 200.0, 500.0, 1000.0] {
        for temperature in [0.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0] {
            for salinity in [30.0, 35.0] {
                for depth in [0.0, 100.0, 1000.0, 3000.0] {
                    params.push(SonarParams {
                        depth,
                        temperature,
                        salinity,
                        ph: 8.0,
                        frequency_khz,
                    });
                }
            }
        }
    }
    for (p, r) in params.iter().zip(engine.compute_batch(&params).await) {
        let there = ainslie_mccolm(p.frequency_khz, p.temperature, p.salinity, p.depth);
        assert!(
            (r.absorption / there - 1.0).abs() < 0.11,
            "{p:?}: {} {there}",
            r.absorption
        );
    }
}
