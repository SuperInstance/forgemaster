"""Forgemaster: dependency-aware, in-memory Python build orchestration."""

from .artifact import Artifact, ArtifactState
from .forge import Forge, ForgeConfig
from .monitor import BuildEvent, BuildMonitor, EventKind
from .queue import BuildQueue, Priority, QueueEntry
from .recipe import Recipe, Step, StepStatus

__version__ = "0.2.0"
__all__ = [
    "Artifact",
    "ArtifactState",
    "BuildEvent",
    "BuildMonitor",
    "BuildQueue",
    "EventKind",
    "Forge",
    "ForgeConfig",
    "Priority",
    "QueueEntry",
    "Recipe",
    "Step",
    "StepStatus",
]
