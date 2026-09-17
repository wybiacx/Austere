"""Model-specific reasoning controls, expressed as native parameter patches."""

from __future__ import annotations

from copy import deepcopy
from typing import Any
from urllib.parse import urlsplit

from austere.core.llm.anthropic_messages import DEFAULT_MAX_TOKENS
from austere.core.llm.capabilities import ModelCapabilities

# These are controls, not arbitrary generation/connection overrides.
_CONTROL_KEYS = {
    "reasoning_effort": None,
    "reasoning": {"effort", "max_tokens", "enabled"},
    "thinking": {"type", "budget_tokens"},
    "output_config": {"effort"},
    "extra_body": {"reasoning", "thinking"},
}


def parse_reasoning_options(value: object) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        raise ValueError("reasoning_options must be an object")
    result = {}
    for name, patch in value.items():
        if not isinstance(name, str) or not name.strip() or name == "default":
            raise ValueError("reasoning option names must be non-empty and cannot be 'default'")
        if not isinstance(patch, dict) or not patch:
            raise ValueError("each reasoning option must be a non-empty parameter object")
        _validate_patch(patch)
        result[name] = deepcopy(patch)
    return result


def _validate_patch(patch: dict[str, Any], *, extra: bool = False) -> None:
    allowed = {"reasoning", "thinking"} if extra else _CONTROL_KEYS.keys()
    if patch.keys() - allowed:
        raise ValueError("reasoning options may only change reasoning parameters")
    for key, value in patch.items():
        if value is None:
            continue
        if key == "reasoning_effort":
            if not isinstance(value, str) or not value:
                raise ValueError("reasoning_effort must be a non-empty string")
            continue
        if not isinstance(value, dict):
            raise ValueError("reasoning control groups must be objects or null")
        if key == "extra_body":
            _validate_patch(value, extra=True)
            continue
        if value.keys() - _CONTROL_KEYS[key]:
            raise ValueError("reasoning options contain an unsupported control field")
        for field, item in value.items():
            if item is None:
                continue
            if field in {"effort", "type"} and (not isinstance(item, str) or not item):
                raise ValueError("reasoning effort/type must be a non-empty string")
            if field == "enabled" and not isinstance(item, bool):
                raise ValueError("reasoning.enabled must be a boolean")
            if field in {"max_tokens", "budget_tokens"} and (
                isinstance(item, bool) or not isinstance(item, int) or item <= 0
            ):
                raise ValueError("thinking budgets must be positive integers")


def _apply_patch(base: dict, patch: dict) -> dict:
    result = deepcopy(base)
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict):
            previous = result.get(key)
            merged = _apply_patch(previous if isinstance(previous, dict) else {}, value)
            if merged:
                result[key] = merged
            else:
                result.pop(key, None)
        else:
            result[key] = value
    return result


def apply_reasoning_option(config: dict, patch: dict) -> dict:
    _validate_patch(patch)
    capabilities = config.get("capabilities")
    if isinstance(capabilities, ModelCapabilities) and capabilities.reasoning is False:
        raise ValueError("the selected model explicitly disables reasoning controls")
    provider = config["provider"]
    if provider == "anthropic_messages" and patch.keys() - {"thinking", "output_config"}:
        raise ValueError("Anthropic reasoning controls require thinking/output_config")
    if provider == "openai_responses" and patch.keys() - {"reasoning", "reasoning_effort"}:
        raise ValueError("Responses reasoning controls require reasoning/ reasoning_effort")
    if provider in {"deepseek", "openrouter", "chat_completions"} and patch.keys() - {"reasoning_effort", "extra_body"}:
        raise ValueError("Chat Completions reasoning controls require reasoning_effort/extra_body")
    if provider == "openai_responses" and isinstance(patch.get("reasoning"), dict):
        if any(value is not None and key != "effort" for key, value in patch["reasoning"].items()):
            raise ValueError("Responses reasoning options only support effort")
    result = _apply_patch(config, patch)
    _validate_effective_controls(result)
    return result


