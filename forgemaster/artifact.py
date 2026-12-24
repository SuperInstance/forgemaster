"""Build-output metadata with full SHA-256 content identity."""

from __future__ import annotations

import hashlib
import time
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ArtifactState(Enum):
    BUILDING = "building"
    READY = "ready"
    STALE = "stale"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass
class Artifact:
    """Metadata for a build output; Forgemaster does not manage file contents."""

    name: str
    path: str
    recipe_name: str
    tags: list[str] = field(default_factory=list)
    state: ArtifactState = ArtifactState.UNKNOWN
    digest: str = ""
    size_bytes: int = 0
    build_time_ms: float = 0.0
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def compute_digest(self, content: bytes | None = None) -> str:
        """Hash supplied content, or mark the artifact stale when it is absent."""
        if content is None:
            self.digest = ""
            self.size_bytes = 0
            self.state = ArtifactState.STALE
            return self.digest
        self.digest = hashlib.sha256(content).hexdigest()
        self.size_bytes = len(content)
        self.state = ArtifactState.READY
        return self.digest

    def mark_ready(self, digest: str, size_bytes: int) -> None:
        self.digest = digest
        self.size_bytes = size_bytes
        self.state = ArtifactState.READY

    def mark_failed(self) -> None:
        self.state = ArtifactState.FAILED

    def is_valid(self) -> bool:
        return self.state in (ArtifactState.READY, ArtifactState.BUILDING)

    def age_seconds(self, now: float | None = None) -> float:
        current_time = time.time() if now is None else now
        return current_time - self.created_at

    def to_dict(self) -> dict[str, Any]:
        """Serialize metadata without exposing mutable tags or metadata."""
        return {
            "name": self.name,
            "path": self.path,
            "recipe_name": self.recipe_name,
            "tags": list(self.tags),
            "state": self.state.value,
            "digest": self.digest,
            "size_bytes": self.size_bytes,
            "build_time_ms": self.build_time_ms,
            "created_at": self.created_at,
            "metadata": deepcopy(self.metadata),
        }
