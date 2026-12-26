use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use tracing::{debug, trace, warn};
use uuid::Uuid;

use crate::cuda::GpuDispatcher;
use crate::fleet::FleetHandle;
use crate::opcode::{Instruction, Opcode, ThorOpcode};
use crate::plato::PlatoHandle;

// ── Value type ───────────────────────────────────────────────────

#[derive(Debug, Clone, Serialize, Deserialize)]
pub enum Value {
    F64(f64),
    I64(i64),
    Bool(bool),
    Str(String),
    Bytes(Vec<u8>),
    Nil,
}

impl Value {
    pub fn as_f64(&self) -> Option<f64> {
        match self {
            Value::F64(v) => Some(*v),
            Value::I64(v) => Some(*v as f64),
            _ => None,
        }
    }

    pub fn as_i64(&self) -> Option<i64> {
        match self {
            Value::I64(v) => Some(*v),
            Value::F64(v) => Some(*v as i64),
            _ => None,
        }
    }

    pub fn as_bool(&self) -> Option<bool> {
        match self {
            Value::Bool(v) => Some(*v),
            _ => None,
        }
    }
}

// ── Execution trace ──────────────────────────────────────────────

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TraceEntry {
    pub pc: usize,
    pub opcode: u8,
    pub mnemonic: String,
    pub timestamp_ns: u64,
    pub stack_depth: usize,
}

