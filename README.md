# Forgemaster

**Dependency-aware build orchestration for Python.** Forgemaster runs recipes made of callable steps, honors their dependencies, applies retry policies, records build events, and tracks artifact metadata.

<p align="center">
  <img src="https://raw.githubusercontent.com/SuperInstance/forgemaster/main/assets/gallery-forgemaster.jpg" width="680" alt="A ship's forge at night, with precise work underway among brass tools">
</p>

The installable `forgemaster` package is a small, standard-library-only Python 3.10+ library. This repository also contains independent research and hardware experiments; those are not required to install or use the Python core.

## What the core provides

- **Dependency graphs:** topological execution with cycle, unknown-dependency, and duplicate-step detection.
- **Prioritized scheduling:** five priority levels, FIFO ordering within a priority, and unique tickets for duplicate recipe names.
- **Failure handling:** per-step or queue-default retries, useful errors, and automatic skipping of blocked descendants. Independent branches still run.
- **Opt-in parallelism:** thread-based execution between recipes, with sequential execution preserved as the default.
- **Observable builds:** bounded event history, monotonic step timings, ticket-specific event queries, and aggregate summaries.
- **Artifact metadata:** full SHA-256 content digests, state tracking, defensive serialization, and explicit TTL expiration.
- **Structural fingerprints:** canonical, full SHA-256 recipe and step fingerprints.

