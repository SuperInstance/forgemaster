use axum::extract::{DefaultBodyLimit, Request, State, WebSocketUpgrade};
use axum::http::{header, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::Json;
use serde::{Deserialize, Serialize};
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;
use tower_http::trace::TraceLayer;

use crate::config::ThorConfig;
use crate::cuda::solver::{BatchCspSolver, CspInstance};
use crate::cuda::sonar::{BatchSonarPhysics, SonarParams};
use crate::cuda::GpuDispatcher;
use crate::fleet::FleetHandle;
use crate::plato::PlatoHandle;
use crate::vm::ThorVm;

// ── Request/Response types ───────────────────────────────────────

#[derive(Debug, Deserialize)]
pub struct CompileRequest {
    pub spec: serde_json::Value,
}

#[derive(Debug, Serialize)]
pub struct CompileResponse {
    pub bytecode: Vec<u8>,
    pub instruction_count: usize,
}

#[derive(Debug, Deserialize)]
pub struct VerifyRequest {
    pub claim: serde_json::Value,
    pub evidence: Vec<serde_json::Value>,
}

#[derive(Debug, Serialize)]
pub struct VerifyResponse {
    pub verified: bool,
    pub confidence: f64,
    pub details: String,
}

#[derive(Debug, Deserialize)]
pub struct ExecuteRequest {
    pub bytecode: Vec<u8>,
}

#[derive(Debug, Serialize)]
pub struct ExecuteResponse {
    pub result: crate::vm::VmResult,
}

#[derive(Debug, Deserialize)]
pub struct BatchSolveRequest {
    pub instances: Vec<CspInstance>,
}

#[derive(Debug, Serialize)]
pub struct BatchSolveResponse {
    pub solutions: Vec<crate::cuda::CspSolution>,
    pub total: usize,
    pub gpu_used: bool,
}

#[derive(Debug, Deserialize)]
pub struct BatchSonarRequest {
    pub params: Vec<SonarParams>,
}

#[derive(Debug, Serialize)]
pub struct BatchSonarResponse {
    pub results: Vec<crate::cuda::SonarResult>,
    pub total: usize,
    pub gpu_used: bool,
}

#[derive(Debug, Serialize)]
pub struct StatusResponse {
    pub node_id: String,
    pub gpu_available: bool,
    pub gpu_memory_mb: u32,
    pub total_instructions: u64,
    pub uptime_secs: u64,
    pub pipeline_committed: u64,
}

// ── App state ────────────────────────────────────────────────────

#[derive(Clone)]
pub struct AppState {
    pub config: Arc<ThorConfig>,
    pub vm: Arc<ThorVm>,
    pub gpu: Arc<GpuDispatcher>,
    pub plato: Arc<PlatoHandle>,
    pub fleet: Arc<FleetHandle>,
    pub start_time: std::time::Instant,
    pub pipeline_committed: Arc<std::sync::atomic::AtomicU64>,
}

// ── Router ───────────────────────────────────────────────────────

/// The largest request body that is read.
const MAX_BODY: usize = 1 << 20;
/// The longest a request, or a silent stream, is waited for.
const MAX_WAIT: Duration = Duration::from_secs(30);
/// The shortest token that is accepted.
pub const TOKEN_LENGTH: usize = 16;

/// No token is fine as long as only this machine can reach the server.
pub fn check_token(addr: SocketAddr, token: Option<String>) -> Result<Option<String>, String> {
    match token.filter(|t| !t.is_empty()) {
        Some(t) if t.len() < TOKEN_LENGTH || !t.bytes().all(|b| b.is_ascii_graphic()) => Err(
            format!("THOR_TOKEN needs at least {TOKEN_LENGTH} visible ASCII characters"),
        ),
        None if !addr.ip().is_loopback() => Err(format!(
            "{addr} can be reached from other machines, so set THOR_TOKEN"
        )),
        token => Ok(token),
    }
}

/// The routes without any check of who calls. See [`require_token`].
pub fn router(state: AppState) -> axum::Router {
    axum::Router::new()
        .route("/compile", post(compile))
        .route("/verify", post(verify))
        .route("/execute", post(execute))
        .route("/batch-solve", post(batch_solve))
        .route("/batch-sonar", post(batch_sonar))
        .route("/status", get(status))
        .route("/metrics", get(metrics))
        .route("/stream", get(ws_stream))
        .layer(DefaultBodyLimit::max(MAX_BODY))
        .layer(middleware::from_fn(time_limit))
        .layer(TraceLayer::new_for_http())
        .with_state(state)
}

/// Ask for `Authorization: Bearer <token>` on every route.
pub fn require_token(router: axum::Router, token: &str) -> axum::Router {
    let wanted: Arc<str> = format!("Bearer {token}").into();
    router.layer(middleware::from_fn(move |request: Request, next: Next| {
        let wanted = wanted.clone();
        async move {
            let sent = request.headers().get(header::AUTHORIZATION);
            if same(sent.map_or(&b""[..], |v| v.as_bytes()), wanted.as_bytes()) {
                next.run(request).await
            } else {
                let ask = [(header::WWW_AUTHENTICATE, "Bearer")];
                (StatusCode::UNAUTHORIZED, ask).into_response()
            }
        }
    }))
}

/// Compare without telling by the time it takes how much was right.
fn same(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0, |all, (x, y)| all | (x ^ y)) == 0
}

