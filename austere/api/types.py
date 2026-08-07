from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

SDKStatus = Literal["completed", "paused", "stopped", "error"]


@dataclass(frozen=True)
class SDKUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    # Prompt-cache breakdown of prompt_tokens; providers that report no cache
    # data leave these at 0, so nominal totals stay meaningful either way.
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class SDKMessage:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class SDKToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    status: str = ""
    result_text: str = ""
    error: str | None = None
    node_id: str = ""


@dataclass(frozen=True)
class SDKArtifact:
    id: str
    name: str
    kind: str = "file"
    mime_type: str = ""
    uri: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AskResult:
    answer: str
    run_id: str
    status: SDKStatus
    messages: list[SDKMessage]
    tool_calls: list[SDKToolCall]
    artifacts: list[SDKArtifact]
    usage: SDKUsage
