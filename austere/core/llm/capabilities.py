from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelCapabilities:
    tool_calling: bool | None = None
    json_mode: bool | None = None
    reasoning: bool | None = None
    vision: bool | None = None
    stream_usage: bool | None = None
    context_window: int | None = None
