# Changelog

All notable changes to Forgemaster are documented in this file. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the Python package uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Documentation

- Added three self-contained SVG examples for dependency order and retries, failure propagation, and parallel recipe execution.
- Added a Python Core Visual Guide and a runnable `examples/visual_tour.py` that asserts the behavior shown in the diagrams.
- Linked the visual guide from the README and documentation index and included its assets in the source distribution.

## [0.2.0] - 2026-12-24

### Added

- Opt-in parallel recipe execution through `BuildQueue.drain(parallel=True)` and `Forge.build_all(parallel=True)`, with configurable worker limits and results in priority claim order.
- Queue-wide default retries. `Step(retries=None)` inherits the queue default, while `retries=0` explicitly disables retries.
- Readable unique tickets for duplicate recipe names, exact-ticket cancellation, `cancel_recipe(name)`, and `Forge.reset_ticket(ticket)`.
- Build-result fields for tickets, failed steps, skipped steps, per-step attempts, and elapsed time.
- Validation for recipe/step fields, worker counts, retry policy, event capacity, and artifact TTL.
- `Forge.expire_artifacts()` to mark expired ready artifacts stale and record events without deleting files.
- Ticket-specific monitor queries, monotonic per-ticket timings, skipped/cancelled/stale event kinds, and per-build summary counts.
- A `py.typed` marker, development dependencies, Ruff and coverage configuration, and wheel/sdist build verification.
- Forty-seven regression tests for the new contracts, including real parallel overlap and duplicate-name safety.

### Changed

- `Forge` and `BuildQueue` now share one execution implementation. Queue, monitor, and orchestrator registries are protected for concurrent use.
- Sequential execution remains the default; `max_workers` takes effect when parallel draining is explicitly requested.
- Step and recipe structural fingerprints now use canonical JSON and full SHA-256 digests. Runtime state and callable implementation code remain excluded.
- Artifact content digests now contain all 64 SHA-256 hexadecimal characters instead of a truncated value.
- Missing artifact content clears stale digest/size metadata, `age_seconds(now=0)` works correctly, and serialization returns defensive copies.
- The README, contributor guide, and quick-start example now describe the executable Python API rather than nonexistent compiler and FLUX/Rust workflows.
- Added focused `core-setup`, `core-lint`, `core-test`, `core-example`, `core-build`, and `core-check` Makefile targets.

### Compatibility notes

- Duplicate submissions now return `name`, `name#2`, and so on rather than returning the same name repeatedly. Internal terminal state is keyed by these tickets.
- Consumers comparing artifact digests to 40-character strings must accept full 64-character SHA-256 values.
- The default `Step.retries` value is now `None` so it can inherit the queue default. Existing explicit retry counts, including `0`, retain their meaning.

### Known limitations

- State is in memory only; there is no persistence, distributed coordination, or durable recovery.
- `Step.timeout` remains declarative and is not enforced. Arbitrary in-process callables cannot be safely cancelled by abandoning a thread.
- `constraint_profile` is metadata included in fingerprints, not an enforcement or hardware-routing mechanism.
- Fingerprints and content digests are not signatures, provenance attestations, or proof-carrying guarantees.
- Actions execute in-process and are not a sandbox for untrusted code.

## [0.1.1] - 2026-08-07

### Fixed

- Cleared stale errors when a retry succeeded.
- Added a descriptive error when a step action returned `False`.
- Prevented execution of steps whose dependencies were transitively skipped after an upstream failure.

### Added

- Twenty-seven regression tests covering bug fixes, transitive dependency skipping, error propagation, and empty recipes.

## [0.1.0] - 2024-06-18

### Added

- Recipes, dependency-aware steps, a priority queue, artifact metadata, monitoring, and the `Forge` orchestration facade.
- Docker and Makefile support for the repository's broader experiments.

### Known limitations

- `max_workers` was accepted but execution was sequential.
- Queue and monitor state was in-memory only.
- `Step.timeout` was stored but not enforced.