def _validate_effective_controls(config: dict) -> None:
    extra = config.get("extra_body") or {}
    for reasoning in (config.get("reasoning"), extra.get("reasoning")):
        if not isinstance(reasoning, dict):
            continue
        if reasoning.get("effort") and reasoning.get("max_tokens") is not None:
            raise ValueError("reasoning effort and token budget are mutually exclusive")
        if reasoning.get("enabled") is False and (
            reasoning.get("effort") not in {None, "none"} or reasoning.get("max_tokens") is not None
        ):
            raise ValueError("disabled reasoning cannot include effort or token budget")
    if config.get("reasoning_effort") and isinstance(config.get("reasoning"), dict):
        effort = config["reasoning"].get("effort")
        if effort is not None and effort != config["reasoning_effort"]:
            raise ValueError("conflicting reasoning effort parameters")
    for thinking in (config.get("thinking"), extra.get("thinking")):
        if not isinstance(thinking, dict):
            continue
        mode = thinking.get("type")
        if mode not in {"enabled", "disabled", "adaptive"}:
            raise ValueError("thinking.type must be enabled, disabled or adaptive")
        budget = thinking.get("budget_tokens")
        if budget is not None:
            if mode != "enabled" or isinstance(budget, bool) or not isinstance(budget, int) or budget <= 0:
                raise ValueError("manual thinking requires an enabled, positive token budget")
            if config["provider"] == "anthropic_messages" and budget < 1024:
                raise ValueError("Anthropic manual thinking requires at least 1024 tokens")
            limit = config.get("max_tokens", DEFAULT_MAX_TOKENS)
            caps = config.get("capabilities")
            if isinstance(caps, ModelCapabilities) and caps.max_output_tokens is not None:
                limit = min(limit, caps.max_output_tokens)
            if not isinstance(limit, int) or budget >= limit:
                raise ValueError("thinking budget must be smaller than the output token limit")
        if mode == "disabled" and config.get("reasoning_effort"):
            raise ValueError("disabled thinking cannot include reasoning_effort")


def builtin_reasoning_options(config: dict) -> dict[str, dict]:
    """Conservative, exact-name catalog; unknown models keep configured defaults.

    Sources (2026-09-17): DeepSeek guides/thinking_mode, OpenAI models/gpt-5.4-mini,
    OpenRouter guides/best-practices/reasoning-tokens, Claude build-with-claude/effort.
    """
    provider = config["provider"]
    model = config["model_name"]
    options: dict[str, dict] = {}
    if provider == "deepseek" and urlsplit(config.get("base_url", "")).hostname == "api.deepseek.com":
        efforts = {
            "deepseek-v4-pro": ("high", "max"),
            "deepseek-v4-flash": ("high", "max"),
            "deepseek-flash": ("low", "high", "max"),
        }.get(model)
        if efforts:
            options["off"] = {
                "reasoning_effort": None,
                "extra_body": {"thinking": {"type": "disabled", "budget_tokens": None}},
            }
            for effort in efforts:
                options[effort] = {
                    "reasoning_effort": effort,
                    "extra_body": {"thinking": {"type": "enabled", "budget_tokens": None}},
                }
    elif provider == "openrouter":
        efforts = {
            "openai/gpt-5.4-mini": ("none", "low", "medium", "high", "xhigh"),
            "anthropic/claude-sonnet-4.6": ("low", "medium", "high"),
        }.get(model, ())
        for effort in efforts:
            options[effort] = {
                "reasoning_effort": None,
                "extra_body": {"reasoning": {"effort": effort, "enabled": None, "max_tokens": None}},
            }
    elif provider in {"chat_completions", "openai_responses"} and model in {"gpt-5.4-mini", "gpt-5.4-mini-2026-03-17"}:
        for effort in ("none", "low", "medium", "high", "xhigh"):
            if provider == "openai_responses":
                options[effort] = {"reasoning_effort": None, "reasoning": {"effort": effort, "max_tokens": None}}
            else:
                options[effort] = {"reasoning_effort": effort}
    elif provider == "anthropic_messages" and model == "claude-sonnet-4-6":
        for effort in ("low", "medium", "high"):
            options[effort] = {
                "thinking": {"type": "adaptive", "budget_tokens": None},
                "output_config": {"effort": effort},
            }
    return options