async fn time_limit(request: Request, next: Next) -> Response {
    match tokio::time::timeout(MAX_WAIT, next.run(request)).await {
        Ok(response) => response,
        Err(_) => StatusCode::REQUEST_TIMEOUT.into_response(),
    }
}

// ── Handlers ─────────────────────────────────────────────────────

/// Not implemented: there is no compiler from a spec to bytecode.
async fn compile(Json(_req): Json<CompileRequest>) -> (StatusCode, &'static str) {
    (StatusCode::NOT_IMPLEMENTED, "compile is not implemented\n")
}

/// Not implemented: nothing here can check a claim against evidence.
async fn verify(Json(_req): Json<VerifyRequest>) -> (StatusCode, &'static str) {
    (
        StatusCode::NOT_IMPLEMENTED,
        "verify is not implemented; the claim is not verified\n",
    )
}

async fn execute(
    State(s): State<AppState>,
    Json(req): Json<ExecuteRequest>,
) -> Json<ExecuteResponse> {
    let result = s.vm.execute(&req.bytecode).await;
    Json(ExecuteResponse { result })
}

async fn batch_solve(
    State(s): State<AppState>,
    Json(req): Json<BatchSolveRequest>,
) -> Json<BatchSolveResponse> {
    let solver = BatchCspSolver::new(s.gpu.clone());
    let solutions = solver.solve_batch(&req.instances).await;
    let total = solutions.len();
    Json(BatchSolveResponse {
        solutions,
        total,
        // There is no CUDA code yet.
        gpu_used: false,
    })
}

async fn batch_sonar(
    State(s): State<AppState>,
    Json(req): Json<BatchSonarRequest>,
) -> Json<BatchSonarResponse> {
    let engine = BatchSonarPhysics::new(s.gpu.clone());
    let results = engine.compute_batch(&req.params).await;
    let total = results.len();
    Json(BatchSonarResponse {
        results,
        total,
        // There is no CUDA code yet.
        gpu_used: false,
    })
}

async fn status(State(s): State<AppState>) -> Json<StatusResponse> {
    Json(StatusResponse {
        node_id: s.config.node_id.clone(),
        // What the configuration says. No code here uses a GPU yet.
        gpu_available: s.gpu.should_use_gpu(1_000_000),
        gpu_memory_mb: s.gpu.gpu_memory_mb(),
        total_instructions: s.vm.total_instructions(),
        uptime_secs: s.start_time.elapsed().as_secs(),
        pipeline_committed: s
            .pipeline_committed
            .load(std::sync::atomic::Ordering::Relaxed),
    })
}

async fn metrics(State(s): State<AppState>) -> String {
    // Prometheus text format
    let instructions = s.vm.total_instructions();
    let uptime = s.start_time.elapsed().as_secs();
    let committed = s
        .pipeline_committed
        .load(std::sync::atomic::Ordering::Relaxed);
    format!(
        "# HELP flux_thor_instructions_total Total instructions executed\n\
         # TYPE flux_thor_instructions_total counter\n\
         flux_thor_instructions_total {instructions}\n\
         # HELP flux_thor_uptime_seconds Uptime in seconds\n\
         # TYPE flux_thor_uptime_seconds gauge\n\
         flux_thor_uptime_seconds {uptime}\n\
         # HELP flux_thor_pipeline_committed_total Pipeline items committed\n\
         # TYPE flux_thor_pipeline_committed_total counter\n\
         flux_thor_pipeline_committed_total {committed}\n"
    )
}

async fn ws_stream(ws: WebSocketUpgrade) -> impl IntoResponse {
    ws.max_message_size(64 * 1024).on_upgrade(handle_socket)
}

async fn handle_socket(mut socket: axum::extract::ws::WebSocket) {
    use axum::extract::ws::Message;
    while let Ok(Some(msg)) = tokio::time::timeout(MAX_WAIT, socket.recv()).await {
        match msg {
            Ok(Message::Text(t)) => {
                let reply = format!("echo: {t}");
                if socket.send(Message::Text(reply)).await.is_err() {
                    break;
                }
            }
            Ok(Message::Close(_)) => break,
            _ => {}
        }
    }
}