// ── Execution result ─────────────────────────────────────────────

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VmResult {
    pub id: Uuid,
    pub status: VmStatus,
    pub stack: Vec<Value>,
    pub trace: Vec<TraceEntry>,
    pub metrics: ExecutionMetrics,
    /// Why the status is `Error` or `Timeout`.
    #[serde(default)]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum VmStatus {
    Ok,
    Halted,
    Error,
    Timeout,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ExecutionMetrics {
    pub instructions_executed: u64,
    pub elapsed_ns: u64,
    pub gpu_offloads: u64,
    pub parallel_branches: u64,
    pub peak_stack_depth: usize,
}

// ── Parallel branch result ───────────────────────────────────────

// ── VM configuration ─────────────────────────────────────────────

#[derive(Debug, Clone)]
pub struct VmConfig {
    pub max_stack: usize,
    pub max_trace: usize,
    pub trace_enabled: bool,
    pub parallel_threshold: usize,
    pub gpu_threshold: usize,
    pub max_instructions: u64,
}

impl Default for VmConfig {
    fn default() -> Self {
        Self {
            max_stack: 65536,
            max_trace: 10_000,
            trace_enabled: true,
            parallel_threshold: 4,
            gpu_threshold: 256,
            max_instructions: 100_000,
        }
    }
}

// ── The VM ───────────────────────────────────────────────────────

// Kept for the opcodes that are not implemented yet.
#[allow(dead_code)]
pub struct ThorVm {
    config: VmConfig,
    gpu: Arc<GpuDispatcher>,
    plato: Arc<PlatoHandle>,
    fleet: Arc<FleetHandle>,
    total_executed: AtomicU64,
}

impl ThorVm {
    pub fn new(
        config: VmConfig,
        gpu: Arc<GpuDispatcher>,
        plato: Arc<PlatoHandle>,
        fleet: Arc<FleetHandle>,
    ) -> Self {
        Self {
            config,
            gpu,
            plato,
            fleet,
            total_executed: AtomicU64::new(0),
        }
    }

    /// Run a program. Only a program that reaches HALT or EXTENDED_END ends
    /// `Halted`. Anything it cannot do is `Error`, and a program that runs past
    /// `max_instructions` is `Timeout`. `Ok` is no longer returned.
    pub async fn execute(&self, bytecode: &[u8]) -> VmResult {
        let id = Uuid::new_v4();
        let start = Instant::now();
        let mut run = Run {
            stack: Vec::with_capacity(256),
            trace: Vec::new(),
            executed: 0,
            peak_stack: 0,
        };

        let (status, error) = match self.run(bytecode, &mut run) {
            Ok(()) => (VmStatus::Halted, None),
            Err((status, reason)) => {
                warn!("FLUX program stopped: {reason}");
                (status, Some(reason))
            }
        };

        self.total_executed
            .fetch_add(run.executed, Ordering::Relaxed);

        VmResult {
            id,
            status,
            stack: run.stack,
            trace: run.trace,
            metrics: ExecutionMetrics {
                instructions_executed: run.executed,
                elapsed_ns: start.elapsed().as_nanos() as u64,
                gpu_offloads: 0,
                parallel_branches: 0,
                peak_stack_depth: run.peak_stack,
            },
            error,
        }
    }

    fn run(&self, code: &[u8], run: &mut Run) -> Result<(), (VmStatus, String)> {
        let mut pc: usize = 0;
        loop {
            if pc >= code.len() {
                return Err(fault(pc, "the program ended without HALT"));
            }
            if run.executed >= self.config.max_instructions {
                return Err((VmStatus::Timeout, "instruction limit reached".into()));
            }
            let op_byte = code[pc];
            let inst =
                Instruction::from_byte(op_byte).ok_or_else(|| fault(pc, "unknown opcode"))?;

            if self.config.trace_enabled && run.trace.len() < self.config.max_trace {
                let ts = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .unwrap_or_default()
                    .as_nanos() as u64;
                run.trace.push(TraceEntry {
                    pc,
                    opcode: op_byte,
                    mnemonic: inst.to_string(),
                    timestamp_ns: ts,
                    stack_depth: run.stack.len(),
                });
            }
            run.executed += 1;

            match self.step(code, pc, inst, &mut run.stack) {
                Ok(Some(next)) => pc = next,
                Ok(None) => return Ok(()),
                Err(reason) => return Err(fault(pc, reason)),
            }

            run.peak_stack = run.peak_stack.max(run.stack.len());
            if run.stack.len() > self.config.max_stack {
                return Err(fault(pc, "stack overflow"));
            }
        }
    }

    /// One instruction. Gives the next position, or `None` to stop.
    fn step(
        &self,
        code: &[u8],
        pc: usize,
        inst: Instruction,
        stack: &mut Vec<Value>,
    ) -> Result<Option<usize>, &'static str> {
        let Instruction::Base(op) = inst else {
            return match inst {
                Instruction::Thor(ThorOpcode::ExtendedEnd) => Ok(None),
                _ => Err("this opcode is not implemented"),
            };
        };
        let next = pc + 1;
        match op {
            Opcode::Nop => {}
            Opcode::Push => {
                let value = f64::from_be_bytes(operand(code, pc)?);
                if !value.is_finite() {
                    return Err("PUSH of a value that is not finite");
                }
                stack.push(Value::F64(value));
                return Ok(Some(pc + 9));
            }
            Opcode::Pop => {
                pop(stack)?;
            }
            Opcode::Dup => {
                let top = stack.last().cloned().ok_or("stack underflow")?;
                stack.push(top);
            }
            Opcode::Swap => {
                let len = stack.len();
                if len < 2 {
                    return Err("stack underflow");
                }
                stack.swap(len - 1, len - 2);
            }
            Opcode::Load => {
                let index = u32::from_be_bytes(operand(code, pc)?) as usize;
                let value = stack.get(index).cloned().ok_or("LOAD outside the stack")?;
                stack.push(value);
                return Ok(Some(pc + 5));
            }
            Opcode::Store => {
                let index = u32::from_be_bytes(operand(code, pc)?) as usize;
                let value = pop(stack)?;
                *stack.get_mut(index).ok_or("STORE outside the stack")? = value;
                return Ok(Some(pc + 5));
            }
            Opcode::Add => binop(stack, |a, b| a + b)?,
            Opcode::Sub => binop(stack, |a, b| a - b)?,
            Opcode::Mul => binop(stack, |a, b| a * b)?,
            Opcode::Div => binop(stack, |a, b| a / b)?,
            Opcode::Mod => binop(stack, |a, b| a % b)?,
            Opcode::Neg => {
                let value = number(stack)?;
                stack.push(Value::F64(-value));
            }
            Opcode::And | Opcode::Or => {
                let (b, a) = (boolean(stack)?, boolean(stack)?);
                let out = if op == Opcode::And { a && b } else { a || b };
                stack.push(Value::Bool(out));
            }
            Opcode::Not => {
                let value = boolean(stack)?;
                stack.push(Value::Bool(!value));
            }
            Opcode::Eq => cmpop(stack, close)?,
            Opcode::Ne => cmpop(stack, |a, b| !close(a, b))?,
            Opcode::Lt => cmpop(stack, |a, b| a < b)?,
            Opcode::Le => cmpop(stack, |a, b| a <= b)?,
            Opcode::Gt => cmpop(stack, |a, b| a > b)?,
            Opcode::Ge => cmpop(stack, |a, b| a >= b)?,
            Opcode::Jmp => return jump(code, pc).map(Some),
            Opcode::Jz | Opcode::Jnz => {
                let target = jump(code, pc)?;
                let taken = boolean(stack)? == (op == Opcode::Jnz);
                return Ok(Some(if taken { target } else { pc + 5 }));
            }
            Opcode::Call => {
                let target = u32::from_be_bytes(operand(code, pc)?) as usize;
                stack.push(Value::I64((pc + 5) as i64));
                return Ok(Some(target));
            }
            Opcode::Ret => {
                return match pop(stack)? {
                    Value::I64(back) => usize::try_from(back)
                        .map(Some)
                        .map_err(|_| "bad return address"),
                    _ => Err("RET without a return address"),
                };
            }
            Opcode::Halt => return Ok(None),
            Opcode::Assert => {
                if !boolean(stack)? {
                    return Err("assertion failed");
                }
            }
            Opcode::Constrain | Opcode::Propagate | Opcode::Solve | Opcode::Verify => {
                return Err("this opcode is not implemented");
            }
            Opcode::Print => debug!("FLUX print: {:?}", stack.last()),
            Opcode::Debug => trace!("FLUX debug — stack depth: {}", stack.len()),
        }
        Ok(Some(next))
    }

    /// Execute N independent FLUX programs in parallel via tokio + rayon.
    pub async fn execute_batch(&self, programs: &[Vec<u8>]) -> Vec<VmResult> {
        let futures: Vec<_> = programs.iter().map(|bc| self.execute(bc)).collect();
        let mut results = Vec::with_capacity(futures.len());
        for f in futures {
            results.push(f.await);
        }
        results
    }

    /// Total instructions executed across all invocations.
    pub fn total_instructions(&self) -> u64 {
        self.total_executed.load(Ordering::Relaxed)
    }
}
struct Run {
    stack: Vec<Value>,
    trace: Vec<TraceEntry>,
    executed: u64,
    peak_stack: usize,
}

