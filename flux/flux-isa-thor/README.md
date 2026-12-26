# flux-isa-thor ⚒️

**FLUX ISA runtime for edge machines** — bytecode VM, batch CSP solving and sonar physics over HTTP.

## Read this first

- There is no CUDA code. Every batch runs on the CPU, and `gpu_used` is false.
- `/compile` and `/verify` answer 501: not implemented.
- The CSP and Thor opcodes are not implemented and stop the program with an error. Only EXTENDED_END works.
- A program must end with HALT or EXTENDED_END. It may run 100,000 instructions.
- The fleet, pipeline and PLATO sections describe parts that are unfinished.

## Install

```bash
cargo install flux-isa-thor
```

The newest version number: see crates.io.

## Version history

See [CHANGELOG.md](CHANGELOG.md).

## Who can connect

The server listens on 127.0.0.1:8080, this machine only. Another address needs `THOR_TOKEN` of at least 16 characters, sent as `Authorization: Bearer <token>`. The connection is not encrypted. Request bodies are limited to 1 MB and requests to 30 seconds.

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│                    flux-isa-thor                         │
├─────────────────────────────────────────────────────────┤
│  Axum HTTP Server                                        │
│  /compile /verify /execute /batch-solve /batch-sonar    │
│  /status /metrics /stream (WS)                          │
├─────────────────────────────────────────────────────────┤
│  5-Stage Pipeline: INGEST → VALIDATE → COMPILE →        │
│                    EXECUTE → COMMIT                     │
├──────────────┬──────────────┬───────────────────────────┤
│  ThorVM      │  CUDA Layer  │  Fleet Coordinator        │
│  43 opcodes  │  Batch CSP   │  I2I Protocol             │
│  Parallel    │  Batch Sonar │  Task Queue               │
│  Branch/Reduce│ GPU Dispatch │ Heartbeat                 │
├──────────────┴──────────────┴───────────────────────────┤
│  PLATO Client (HTTP + Cache + Pathfinder)               │
└─────────────────────────────────────────────────────────┘
```

## Opcodes

### Base ISA (35 opcodes)

| Range | Category | Opcodes |
|-------|----------|---------|
| 0x00–0x06 | Stack | NOP, PUSH, POP, DUP, SWAP, LOAD, STORE |
| 0x10–0x15 | Arithmetic | ADD, SUB, MUL, DIV, MOD, NEG |
| 0x20–0x22 | Logic | AND, OR, NOT |
| 0x30–0x35 | Comparison | EQ, NE, LT, LE, GT, GE |
| 0x40–0x45 | Control Flow | JMP, JZ, JNZ, CALL, RET, HALT |
| 0x50–0x54 | CSP | ASSERT, CONSTRAIN, PROPAGATE, SOLVE, VERIFY |
| 0x60–0x61 | I/O | PRINT, DEBUG |

### Thor Extensions (8 opcodes)

| Code | Opcode | Description |
|------|--------|-------------|
| 0x80 | PARALLEL_BRANCH | Fan-out to N parallel execution paths |
| 0x81 | REDUCE | Merge parallel results with reduction op |
| 0x82 | GPU_COMPILE | Compile current bytecode to CUDA kernel |
| 0x83 | BATCH_SOLVE | Solve N CSP instances on the CPU |
| 0x84 | SONAR_BATCH | Batch sonar physics on the CPU |
| 0x85 | TILE_COMMIT | Commit verified result to PLATO |
| 0x86 | PATHFIND | Traverse PLATO knowledge graph |
| 0x87 | EXTENDED_END | End of extended opcode sequence |

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | `/compile` | Not implemented (501) |
| POST | `/verify` | Not implemented (501) |
| POST | `/execute` | Execute FLUX bytecode |
| POST | `/batch-solve` | Batch CSP solve on the CPU |
| POST | `/batch-sonar` | Batch sonar physics on the CPU |
| GET | `/status` | Node status with GPU metrics |
| GET | `/metrics` | Prometheus metrics |
| WS | `/stream` | Echoes text back |

## Quick Start

```bash
# Build
cargo build --release

# Run with defaults
./target/release/flux-isa-thor

