"""Thread-safe build events, per-ticket timing, and recipe summaries."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from threading import RLock
from typing import Any


class EventKind(Enum):
    SUBMITTED = "submitted"
    STEP_STARTED = "step_started"
    STEP_COMPLETED = "step_completed"
    STEP_FAILED = "step_failed"
    STEP_SKIPPED = "step_skipped"
    BUILD_COMPLETED = "build_completed"
    BUILD_FAILED = "build_failed"
    BUILD_CANCELLED = "build_cancelled"
    ARTIFACT_READY = "artifact_ready"
    ARTIFACT_STALE = "artifact_stale"


@dataclass
class BuildEvent:
    timestamp: float
    kind: EventKind
    recipe_name: str
    step_name: str | None = None
    detail: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class BuildMonitor:
    """A bounded, in-memory event history safe for concurrent producers."""

    def __init__(self, max_events: int = 10_000) -> None:
        if isinstance(max_events, bool) or not isinstance(max_events, int) or max_events < 1:
            raise ValueError("max_events must be a positive integer")
        self.max_events = max_events
        self._events: list[BuildEvent] = []
        self._by_recipe: dict[str, list[BuildEvent]] = defaultdict(list)
        self._durations: dict[tuple[str, str], float] = {}
        self._lock = RLock()

    def record(
        self,
        kind: EventKind,
        recipe_name: str,
        step_name: str | None = None,
        detail: str | None = None,
        **metadata: Any,
    ) -> BuildEvent:
        event = BuildEvent(
            timestamp=time.time(),
            kind=kind,
            recipe_name=recipe_name,
            step_name=step_name,
            detail=detail,
            metadata=metadata,
        )
        with self._lock:
            self._append(event)
        return event

    def _append(self, event: BuildEvent) -> None:
        with self._lock:
            self._events.append(event)
            self._by_recipe[event.recipe_name].append(event)
            if len(self._events) > self.max_events:
                dropped = self._events.pop(0)
                recipe_events = self._by_recipe[dropped.recipe_name]
                self._by_recipe[dropped.recipe_name] = [
                    item for item in recipe_events if item is not dropped
                ]
                if not self._by_recipe[dropped.recipe_name]:
                    del self._by_recipe[dropped.recipe_name]

    def events_for(self, recipe_name: str) -> list[BuildEvent]:
        """Return a snapshot of all retained events for a recipe name."""
        with self._lock:
            return list(self._by_recipe.get(recipe_name, []))

    def events_for_ticket(self, ticket: str) -> list[BuildEvent]:
        """Return retained events belonging to one unique build ticket."""
        with self._lock:
            return [event for event in self._events if event.metadata.get("ticket") == ticket]

    def recent(self, n: int = 20) -> list[BuildEvent]:
        with self._lock:
            if n <= 0:
                return []
            return list(self._events[-n:])

    def record_step_start(
        self, recipe_name: str, step_name: str, ticket: str | None = None
    ) -> None:
        key = (ticket or recipe_name, step_name)
        metadata = {"ticket": ticket} if ticket is not None else {}
        with self._lock:
            self._durations[key] = time.monotonic()
            self.record(EventKind.STEP_STARTED, recipe_name, step_name, **metadata)

    def record_step_end(
        self,
        recipe_name: str,
        step_name: str,
        success: bool,
        detail: str | None = None,
        ticket: str | None = None,
    ) -> float:
        key = (ticket or recipe_name, step_name)
        now = time.monotonic()
        with self._lock:
            start = self._durations.pop(key, now)
            duration = max(0.0, now - start)
            kind = EventKind.STEP_COMPLETED if success else EventKind.STEP_FAILED
            metadata: dict[str, Any] = {"duration_s": round(duration, 6)}
            if ticket is not None:
                metadata["ticket"] = ticket
            self.record(kind, recipe_name, step_name, detail, **metadata)
        return duration

    def summary(self, recipe_name: str) -> dict[str, Any]:
        with self._lock:
            events = list(self._by_recipe.get(recipe_name, []))
        builds_completed = sum(event.kind == EventKind.BUILD_COMPLETED for event in events)
        builds_failed = sum(event.kind == EventKind.BUILD_FAILED for event in events)
        return {
            "recipe": recipe_name,
            "events": len(events),
            "steps_completed": sum(event.kind == EventKind.STEP_COMPLETED for event in events),
            "steps_failed": sum(event.kind == EventKind.STEP_FAILED for event in events),
            "steps_skipped": sum(event.kind == EventKind.STEP_SKIPPED for event in events),
            "build_completed": builds_completed > 0,
            "build_failed": builds_failed > 0,
            "builds_completed": builds_completed,
            "builds_failed": builds_failed,
        }

    @property
    def total_events(self) -> int:
        with self._lock:
            return len(self._events)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._by_recipe.clear()
            self._durations.clear()