fn fault(pc: usize, reason: &str) -> (VmStatus, String) {
    (VmStatus::Error, format!("{reason} at pc={pc}"))
}

fn operand<const N: usize>(code: &[u8], pc: usize) -> Result<[u8; N], &'static str> {
    code.get(pc + 1..pc + 1 + N)
        .and_then(|bytes| bytes.try_into().ok())
        .ok_or("the program ends inside an instruction")
}

/// The target of a relative jump.
fn jump(code: &[u8], pc: usize) -> Result<usize, &'static str> {
    let offset = i32::from_be_bytes(operand(code, pc)?);
    usize::try_from(pc as i64 + i64::from(offset))
        .ok()
        .filter(|&target| target < code.len())
        .ok_or("jump outside the program")
}

fn pop(stack: &mut Vec<Value>) -> Result<Value, &'static str> {
    stack.pop().ok_or("stack underflow")
}

fn number(stack: &mut Vec<Value>) -> Result<f64, &'static str> {
    pop(stack)?.as_f64().ok_or("a number was expected")
}

fn boolean(stack: &mut Vec<Value>) -> Result<bool, &'static str> {
    pop(stack)?.as_bool().ok_or("a true or false was expected")
}

/// Equal up to rounding.
fn close(a: f64, b: f64) -> bool {
    (a - b).abs() <= 1e-9 * a.abs().max(b.abs()).max(1.0)
}

fn binop(stack: &mut Vec<Value>, f: impl Fn(f64, f64) -> f64) -> Result<(), &'static str> {
    let (b, a) = (number(stack)?, number(stack)?);
    let out = f(a, b);
    if !out.is_finite() {
        return Err("the result is not a finite number");
    }
    stack.push(Value::F64(out));
    Ok(())
}

fn cmpop(stack: &mut Vec<Value>, f: impl Fn(f64, f64) -> bool) -> Result<(), &'static str> {
    let (b, a) = (number(stack)?, number(stack)?);
    stack.push(Value::Bool(f(a, b)));
    Ok(())
}