**Prefer a visual tour?** See the [Python Core Visual Guide](https://github.com/SuperInstance/forgemaster/blob/main/docs/PYTHON-CORE-VISUAL-GUIDE.md), with three diagrams backed by a runnable example.

## Installation

From a checkout:

```bash
git clone https://github.com/SuperInstance/forgemaster.git
cd forgemaster
python -m pip install .
```

For development, install the testing, linting, coverage, and package-build tools:

```bash
python -m pip install -e ".[dev]"
```

The runtime package has no third-party dependencies. Docker, CUDA, Rust, and fleet services are not required by the Python core.

## Quick start

A step action is a zero-argument callable. Return a truthy value for success, return `False` for a retryable failure, or raise an exception with a useful message.

```python
from forgemaster import Forge, ForgeConfig, Recipe, Step

forge = Forge(ForgeConfig(retry_default=1))
attempts = {"fetch": 0}


def fetch_source():
    attempts["fetch"] += 1
    return attempts["fetch"] >= 2  # succeeds on the inherited retry


recipe = Recipe(
    name="release",
    tags=["example"],
    steps=[
        Step("fetch", fetch_source),
        Step("compile", lambda: True, depends_on=["fetch"]),
        Step("test", lambda: True, depends_on=["compile"]),
        Step("package", lambda: True, depends_on=["test"]),
    ],
)

ticket = forge.submit(recipe, submitted_by="example")
result = forge.build_one()

assert result["success"], result["errors"]
print(ticket)                       # release
print(result["completed_steps"])   # compile, fetch, package, test
print(result["attempts"])          # fetch: 2; each other step: 1
print(forge.monitor.summary("release"))
```

Run the complete example after installing the package:

```bash
python examples/quick_start.py
```

<p align="center">
  <img src="https://raw.githubusercontent.com/SuperInstance/forgemaster/main/docs/assets/forgemaster-recipe-workflow.svg" width="900" alt="A dependency graph showing fetch before compile, test, and package, an independent lint branch, and a ticketed build result">
</p>

The visual guide's `release` example adds an independent `lint` branch and shows how retries, attempts, and monitoring appear in a real result.

## Scheduling and tickets

Higher-priority work is claimed first. Submissions with equal priority retain FIFO order, even when their wall-clock timestamps tie.

```python
from forgemaster import BuildQueue, Priority, Recipe, Step

queue = BuildQueue(max_workers=4, default_retries=2)
first = queue.submit(Recipe("report", [Step("render", lambda: True)]), Priority.LOW)
second = queue.submit(Recipe("report", [Step("render", lambda: True)]), Priority.HIGH)

assert first == "report"
assert second == "report#2"

results = queue.drain()
assert [item["ticket"] for item in results] == [second, first]
```

A ticket identifies one submission; a recipe name does not. Use `queue.cancel(ticket)` or `forge.cancel(ticket)` to cancel one pending submission. Cancellation does not interrupt an action that is already running. `queue.cancel_recipe(name)` cancels all pending entries with that name.

Every nonempty build result includes the ticket, completed/failed/skipped steps, per-step attempt counts, errors, and elapsed milliseconds.

## Parallel execution

Sequential execution is the default:

```python
results = forge.build_all()
```

Opt in to a thread pool when actions perform blocking I/O or wait on external processes:

```python
results = forge.build_all(parallel=True)  # uses ForgeConfig.max_workers
```

Or override the worker count for one drain:

```python
results = forge.build_all(parallel=True, max_workers=2)
```

Parallelism is **between recipes**, not between steps in one recipe. Results remain in priority claim order, not completion order. Actions must be safe for concurrent use. Accidentally submitting the same mutable `Recipe` instance more than once is serialized to protect its step state; prefer a fresh recipe instance per submission.

Threads do not remove the Python GIL, so this is not a promise of faster CPU-bound Python code. Use actions that manage external processes when process isolation or CPU parallelism is required.

<p align="center">
  <img src="https://raw.githubusercontent.com/SuperInstance/forgemaster/main/docs/assets/forgemaster-parallel-sequence.svg" width="900" alt="A sequence showing LOW submitted first, HIGH claimed first, concurrent workers, ticket-specific events, and results returned in claim order">
</p>

## Failure and retry semantics

- `retries=None` (the default) inherits `BuildQueue.default_retries` or `ForgeConfig.retry_default`.
- `retries=0` explicitly allows only the initial attempt.
- `retries=2` allows at most three attempts in total.
- A failed step is marked `FAILED`; every transitive dependent is marked `SKIPPED`.
- A failure does not stop unrelated branches or other queued recipes.
- Retry success clears the error left by earlier attempts.

Reset an exact submission with `forge.reset_ticket(ticket)`. The legacy `forge.reset_steps(name)` resets the most recently submitted recipe with that name. Resetting changes step status, attempts, and errors; it does not requeue the recipe automatically.

<p align="center">
  <img src="https://raw.githubusercontent.com/SuperInstance/forgemaster/main/docs/assets/forgemaster-failure-workflow.svg" width="900" alt="Prepare and audit succeed, migrate fails after three attempts, schema check and serve are skipped without running, and the result reports every outcome">
</p>

Run all three visual scenarios with `python examples/visual_tour.py` after installing the package.

## Artifact metadata and expiration

```python
from forgemaster import Artifact

artifact = Artifact(
    name="release-wheel",
    path="dist/example.whl",
    recipe_name="release",
    metadata={"format": "wheel"},
)
artifact.compute_digest(b"artifact bytes")
forge.register_artifact(artifact)

expired = forge.expire_artifacts()  # marks expired READY artifacts STALE
```

`ForgeConfig.artifact_ttl_seconds` controls expiration. Expiration emits `ARTIFACT_STALE` events but never deletes a file or unregisters an artifact. Calling `compute_digest(None)` marks an artifact stale and clears its old digest and size.

Artifact operations track metadata only; callers remain responsible for reading, writing, and securing files.

## Events and monitoring

`forge.monitor.events_for(name)` returns retained events for a recipe name. When duplicate names matter, use `forge.monitor.events_for_ticket(ticket)`. Build and step events carry the ticket in `event.metadata`.

The event buffer is bounded by `ForgeConfig.monitor_max_events`; old events are evicted. State is in memory and disappears with the process.

## Important boundaries

Forgemaster 0.2 is an orchestration library, not a sandbox or a proof-carrying compiler:

- `constraint_profile` and `tags` are declarative metadata included in fingerprints. The executor does not enforce resource budgets or route work to hardware.
- `Step.timeout` is validated and fingerprinted metadata, but it is **not enforced**. Returning from a thread wait cannot safely stop an arbitrary Python callable. Put timeouts in the action or the external process it manages.
- Structural fingerprints do not include callable implementation code. Artifact digests identify only the bytes supplied by the caller. Neither is a signature, provenance proof, or correctness guarantee.
- Actions execute in-process with the caller's privileges. Never run untrusted code in a Forge action.
- Queue, recipe, monitoring, and artifact-registry state is not persistent or distributed.

## Development

```bash
make core-setup   # editable install with development tools
make core-check   # lint, tests + coverage, example, wheel/sdist build
```

Or run the commands individually:

```bash
python -m ruff check forgemaster examples/quick_start.py examples/visual_tour.py tests/test_v02.py
python -m pytest tests/test_*.py --cov=forgemaster --cov-report=term-missing
python examples/quick_start.py
python examples/visual_tour.py
python -m build
```

The separate differential-test workflow remains available for the repository's historical experiment harness. Hardware and language-specific Makefile targets are independent of `core-check`.

See [CONTRIBUTING.md](CONTRIBUTING.md) for focused change guidelines and [CHANGELOG.md](CHANGELOG.md) for 0.2 compatibility notes.

## License

MIT. See [LICENSE](LICENSE).
