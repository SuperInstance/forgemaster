# Python Core Visual Guide

These diagrams show three real scenarios from the installable Forgemaster 0.2 Python package. They depict the executable behavior in [`examples/visual_tour.py`](../examples/visual_tour.py), not a hypothetical compiler or an external fleet service.

## Run the visual tour

Install the package from the repository root, then run:

```bash
python -m pip install .
python examples/visual_tour.py
```

The tour uses only the Python standard library. Its assertions verify dependency order, retries, failure propagation, real parallel overlap, ticket identity, and monitor events before printing each result.

| Scenario | What the output demonstrates |
| --- | --- |
| Dependency order and retry | `fetch` succeeds on attempt 2; all five steps complete |
| Failure and independent work | `migrate` fails after 3 attempts; two descendants skip; `audit` still runs |
| Parallel execution and claim order | LOW is submitted first, HIGH is claimed first, and results retain claim order |

## 1. Dependency order and a successful retry

![The release recipe runs fetch before compile, test, and package; lint is an independent branch from fetch; all work is included in the ticketed build result.](assets/forgemaster-recipe-workflow.svg)

The recipe contains five steps:

```text
fetch ──→ compile ──→ test ──→ package
  │
  └─────→ lint
```

`ForgeConfig(retry_default=1)` gives steps without an explicit retry setting one retry after their initial attempt. The `fetch` action returns `False` once and `True` on its second call. Every other step succeeds on its first call.

```python
forge = Forge(ForgeConfig(retry_default=1))
ticket = forge.submit(recipe, submitted_by="visual-tour")
result = forge.build_one()

assert result["success"] is True
assert result["attempts"]["fetch"] == 2
```

The important details are:

- `compile`, `test`, and `package` wait for their declared dependencies.
- `lint` depends only on `fetch`; it does not wait for the compile/test/package chain.
- Steps within this recipe execute sequentially in topological order.
- `result["completed_steps"]` is sorted by step name for a stable result contract; it is **not** an execution-order trace.
- `result["attempts"]` reports attempts made by this build, even if a mutable recipe instance was used previously.
- `forge.monitor.events_for_ticket(ticket)` retains the submitted, step-start, step-end, and build-completion events for this submission.

The tour records 12 events for the ticket: one submission, ten step start/end events, and one build completion.

## 2. Failure skips descendants, not unrelated work

![Prepare and audit succeed; migrate fails after three attempts; schema check and serve are skipped without executing; the build result reports completed, failed, and skipped steps.](assets/forgemaster-failure-workflow.svg)

In this recipe, `migrate` has `retries=2`. Its action returns `False` on every call, so it receives at most three attempts: one initial attempt and two retries.

```text
prepare ──→ migrate ──→ schema check ──→ serve
  │
  └─────→ audit
```

The resulting outcome is:

```json
{
  "completed_steps": ["audit", "prepare"],
  "failed_steps": ["migrate"],
  "skipped_steps": ["schema check", "serve"],
  "attempts": {
    "prepare": 1,
    "migrate": 3,
    "schema check": 0,
    "serve": 0,
    "audit": 1
  }
}
```

`schema check` is blocked directly by `migrate`. `serve` is blocked transitively by `schema check`. Neither action is called. Because `audit` depends only on the successful `prepare` step, it still runs.

The build as a whole has `success=False`; isolated failures do not erase successful work or prevent unrelated branches from executing.

## 3. Parallel recipes with stable result ordering

![LOW report is submitted before HIGH report; parallel workers execute them concurrently with ticket-specific events; the result list remains HIGH then LOW according to priority claim order.](assets/forgemaster-parallel-sequence.svg)

The tour submits two distinct recipes named `report`:

```python
low = forge.submit(low_recipe, Priority.LOW)     # ticket: report
high = forge.submit(high_recipe, Priority.HIGH)  # ticket: report#2
results = forge.build_all(parallel=True)

assert [result["ticket"] for result in results] == [high, low]
```

A `threading.Barrier(2)` requires both actions to overlap; sequential execution would fail the barrier instead of producing a false visual claim.

The sequence diagram separates three kinds of order:

1. **Submission order:** LOW is submitted before HIGH.
2. **Claim order:** HIGH is claimed first because it has higher priority.
3. **Completion order:** either worker may finish first; this does not reorder the returned list.

Parallelism is between recipes. Steps within each recipe still follow dependency order. The implementation uses threads, so this is most useful for blocking I/O or actions that wait on external processes—not as a promise of parallel CPU-bound Python execution.

Each recipe has a unique ticket, and `BuildMonitor` keys timing and event queries by ticket so duplicate recipe names do not overwrite one another's observations.

## Inspect the events behind the pictures

After any `Forge` build, inspect one exact submission:

```python
events = forge.monitor.events_for_ticket(ticket)
for event in events:
    print(event.kind.value, event.step_name, event.metadata)
```

Use `forge.monitor.events_for(recipe.name)` only when intentionally aggregating every retained build with that recipe name. The event buffer is bounded by `ForgeConfig.monitor_max_events`, and all state disappears when the process exits.

## Boundaries shown by these examples

- `Step.timeout` is metadata, not executor-enforced cancellation.
- `constraint_profile` is fingerprinted metadata, not resource enforcement or hardware routing.
- Actions execute in-process with the caller's privileges; they are not sandboxed.
- Fingerprints describe declarative structure but do not hash callable implementation code.
- Queue, monitor, and artifact-registry state is in memory only.

Return to the [main README](../README.md) for installation and the complete API overview, or run the [visual tour source](../examples/visual_tour.py) to reproduce every result on this page.
