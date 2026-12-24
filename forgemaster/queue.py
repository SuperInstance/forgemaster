"""Priority scheduling and shared sequential/parallel recipe execution."""

from __future__ import annotations

import heapq
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from enum import IntEnum
from threading import RLock
from typing import Any

from .monitor import BuildMonitor, EventKind
from .recipe import Recipe, Step, StepStatus


class Priority(IntEnum):
    CRITICAL = 0
    HIGH = 1
    NORMAL = 2
    LOW = 3
    BACKGROUND = 4


@dataclass(order=True)
class QueueEntry:
    priority: Priority
    submitted_at: float = field(compare=True)
    recipe: Recipe = field(compare=False)
    submitted_by: str = field(default="", compare=False)
    sequence: int = field(default=0, compare=True)
    ticket: str = field(default="", compare=False)


class BuildQueue:
    """A thread-safe in-memory queue with opt-in parallel recipe execution."""

    def __init__(self, max_workers: int = 4, default_retries: int = 0) -> None:
        self.max_workers = self._validate_workers(max_workers)
        if (
            isinstance(default_retries, bool)
            or not isinstance(default_retries, int)
            or default_retries < 0
        ):
            raise ValueError("default_retries must be a non-negative integer")
        self.default_retries = default_retries
        self._heap: list[QueueEntry] = []
        self._running: dict[str, QueueEntry] = {}
        self._completed: dict[str, QueueEntry] = {}
        self._failed: dict[str, QueueEntry] = {}
        self._name_counts: dict[str, int] = {}
        self._tickets: set[str] = set()
        self._sequence = 0
        self._recipe_locks: dict[int, Any] = {}
        self._lock = RLock()

    @staticmethod
    def _validate_workers(value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("max_workers must be a positive integer")
        return value

    def _next_ticket(self, name: str) -> str:
        count = self._name_counts.get(name, 0) + 1
        ticket = name if count == 1 else f"{name}#{count}"
        while ticket in self._tickets:
            count += 1
            ticket = f"{name}#{count}"
        self._name_counts[name] = count
        self._tickets.add(ticket)
        return ticket

    def submit(
        self,
        recipe: Recipe,
        priority: Priority = Priority.NORMAL,
        submitted_by: str = "",
    ) -> str:
        """Submit a recipe and return a stable, unique, readable ticket."""
        if not isinstance(recipe, Recipe):
            raise TypeError("Only Recipe instances can be submitted")
        if not isinstance(submitted_by, str):
            raise TypeError("submitted_by must be a string")
        with self._lock:
            self._sequence += 1
            ticket = self._next_ticket(recipe.name)
            entry = QueueEntry(
                priority=Priority(priority),
                submitted_at=time.time(),
                recipe=recipe,
                submitted_by=submitted_by,
                sequence=self._sequence,
                ticket=ticket,
            )
            heapq.heappush(self._heap, entry)
        return ticket

    def pop(self) -> QueueEntry | None:
        with self._lock:
            return heapq.heappop(self._heap) if self._heap else None

    def peek(self) -> QueueEntry | None:
        with self._lock:
            return self._heap[0] if self._heap else None

    def _claim_next(self) -> QueueEntry | None:
        with self._lock:
            entry = self.pop()
            if entry is not None:
                self._running[entry.ticket or entry.recipe.name] = entry
            return entry

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._heap)

    @property
    def running_count(self) -> int:
        with self._lock:
            return len(self._running)

    @property
    def completed_count(self) -> int:
        with self._lock:
            return len(self._completed)

    @property
    def failed_count(self) -> int:
        with self._lock:
            return len(self._failed)

    def _execute_step(self, step: Step) -> bool:
        """Run one step through its retry policy, preserving diagnostic state."""
        retries = self.default_retries if step.retries is None else step.retries
        attempts_left = 1 + retries
        step.error = None
        step.status = StepStatus.RUNNING
        while attempts_left > 0:
            step.attempts += 1
            try:
                if step.action():
                    step.status = StepStatus.SUCCEEDED
                    step.error = None
                    return True
                step.error = f"Step '{step.name}' returned False"
            except Exception as exc:  # noqa: BLE001 - isolate user-defined actions
                step.error = str(exc) or type(exc).__name__
            attempts_left -= 1
        step.status = StepStatus.FAILED
        return False

    @staticmethod
    def _base_result(entry: QueueEntry, started_at: float) -> dict[str, Any]:
        recipe = entry.recipe
        return {
            "name": recipe.name,
            "ticket": entry.ticket or recipe.name,
            "success": False,
            "completed_steps": [],
            "failed_steps": [],
            "skipped_steps": [],
            "attempts": {},
            "errors": [],
            "build_time_ms": round((time.monotonic() - started_at) * 1000, 3),
        }

    def _execute_claimed(
        self, entry: QueueEntry, monitor: BuildMonitor | None = None
    ) -> dict[str, Any]:
        # A Recipe owns mutable Step state. Serializing accidental reuse of the
        # same instance prevents data races without limiting distinct recipes.
        with self._lock:
            recipe_lock = self._recipe_locks.setdefault(id(entry.recipe), RLock())
        with recipe_lock:
            return self._execute_recipe(entry, monitor)

    def _execute_recipe(
        self, entry: QueueEntry, monitor: BuildMonitor | None = None
    ) -> dict[str, Any]:
        recipe = entry.recipe
        ticket = entry.ticket or recipe.name
        started_at = time.monotonic()
        result = self._base_result(entry, started_at)

        try:
            ordered = recipe.topological_order()
        except ValueError as exc:
            result["error"] = str(exc)
            result["errors"] = [str(exc)]
            self._finish(entry, success=False)
            if monitor is not None:
                monitor.record(
                    EventKind.BUILD_FAILED, recipe.name, detail=str(exc), ticket=ticket
                )
            result["build_time_ms"] = round((time.monotonic() - started_at) * 1000, 3)
            return result

        starting_attempts = {step.name: step.attempts for step in ordered}
        completed: set[str] = set()
        failed: list[str] = []
        skipped: list[str] = []
        errors: list[str] = []

        for step in ordered:
            blocked_by = next(
                (
                    dependency
                    for dependency in step.depends_on
                    if recipe.step_by_name(dependency).status
                    in (StepStatus.FAILED, StepStatus.SKIPPED)
                ),
                None,
            )
            if blocked_by is not None:
                step.status = StepStatus.SKIPPED
                step.error = f"Dependency '{blocked_by}' did not succeed"
                skipped.append(step.name)
                if monitor is not None:
                    monitor.record(
                        EventKind.STEP_SKIPPED,
                        recipe.name,
                        step.name,
                        step.error,
                        ticket=ticket,
                    )
                continue

            if monitor is not None:
                monitor.record_step_start(recipe.name, step.name, ticket=ticket)
            succeeded = self._execute_step(step)
            if monitor is not None:
                monitor.record_step_end(
                    recipe.name,
                    step.name,
                    succeeded,
                    step.error,
                    ticket=ticket,
                )
            if succeeded:
                completed.add(step.name)
            else:
                failed.append(step.name)
                errors.append(f"Step '{step.name}' failed: {step.error}")

        success = not failed
        result.update(
            {
                "success": success,
                "completed_steps": sorted(completed),
                "failed_steps": failed,
                "skipped_steps": skipped,
                "attempts": {
                    step.name: step.attempts - starting_attempts[step.name] for step in ordered
                },
                "errors": errors,
                "build_time_ms": round((time.monotonic() - started_at) * 1000, 3),
            }
        )
        self._finish(entry, success=success)
        if monitor is not None:
            if success:
                monitor.record(EventKind.BUILD_COMPLETED, recipe.name, ticket=ticket)
            else:
                monitor.record(
                    EventKind.BUILD_FAILED,
                    recipe.name,
                    detail="; ".join(errors),
                    ticket=ticket,
                )
        return result

    def _finish(self, entry: QueueEntry, success: bool) -> None:
        ticket = entry.ticket or entry.recipe.name
        with self._lock:
            self._running.pop(ticket, None)
            destination = self._completed if success else self._failed
            destination[ticket] = entry

    def execute_one(self, monitor: BuildMonitor | None = None) -> dict[str, Any]:
        """Claim and execute one recipe through the shared execution path."""
        entry = self._claim_next()
        if entry is None:
            return {"name": None, "success": False, "error": "queue empty"}
        return self._execute_claimed(entry, monitor)

    def drain(
        self,
        parallel: bool = False,
        max_workers: int | None = None,
        monitor: BuildMonitor | None = None,
    ) -> list[dict[str, Any]]:
        """Drain pending recipes, returning results in priority claim order.

        Sequential execution remains the default. Parallelism is between
        recipes; steps within each recipe retain dependency order.
        """
        if not parallel:
            results: list[dict[str, Any]] = []
            while self.pending_count:
                result = self.execute_one(monitor=monitor)
                if result["name"] is None:
                    break
                results.append(result)
            return results

        workers = self.max_workers if max_workers is None else self._validate_workers(max_workers)
        futures: dict[Future[dict[str, Any]], int] = {}
        ordered_results: list[dict[str, Any] | None] = []
        with ThreadPoolExecutor(max_workers=workers) as executor:
            while True:
                while len(futures) < workers:
                    entry = self._claim_next()
                    if entry is None:
                        break
                    index = len(ordered_results)
                    ordered_results.append(None)
                    future = executor.submit(self._execute_claimed, entry, monitor)
                    futures[future] = index
                if not futures:
                    break
                done, _ = wait(futures, return_when=FIRST_COMPLETED)
                for future in done:
                    index = futures.pop(future)
                    ordered_results[index] = future.result()
        return [result for result in ordered_results if result is not None]

    def cancel(self, ticket: str) -> bool:
        """Cancel one pending ticket; running callables cannot be cancelled."""
        with self._lock:
            retained = [entry for entry in self._heap if entry.ticket != ticket]
            if len(retained) == len(self._heap):
                return False
            self._heap = retained
            heapq.heapify(self._heap)
            return True

    def cancel_recipe(self, recipe_name: str) -> int:
        """Cancel every pending submission with a recipe name."""
        with self._lock:
            retained = [entry for entry in self._heap if entry.recipe.name != recipe_name]
            cancelled = len(self._heap) - len(retained)
            if cancelled:
                self._heap = retained
                heapq.heapify(self._heap)
            return cancelled

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "pending": len(self._heap),
                "running": len(self._running),
                "completed": len(self._completed),
                "failed": len(self._failed),
            }
