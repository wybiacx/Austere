"""Model-specific reasoning controls, expressed as native parameter patches."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from austere.core.llm.anthropic_messages import DEFAULT_MAX_TOKENS
from austere.core.llm.capabilities import ModelCapabilities

# These are controls, not arbitrary generation/connection overrides.
_CONTROL_KEYS = {
    "reasoning_effort": None,
    "reasoning": {"effort", "max_tokens", "enabled"},
    "thinking": {"type", "budget_tokens"},
    "output_config": {"effort"},
    "extra_body": {"reasoning", "thinking", "reasoning_effort"},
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
    allowed = _CONTROL_KEYS["extra_body"] if extra else _CONTROL_KEYS.keys()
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


def only_reasoning_changes(before: dict, after: dict) -> bool:
    reset = {
        key: None if fields is None else dict.fromkeys(fields)
        for key, fields in _CONTROL_KEYS.items()
        if key != "extra_body"
    }
    reset["extra_body"] = {key: reset[key] for key in _CONTROL_KEYS["extra_body"]}
    return _apply_patch(before, reset) == _apply_patch(after, reset)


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


_COMMON_EFFORTS = ("low", "medium", "high", "xhigh")
_DEEPSEEK_EFFORTS = {
    "deepseek-v4-pro": ("off", "high", "max"),
    "deepseek-v4-flash": ("off", "high", "max"),
    "deepseek-flash": ("off", "low", "high", "max"),
}


@dataclass(frozen=True)
class ReasoningControls:
    options: dict[str, dict]
    accepts_native: bool = False
    source: str = ""
    disabled_reason: str = ""


def is_native_effort(value: str) -> bool:
    return (
        bool(value)
        and value != "default"
        and all(char.isprintable() and not char.isspace() and char not in "\"'" for char in value)
    )


def _native_route(config: dict) -> str:
    provider = config["provider"]
    extra = config.get("extra_body") or {}
    groups = [config.get("reasoning") or {}, extra.get("reasoning") or {}]
    thinking = [config.get("thinking") or {}, extra.get("thinking") or {}]
    # A token budget is an explicit choice, not an implicit low/medium/high scale.
    if any(group.get("max_tokens") is not None for group in groups) or any(
        group.get("budget_tokens") is not None for group in thinking
    ):
        return ""
    if provider == "anthropic_messages":
        return "adaptive" if config["model_name"] == "claude-sonnet-4-6" else "anthropic"
    if provider == "openai_responses":
        values = [config.get("reasoning_effort"), groups[0].get("effort")]
        route = "responses"
    elif provider in {"chat_completions", "deepseek", "openrouter"}:
        values = [extra.get("reasoning_effort", config.get("reasoning_effort")), groups[1].get("effort")]
        if provider == "openrouter" or isinstance(extra.get("reasoning"), dict):
            route = "router"
        elif (
            provider == "deepseek"
            or config["model_name"] in _DEEPSEEK_EFFORTS
            or thinking[1].get("type") in {"enabled", "disabled"}
        ):
            route = "deepseek"
        else:
            route = "chat"
    else:
        return ""
    if len({value for value in values if value is not None}) > 1:
        raise ValueError("conflicting reasoning effort parameters")
    return route


def native_reasoning_patch(config: dict, effort: str) -> dict:
    if not is_native_effort(effort):
        raise ValueError("native effort must be a single unquoted token")
    route = _native_route(config)
    if route == "deepseek":
        return {
            "reasoning_effort": None if effort == "off" else effort,
            "extra_body": {
                "reasoning_effort": None,
                "thinking": {"type": "disabled" if effort == "off" else "enabled", "budget_tokens": None},
            },
        }
    if route == "router":
        return {
            "reasoning_effort": None,
            "extra_body": {
                "reasoning_effort": None,
                "reasoning": {"effort": effort, "enabled": None, "max_tokens": None},
            },
        }
    if route == "responses":
        return {"reasoning_effort": None, "reasoning": {"effort": effort, "max_tokens": None, "enabled": None}}
    if route == "chat":
        # The SDK overlays extra_body onto the final JSON after its named args.
        return {"reasoning_effort": effort, "extra_body": {"reasoning_effort": None}}
    if route in {"anthropic", "adaptive"}:
        patch = {"output_config": {"effort": effort}}
        if route == "adaptive":
            patch["thinking"] = {"type": "adaptive", "budget_tokens": None}
        return patch
    raise ValueError("the selected model requires explicit reasoning options")


def reasoning_controls(config: dict, explicit: dict[str, dict] | None = None) -> ReasoningControls:
    caps = config.get("capabilities")
    if isinstance(caps, ModelCapabilities) and caps.reasoning is False:
        return ReasoningControls({}, disabled_reason="reasoning_disabled")
    if explicit == {}:
        return ReasoningControls({}, disabled_reason="options_disabled")
    if explicit is not None:
        # Named patches may intentionally repair conflicting defaults. Only raw
        # input requires an unambiguous native parameter path beforehand.
        try:
            route = _native_route(config)
        except ValueError:
            route = ""
        return ReasoningControls(deepcopy(explicit), bool(route), "custom")
    route = _native_route(config)
    if not route:
        return ReasoningControls({}, disabled_reason="budget_only")
    provider, model = config["provider"], config["model_name"]
    # Model names refine recommendations; they never gate native effort input.
    known = None
    if route == "deepseek":
        known = _DEEPSEEK_EFFORTS.get(model)
        fallback = ("off", "high", "max")
    else:
        fallback = _COMMON_EFFORTS
        if provider == "openrouter":
            known = {
                "openai/gpt-5.4-mini": ("none", "low", "medium", "high", "xhigh"),
                "anthropic/claude-sonnet-4.6": ("low", "medium", "high"),
            }.get(model)
        elif provider in {"chat_completions", "openai_responses"} and model in {
            "gpt-5.4-mini",
            "gpt-5.4-mini-2026-03-17",
        }:
            known = ("none", "low", "medium", "high", "xhigh")
        elif route == "adaptive":
            known = ("low", "medium", "high")
    options = {effort: native_reasoning_patch(config, effort) for effort in known or fallback}
    return ReasoningControls(options, True, "builtin" if known else "protocol")


def builtin_reasoning_options(config: dict) -> dict[str, dict]:
    return reasoning_controls(config).options
