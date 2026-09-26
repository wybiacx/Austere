from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from austere.core.context.window import ContextUsageSnapshot, ContextWindow
from austere.core.runtime.event import Event
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    cache_write_tokens: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Usage:
        prompt_tokens = _int_token_count(d.get("prompt_tokens", d.get("input_tokens", 0)))
        completion_tokens = _int_token_count(d.get("completion_tokens", d.get("output_tokens", 0)))
        total_tokens = _int_token_count(d.get("total_tokens", 0)) or prompt_tokens + completion_tokens
        cache_hit_tokens = _cache_hit_tokens(d)
        cache_write_tokens = _cache_write_tokens(d)
        cache_miss_tokens = _cache_miss_tokens(
            d,
            prompt_tokens=prompt_tokens,
            cache_hit_tokens=cache_hit_tokens,
            has_cache_hit_tokens=_has_cache_hit_tokens(d),
        )
        return cls(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cache_hit_tokens=cache_hit_tokens,
            cache_miss_tokens=cache_miss_tokens,
            cache_write_tokens=cache_write_tokens,
        )

    @property
    def cache_measured_tokens(self) -> int:
        return self.cache_hit_tokens + self.cache_miss_tokens

    @property
    def cache_hit_rate(self) -> float | None:
        measured = self.cache_measured_tokens
        if measured <= 0:
            return None
        return self.cache_hit_tokens / measured


def _int_token_count(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _nested_token_count(data: dict[str, Any], *path: str) -> int:
    current: Any = data
    for key in path:
        if not isinstance(current, dict):
            return 0
        current = current.get(key)
    return _int_token_count(current)


def _nested_key_exists(data: dict[str, Any], *path: str) -> bool:
    current: Any = data
    for key in path[:-1]:
        if not isinstance(current, dict):
            return False
        current = current.get(key)
    return isinstance(current, dict) and bool(path) and path[-1] in current


def _cache_hit_tokens(data: dict[str, Any]) -> int:
    return max(
        _int_token_count(data.get("cache_hit_tokens")),
        _int_token_count(data.get("cached_tokens")),
        _int_token_count(data.get("prompt_cache_hit_tokens")),
        _int_token_count(data.get("cache_read_input_tokens")),
        _nested_token_count(data, "prompt_tokens_details", "cached_tokens"),
        _nested_token_count(data, "input_tokens_details", "cached_tokens"),
    )


def _has_cache_hit_tokens(data: dict[str, Any]) -> bool:
    return (
        any(
            key in data
            for key in (
                "cache_hit_tokens",
                "cached_tokens",
                "prompt_cache_hit_tokens",
                "cache_read_input_tokens",
            )
        )
        or _nested_key_exists(data, "prompt_tokens_details", "cached_tokens")
        or _nested_key_exists(data, "input_tokens_details", "cached_tokens")
    )


def _cache_write_tokens(data: dict[str, Any]) -> int:
    return max(
        _int_token_count(data.get("cache_write_tokens")),
        _int_token_count(data.get("cache_creation_input_tokens")),
        _nested_token_count(data, "prompt_tokens_details", "cache_write_tokens"),
        _nested_token_count(data, "input_tokens_details", "cache_write_tokens"),
    )


def _cache_miss_tokens(
    data: dict[str, Any],
    *,
    prompt_tokens: int,
    cache_hit_tokens: int,
    has_cache_hit_tokens: bool,
) -> int:
    explicit = max(
        _int_token_count(data.get("cache_miss_tokens")),
        _int_token_count(data.get("prompt_cache_miss_tokens")),
    )
    if explicit:
        return explicit
    if "cache_read_input_tokens" in data or "cache_creation_input_tokens" in data:
        return _int_token_count(data.get("input_tokens")) + _int_token_count(data.get("cache_creation_input_tokens"))
    if has_cache_hit_tokens and prompt_tokens:
        return max(prompt_tokens - cache_hit_tokens, 0)
    return 0


@dataclass
class StepOutput:
    reasoning: str = ""
    text: str = ""
    error: str | None = None
    reasoning_details: list[dict[str, Any]] | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_observations: list[ToolObservation] = field(default_factory=list)
    outcome: str = ""
    post_summary_context: ContextUsageSnapshot | None = None


@dataclass
class Step:
    id: str
    node_id: str
    inputs: ContextWindow
    output: StepOutput
    usage: Usage
    duration_ms: int = 0
    events: list[Event] = field(default_factory=list)
