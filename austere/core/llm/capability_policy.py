from __future__ import annotations

from typing import Any

from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.errors import LLMCapabilityError
from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolSchema

_OUTPUT_TOKEN_KEYS = ("max_tokens", "max_completion_tokens", "max_output_tokens")


def require_tool_capability(
    tools: list[LLMToolSchema] | None,
    capabilities: ModelCapabilities,
    messages: list[LLMMessage] | None = None,
) -> None:
    if capabilities.tool_calling is False and (tools or _messages_contain_tool_loop(messages or [])):
        raise LLMCapabilityError("provider does not support tool calling")


def require_vision_capability(
    messages: list[LLMMessage],
    capabilities: ModelCapabilities,
) -> None:
    if capabilities.vision is False and _messages_contain_images(messages):
        raise LLMCapabilityError("provider does not support image input")


def should_pass_reasoning_option(capabilities: ModelCapabilities) -> bool:
    return capabilities.reasoning is not False


def should_pass_parallel_tool_calls(capabilities: ModelCapabilities) -> bool:
    return capabilities.parallel_tool_calls is not False


def cap_max_output_tokens(value: Any, capabilities: ModelCapabilities) -> Any:
    if value is None or capabilities.max_output_tokens is None:
        return value
    try:
        requested = int(value)
    except (TypeError, ValueError):
        return value
    return min(requested, capabilities.max_output_tokens)


def resolve_output_token_limit(
    requested: int, capabilities: ModelCapabilities, options: dict[str, Any] | None = None
) -> int:
    if isinstance(requested, bool) or not isinstance(requested, int) or requested <= 0:
        raise ValueError("output_token_limit must be a positive integer")
    options = options or {}
    extra = options.get("extra_body")
    effective = {**options, **extra} if isinstance(extra, dict) else options
    minimum = 1
    if should_pass_reasoning_option(capabilities):
        sources = [options, extra] if isinstance(extra, dict) else [options]
        for source in sources:
            thinking = source.get("thinking")
            reasoning = source.get("reasoning")
            budgets = []
            if isinstance(thinking, dict) and thinking.get("type") == "enabled":
                budgets.append(thinking.get("budget_tokens"))
            if isinstance(reasoning, dict) and reasoning.get("enabled") is not False:
                budgets.append(reasoning.get("max_tokens"))
            for budget in budgets:
                if isinstance(budget, int) and not isinstance(budget, bool) and budget > 0:
                    minimum = max(minimum, budget + 1024)
    limit = cap_max_output_tokens(max(requested, minimum), capabilities)
    # Preserve the effective wire configuration: extra_body overrides the
    # same top-level key, while any remaining output ceiling still applies.
    for key in _OUTPUT_TOKEN_KEYS:
        configured = effective.get(key)
        if configured is None:
            continue
        if isinstance(configured, bool) or not isinstance(configured, int) or configured <= 0:
            raise ValueError(f"{key} must be a positive integer")
        limit = min(limit, configured)
    if limit < minimum:
        raise LLMCapabilityError("output token cap cannot accommodate the configured thinking budget and summary")
    return limit


def apply_output_token_limit(
    options: dict[str, Any], capabilities: ModelCapabilities, *, output_key: str, budget_keys: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Translate a call-scoped limit without mutating shared model options."""
    if "output_token_limit" not in options:
        return options
    resolved = dict(options)
    requested = resolved.pop("output_token_limit")
    limit = resolve_output_token_limit(
        requested, capabilities, {key: resolved[key] for key in budget_keys if key in resolved}
    )
    for key in _OUTPUT_TOKEN_KEYS:
        resolved.pop(key, None)
    extra = resolved.get("extra_body")
    if isinstance(extra, dict):
        # SDK extra_body is merged after named arguments and could otherwise
        # silently replace the call-scoped cap on the wire.
        resolved["extra_body"] = {key: value for key, value in extra.items() if key not in _OUTPUT_TOKEN_KEYS}
    resolved[output_key] = limit
    return resolved


def _messages_contain_images(messages: list[LLMMessage]) -> bool:
    for message in messages:
        blocks = (
            message.tool_result.content
            if message.role == "tool" and message.tool_result is not None
            else message.content
        )
        if any(isinstance(block, ImageBlock) for block in blocks):
            return True
    return False


def _messages_contain_tool_loop(messages: list[LLMMessage]) -> bool:
    for message in messages:
        if message.role == "tool" or message.tool_calls:
            return True
    return False
