"""Declarative build recipes with validated dependencies and stable fingerprints."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class StepStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


def _structural_digest(payload: Any) -> str:
    """Hash an unambiguous JSON representation of a recipe structure."""
    try:
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("Fingerprint data must be finite and JSON-serializable") from exc
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass
class Step:
    """A callable unit of work within a recipe.

    ``retries`` counts retries after the initial attempt. ``None`` inherits the
    queue's default; ``0`` explicitly disables retries. ``timeout`` is metadata
    only: Python cannot safely cancel an arbitrary callable, so it is not
    enforced by the executor.
    """

    name: str
    action: Callable[[], bool]
    depends_on: list[str] = field(default_factory=list)
    timeout: float | None = None
    retries: int | None = None

    status: StepStatus = field(default=StepStatus.PENDING, repr=False)
    attempts: int = field(default=0, repr=False)
    error: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Step name must be a non-empty string")
        if not callable(self.action):
            raise TypeError(f"Step '{self.name}' action must be callable")
        if not isinstance(self.depends_on, list) or any(
            not isinstance(name, str) or not name.strip() for name in self.depends_on
        ):
            raise TypeError(f"Step '{self.name}' dependencies must be non-empty strings")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError(f"Step '{self.name}' has duplicate dependencies")
        if self.retries is not None and (
            isinstance(self.retries, bool)
            or not isinstance(self.retries, int)
            or self.retries < 0
        ):
            raise ValueError(f"Step '{self.name}' retries must be a non-negative integer or None")
        if self.timeout is not None and (
            isinstance(self.timeout, bool)
            or not isinstance(self.timeout, (int, float))
            or not math.isfinite(self.timeout)
            or self.timeout <= 0
        ):
            raise ValueError(f"Step '{self.name}' timeout must be a positive finite number or None")

    def _structure(self) -> dict[str, Any]:
        return {
            "depends_on": sorted(self.depends_on),
            "name": self.name,
            "retries": self.retries,
            "timeout": self.timeout,
        }

    def fingerprint(self) -> str:
        """Return a full SHA-256 digest of the step's declarative structure.

        Runtime state and the callable's implementation are deliberately not
        part of this structural fingerprint.
        """
        return _structural_digest(self._structure())


@dataclass
class Recipe:
    """An ordered, dependency-aware collection of steps."""

    name: str
    steps: list[Step] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    constraint_profile: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Recipe name must be a non-empty string")
        if not isinstance(self.steps, list) or any(not isinstance(s, Step) for s in self.steps):
            raise TypeError(f"Recipe '{self.name}' steps must be Step instances")
        if not isinstance(self.tags, list) or any(not isinstance(tag, str) for tag in self.tags):
            raise TypeError(f"Recipe '{self.name}' tags must be strings")
        if not isinstance(self.constraint_profile, dict):
            raise TypeError(f"Recipe '{self.name}' constraint_profile must be a dictionary")

    def add_step(self, step: Step) -> Recipe:
        """Add a step and return self for chaining."""
        if not isinstance(step, Step):
            raise TypeError("Recipe steps must be Step instances")
        self.steps.append(step)
        return self

    def step_by_name(self, name: str) -> Step | None:
        return next((step for step in self.steps if step.name == name), None)

    def topological_order(self) -> list[Step]:
        """Return steps in dependency order, rejecting malformed graphs."""
        name_to_step: dict[str, Step] = {}
        for step in self.steps:
            if step.name in name_to_step:
                raise ValueError(f"Duplicate step name '{step.name}' in recipe '{self.name}'")
            name_to_step[step.name] = step

        visited: set[str] = set()
        visiting: set[str] = set()
        order: list[Step] = []

        def visit(name: str) -> None:
            if name in visited:
                return
            if name in visiting:
                raise ValueError(f"Dependency cycle detected at step '{name}'")
            visiting.add(name)
            step = name_to_step[name]
            for dependency in step.depends_on:
                if dependency not in name_to_step:
                    raise ValueError(f"Step '{name}' depends on unknown step '{dependency}'")
                visit(dependency)
            visiting.remove(name)
            visited.add(name)
            order.append(step)

        for step in self.steps:
            visit(step.name)
        return order

    def ready_steps(self, completed: set[str]) -> list[Step]:
        """Return pending steps whose dependencies are all in ``completed``."""
        return [
            step
            for step in self.steps
            if step.status == StepStatus.PENDING
            and all(dependency in completed for dependency in step.depends_on)
        ]

    def fingerprint(self) -> str:
        """Return a full SHA-256 digest of the recipe's declarative structure.

        Tags and dependencies are order-independent; step order is retained.
        Constraint values must be finite and JSON-serializable. Callable code,
        statuses, attempts, and errors are outside the fingerprint.
        """
        payload = {
            "constraint_profile": self.constraint_profile,
            "name": self.name,
            "steps": [step._structure() for step in self.steps],
            "tags": sorted(self.tags),
        }
        return _structural_digest(payload)
