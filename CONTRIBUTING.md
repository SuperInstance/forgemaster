# Contributing to Forgemaster

Thank you for improving Forgemaster. This guide covers the installable Python core in `forgemaster/`, its tests, examples, packaging, and CI. The repository also hosts independent hardware and research projects; changes to those need their own focused review and should not be mixed into a core Python pull request.

## Start with a reproducible change

For a bug report or pull request, include:

- the Forgemaster version and Python version;
- a minimal recipe or code sample;
- the expected and actual behavior;
- relevant errors, with credentials, private paths, and other sensitive data removed.

For a feature, explain the use case and why it belongs in the small, standard-library-only core. In particular, do not describe constraint metadata, fingerprints, timeouts, or artifact digests as enforcement or proof unless the implementation and tests actually establish that guarantee.

## Development setup

Use Python 3.10 or newer and create an isolated environment with your preferred tool. Then:

```bash
git clone https://github.com/SuperInstance/forgemaster.git
cd forgemaster
python -m pip install -e ".[dev]"
```

The runtime package has no third-party dependencies. The `dev` extra is only for development and verification.

## Core architecture

- `recipe.py` validates declarative steps and dependency graphs and computes structural fingerprints.
- `queue.py` owns scheduling, ticket allocation, retry execution, and both sequential and parallel drains.
- `forge.py` is the public orchestration layer. It delegates execution to the queue rather than maintaining a second runner.
- `monitor.py` stores bounded event history and per-ticket timing state.
- `artifact.py` tracks output metadata; it does not own output files.

Keep that separation intact. Both `Forge.build_one()` and `BuildQueue.execute_one()` must use the same execution behavior.

## Compatibility expectations

Existing behavior is a compatibility constraint unless a change is intentional, documented, and tested. Pay particular attention to:

- sequential execution by default;
- priority ordering and FIFO ordering within a priority;
- the exact empty `Forge.build_one()` result;
- retries counting attempts after the initial call;
- transitive dependency skipping while independent branches continue;
- the legacy latest-by-name behavior of `reset_steps(name)`;
- the explicit non-enforcement of `Step.timeout`.

Version 0.2 deliberately changed duplicate submissions to return unique tickets and artifact content digests to use full SHA-256 values. Do not accidentally reverse those contracts.

## Tests

Add a regression test for every bug fix and tests for both success and failure paths of new behavior. Run the complete core suite, not only the new file:

```bash
python -m pytest tests/test_*.py
```

Concurrency changes need deterministic synchronization such as events or barriers. Do not use a short sleep as proof that work overlapped. Tests should leave no running threads and should not depend on network access, hardware, or wall-clock timing where an explicit clock value can be injected instead.

Run coverage with:

```bash
python -m pytest tests/test_*.py --cov=forgemaster --cov-report=term-missing
```

Coverage supports diagnosis; it does not replace meaningful assertions. Include duplicate recipe names and failure propagation when changing queue state.

## Style and API documentation

Run:

```bash
python -m ruff check forgemaster examples/quick_start.py tests/test_v02.py
python examples/quick_start.py
python -m build
```

Or use the combined target:

```bash
make core-check
```

Prefer small, typed, standard-library implementations. Public functions need clear docstrings for arguments, return values, side effects, and limitations. Update the README and changelog when behavior or compatibility changes. Keep examples executable; do not add import-path hacks for build directories.

No arbitrary callable timeout should be implemented by abandoning a running worker thread. No action should be described as safely cancellable unless the action supplies a real cooperative or process-level mechanism.

## Pull requests

1. Branch from `main` and keep the change focused.
2. Run `make core-check` before requesting review.
3. Explain behavior changes, compatibility effects, and the commands used to verify them.
4. Keep unrelated formatting, hardware experiments, and generated output out of the diff.
5. Wait for maintainer review. Do not merge your own pull request, publish packages, create releases, or change repository settings as part of a normal contribution.

The project is licensed under the repository's existing MIT license. No additional contributor agreement or dual-licensing requirement is implied by this guide.
