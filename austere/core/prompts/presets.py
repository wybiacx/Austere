"""Shipped persona resources, shared by settings validation and selection."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BuiltinPromptPreset:
    name: str
    description: str

    @property
    def path(self) -> Path:
        # Like built-in skills, resources sit beside this module in both the
        # checkout and the installed (including Cython-compiled) package.
        return Path(__file__).resolve().parent / "builtin" / f"{self.name}.md"


BUILTIN_PROMPT_PRESETS = {
    preset.name: preset
    for preset in (
        BuiltinPromptPreset("security", "Security engineering, authorized assessment, and incident response."),
        BuiltinPromptPreset(
            "intelligence", "Intelligence collection, source verification, and evidence-based analysis."
        ),
    )
}