# Run with config file
./target/release/flux-isa-thor thor.toml

# Environment overrides
THOR_NODE_ID=thor-1 \
THOR_LISTEN_ADDR=127.0.0.1:8080 \
THOR_PLATO_URL=http://plato:3000 \
THOR_GPU_AVAILABLE=true \
THOR_GPU_MEMORY_MB=262144 \
./target/release/flux-isa-thor
```

## Configuration

```toml
node_id = "thor-1"
listen_addr = "127.0.0.1:8080"
plato_url = "http://plato:3000"
gpu_available = true
gpu_memory_mb = 262144
max_concurrent_kernels = 4
fleet_peers = ["http://thor-2:8080", "http://thor-3:8080"]
pipeline_channel_capacity = 1024
pipeline_batch_size = 64
pipeline_max_concurrent_execute = 8
checkpoint_interval_secs = 60
heartbeat_interval_secs = 30
plato_max_concurrent = 16
cache_max_entries = 100000
vm_max_stack = 65536
```

## Batch solver and sonar

Both run on the CPU with Rayon. The solver is plain backtracking and gives up after 200,000 tries for one instance, with `error` set. Sound speed uses Mackenzie (1981) and absorption Francois and Garrison (1982); the tests compare absorption with Ainslie and McColm (1998).

## Fleet Coordination

### I2I Protocol

Instance-to-Instance messages for fleet coordination:

| Type | Purpose |
|------|---------|
| TASK | Task assignment to fleet nodes |
| STATUS | Heartbeat / status update |
| CHECKPOINT | Intermediate progress report |
| BLOCKER | Node needs help or input |
| DELIVERABLE | Completed work product |

### FleetCoordinator

- Priority-based task queue with deadline awareness
- Automatic task assignment to available nodes
- 30-second heartbeat broadcasts
- Result aggregation from multiple nodes

## PLATO Integration

- Async HTTP client with connection pooling
- Local in-memory tile cache (100K entries, LRU eviction)
- Background sync daemon (configurable interval)
- Pathfinder: BFS traversal of knowledge graph with confidence weighting
- Batch tile submission (1000+ tiles per API call)
- Gate-aware retry with softened language on rejection

## Pipeline

5-stage streaming pipeline with backpressure:

```
INGEST → VALIDATE → COMPILE → EXECUTE → COMMIT
  (ch)     (ch)       (ch)      (ch)     (counter)
```

- Bounded channels prevent memory blowout
- EXECUTE stage has semaphore-limited concurrency
- Metrics per stage: throughput, errors, latency
- Checkpoint for crash recovery

## Jetson Thor Deployment

```bash
# Cross-compile for aarch64
rustup target add aarch64-unknown-linux-gnu
cargo build --release --target aarch64-unknown-linux-gnu

# Deploy
scp target/aarch64-unknown-linux-gnu/release/flux-isa-thor thor:/usr/local/bin/
scp thor.toml thor:/etc/flux-isa-thor/

# systemd service
cat > /etc/systemd/system/flux-isa-thor.service << 'EOF'
[Unit]
Description=FLUX ISA Thor Runtime
After=network.target

[Service]
ExecStart=/usr/local/bin/flux-isa-thor /etc/flux-isa-thor/thor.toml
Restart=always
Environment=THOR_GPU_AVAILABLE=true
Environment=THOR_GPU_MEMORY_MB=262144

[Install]
WantedBy=multi-user.target
EOF
```

## Performance Tuning

| Parameter | Default | Jetson Thor | Data Center GPU |
|-----------|---------|-------------|-----------------|
| `pipeline_max_concurrent_execute` | 8 | 16 | 64 |
| `max_concurrent_kernels` | 4 | 8 | 16 |
| `pipeline_batch_size` | 64 | 256 | 1024 |
| `plato_max_concurrent` | 16 | 32 | 64 |
| `cache_max_entries` | 100K | 1M | 10M |

## Testing

```bash
# Run all tests
cargo test

# Run benchmarks
cargo bench

# Run with logging
RUST_LOG=flux_isa_thor=debug cargo test -- --nocapture
```

## License

MIT

## Author

Casey Digennaro — [SuperInstance](https://github.com/SuperInstance)
