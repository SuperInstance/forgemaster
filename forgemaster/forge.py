"""Top-level orchestration for recipes, artifacts, and monitoring."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from threading import RLock
from typing import Any

from .artifact import Artifact, ArtifactState
from .monitor import BuildMonitor, EventKind
from .queue import BuildQueue, Priority
from .recipe import Recipe, StepStatus


@dataclass
class ForgeConfig:
    max_workers: int = 4
    artifact_ttl_seconds: float = 86400 * 7
    retry_default: int = 0
    monitor_max_events: int = 10_000

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_workers, bool)
            or not isinstance(self.max_workers, int)
            or self.max_workers < 1
        ):
            raise ValueError("max_workers must be a positive integer")
        if (
            isinstance(self.retry_default, bool)
            or not isinstance(self.retry_default, int)
            or self.retry_default < 0
        ):
            raise ValueError("retry_default must be a non-negative integer")
        if (
            isinstance(self.artifact_ttl_seconds, bool)
            or not isinstance(self.artifact_ttl_seconds, (int, float))
            or not math.isfinite(self.artifact_ttl_seconds)
            or self.artifact_ttl_seconds < 0
        ):
            raise ValueError("artifact_ttl_seconds must be a non-negative finite number")
        if (
            isinstance(self.monitor_max_events, bool)
            or not isinstance(self.monitor_max_events, int)
            or self.monitor_max_events < 1
        ):
            raise ValueError("monitor_max_events must be a positive integer")


class Forge:
    """Coordinate an in-memory build queue, artifact registry, and event log."""

    def __init__(self, config: ForgeConfig | None = None) -> None:
        self.config = config or ForgeConfig()
        self.queue = BuildQueue(
            max_workers=self.config.max_workers,
            default_retries=self.config.retry_default,
        )
        self.monitor = BuildMonitor(max_events=self.config.monitor_max_events)
        self._artifacts: dict[str, Artifact] = {}
        self._recipes: dict[str, Recipe] = {}
        self._ticket_recipes: dict[str, Recipe] = {}
        self._lock = RLock()

    def submit(
        self,
        recipe: Recipe,
        priority: Priority = Priority.NORMAL,
        submitted_by: str = "",
    ) -> str:
        ticket = self.queue.submit(recipe, priority, submitted_by)
        with self._lock:
            # The by-name mapping intentionally retains its legacy "latest one"
            # behavior. Use reset_ticket() for an exact duplicate submission.
            self._recipes[recipe.name] = recipe
            self._ticket_recipes[ticket] = recipe
        self.monitor.record(
            EventKind.SUBMITTED,
            recipe.name,
            detail=submitted_by or "anonymous",
            ticket=ticket,
        )
        return ticket

    def build_one(self) -> dict[str, Any]:
        """Build the highest-priority pending recipe through the shared runner."""
        if self.queue.pending_count == 0:
            return {"name": None, "success": False, "error": "no pending recipes"}
        result = self.queue.execute_one(monitor=self.monitor)
        if result["name"] is None and result.get("error") == "queue empty":
            return {"name": None, "success": False, "error": "queue empty"}
        return result

    def build_all(
        self, parallel: bool = False, max_workers: int | None = None
    ) -> list[dict[str, Any]]:
        """Build all pending recipes; parallel execution is explicitly opt-in."""
        if parallel:
            return self.queue.drain(
                parallel=True,
                max_workers=max_workers,
                monitor=self.monitor,
            )
        results: list[dict[str, Any]] = []
        while self.queue.pending_count:
            result = self.build_one()
            if result["name"] is None:
                break
            results.append(result)
        return results

    def register_artifact(self, artifact: Artifact) -> None:
        if not isinstance(artifact, Artifact):
            raise TypeError("Only Artifact instances can be registered")
        with self._lock:
            self._artifacts[artifact.name] = artifact
        self.monitor.record(EventKind.ARTIFACT_READY, artifact.recipe_name, detail=artifact.name)

    def get_artifact(self, name: str) -> Artifact | None:
        with self._lock:
            return self._artifacts.get(name)

    def artifact_for_recipe(self, recipe_name: str) -> list[Artifact]:
        with self._lock:
            return [
                artifact
                for artifact in self._artifacts.values()
                if artifact.recipe_name == recipe_name
            ]

    def expire_artifacts(self, now: float | None = None) -> list[Artifact]:
        """Mark expired ready artifacts stale and emit events; never delete files."""
        current_time = time.time() if now is None else now
        with self._lock:
            candidates = list(self._artifacts.values())
            expired = [
                artifact
                for artifact in candidates
                if artifact.state == ArtifactState.READY
                and artifact.age_seconds(current_time) >= self.config.artifact_ttl_seconds
            ]
            for artifact in expired:
                artifact.state = ArtifactState.STALE
        for artifact in expired:
            self.monitor.record(
                EventKind.ARTIFACT_STALE,
                artifact.recipe_name,
                detail=artifact.name,
                age_seconds=artifact.age_seconds(current_time),
                ttl_seconds=self.config.artifact_ttl_seconds,
            )
        return expired

    def cancel(self, ticket: str) -> bool:
        """Cancel one pending submission by its exact ticket."""
        cancelled = self.queue.cancel(ticket)
        if cancelled:
            with self._lock:
                recipe = self._ticket_recipes.get(ticket)
            if recipe is not None:
                self.monitor.record(
                    EventKind.BUILD_CANCELLED,
                    recipe.name,
                    detail=ticket,
                    ticket=ticket,
                )
        return cancelled

    def stats(self) -> dict[str, Any]:
        with self._lock:
            artifact_count = len(self._artifacts)
        return {
            "queue": self.queue.stats(),
            "artifacts": artifact_count,
            "monitor_events": self.monitor.total_events,
        }

    @staticmethod
    def _reset_recipe(recipe: Recipe) -> bool:
        for step in recipe.steps:
            step.status = StepStatus.PENDING
            step.error = None
            step.attempts = 0
        return True

    def reset_ticket(self, ticket: str) -> bool:
        """Reset runtime step state for one exact submission ticket."""
        with self._lock:
            recipe = self._ticket_recipes.get(ticket)
        return False if recipe is None else self._reset_recipe(recipe)

    def reset_steps(self, recipe_name: str) -> bool:
        """Reset the latest submission with this name (legacy name-based API)."""
        with self._lock:
            recipe = self._recipes.get(recipe_name)
        return False if recipe is None else self._reset_recipe(recipe)
