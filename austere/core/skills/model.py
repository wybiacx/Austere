from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SkillDescriptor:
    """Lightweight skill metadata for discovery (the name + description that go
    into the prompt manifest). The full ``SKILL.md`` body is read on demand."""

    name: str
    description: str
    path: Path  # path to the SKILL.md file
    source: str  # "builtin" | "global" | "project"

    @property
    def root_path(self) -> Path:
        return self.path.parent
