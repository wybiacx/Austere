"""Runtime configuration for the interactive REPL."""

import os

from austere.core.prompts.catalog import ROLE_PROMPT

__all__ = [
    "DEFAULT_MODELS",
    "DEFAULT_TOKEN_BUDGETS",
    "SUPPORTED_PROVIDERS",
    "ROLE_PROMPT",
    "resolve_config",
    "resolve_model_name",
    "resolve_reasoning_display",
    "resolve_token_budget",
]

SUPPORTED_PROVIDERS = ("deepseek", "openrouter", "local", "anthropic", "openai")

DEFAULT_MODELS = {
    "deepseek": "deepseek-v4-pro",
    "openrouter": "openai/gpt-5.4-mini",
    "local": "Qwen3.6-27B",
    "anthropic": "claude-sonnet-4-5",
    "openai": "gpt-5.4-mini",
}

DEFAULT_TOKEN_BUDGETS = {
    "deepseek": 1_000_000,
    "openrouter": 200_000,
    "local": 200_000,
    "anthropic": 1_000_000,
    "openai": 200_000,
}


def resolve_model_name(provider: str, model: str | None) -> str:
    provider = provider.lower()
    if provider not in DEFAULT_MODELS:
        raise ValueError(f"Unknown provider: {provider}")
    return model or DEFAULT_MODELS[provider]


def resolve_token_budget(provider: str, token_budget: int | None) -> int:
    if token_budget is not None:
        return token_budget
    provider = provider.lower()
    if provider not in DEFAULT_TOKEN_BUDGETS:
        raise ValueError(f"Unknown provider: {provider}")
    return DEFAULT_TOKEN_BUDGETS[provider]


_DEEPSEEK_THINKING_TYPES = frozenset({"enabled", "disabled"})
_DEEPSEEK_REASONING_EFFORTS = frozenset({"high", "max"})
_DEEPSEEK_REASONING_EFFORT_ALIASES = {"low": "high", "medium": "high", "xhigh": "max"}
_OPENROUTER_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})
_OPENAI_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})
_ANTHROPIC_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_ANTHROPIC_THINKING_TYPES = frozenset({"adaptive", "disabled"})


def _normalize_env(name: str) -> str | None:
    value = os.getenv(name)
    if value is None:
        return None
    return value.strip().lower()


def _resolve_deepseek_reasoning_effort(raw: str | None) -> str:
    if raw is None:
        return "high"
    if raw in _DEEPSEEK_REASONING_EFFORTS:
        return raw
    return _DEEPSEEK_REASONING_EFFORT_ALIASES.get(raw, "high")


def resolve_config(provider: str, model: str | None, *, require_api_key: bool = True) -> dict:
    provider = provider.lower()
    model_name = resolve_model_name(provider, model)

    if provider == "deepseek":
        api_key = os.getenv("DEEPSEEK_API_KEY")
    elif provider == "openrouter":
        api_key = os.getenv("OPENROUTER_API_KEY")
    elif provider == "local":
        api_key = "not-needed"
    elif provider == "anthropic":
        api_key = os.getenv("ANTHROPIC_API_KEY")
    elif provider == "openai":
        api_key = os.getenv("OPENAI_API_KEY")
    else:
        raise ValueError(f"Unknown provider: {provider}")

    if not api_key and require_api_key:
        raise RuntimeError(f"{provider.upper()}_API_KEY not found in environment")
    if not api_key:
        api_key = "replay-not-needed"

    llm_config: dict = {
        "provider": provider,
        "model_name": model_name,
        "api_key": api_key,
        "temperature": 0.3,
    }
    if provider == "openrouter":
        llm_config["base_url"] = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
        reasoning_effort = _normalize_env("OPENROUTER_REASONING_EFFORT")
        if reasoning_effort in _OPENROUTER_REASONING_EFFORTS:
            llm_config["extra_body"] = {"reasoning": {"effort": reasoning_effort}}
        else:
            llm_config["extra_body"] = {"reasoning": {"effort": "medium"}}
    elif provider == "deepseek":
        llm_config["base_url"] = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
        thinking_type = _normalize_env("DEEPSEEK_THINKING_TYPE")
        if thinking_type not in _DEEPSEEK_THINKING_TYPES:
            thinking_type = "enabled"
        llm_config["extra_body"] = {"thinking": {"type": thinking_type}}
        if thinking_type != "disabled":
            reasoning_effort = _resolve_deepseek_reasoning_effort(_normalize_env("DEEPSEEK_REASONING_EFFORT"))
            llm_config["reasoning_effort"] = reasoning_effort
    elif provider == "local":
        llm_config["base_url"] = os.getenv("LOCAL_BASE_URL", "http://127.0.0.1:8000/v1")
    elif provider == "anthropic":
        llm_config["base_url"] = os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        llm_config["max_tokens"] = int(os.getenv("ANTHROPIC_MAX_TOKENS", "64000"))
        effort = _normalize_env("ANTHROPIC_EFFORT")
        if effort in _ANTHROPIC_EFFORTS:
            llm_config["output_config"] = {"effort": effort}
        thinking_type = _normalize_env("ANTHROPIC_THINKING_TYPE")
        if thinking_type in _ANTHROPIC_THINKING_TYPES:
            llm_config["thinking"] = {"type": thinking_type}
    elif provider == "openai":
        llm_config["base_url"] = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        reasoning_effort = _normalize_env("OPENAI_REASONING_EFFORT")
        if reasoning_effort in _OPENAI_REASONING_EFFORTS:
            llm_config["reasoning_effort"] = reasoning_effort

    return llm_config


def resolve_reasoning_display(llm_config: dict) -> str:
    """Return a compact, user-facing reasoning/thinking setting summary."""
    extra_body = llm_config.get("extra_body")
    if isinstance(extra_body, dict):
        thinking = extra_body.get("thinking")
        if isinstance(thinking, dict):
            thinking_type = thinking.get("type")
            if thinking_type == "disabled":
                return "none"

    reasoning_effort = llm_config.get("reasoning_effort")
    if reasoning_effort:
        return str(reasoning_effort)

    reasoning = llm_config.get("reasoning")
    if isinstance(reasoning, dict):
        effort = reasoning.get("effort")
        if effort:
            return str(effort)

    output_config = llm_config.get("output_config")
    if isinstance(output_config, dict):
        effort = output_config.get("effort")
        if effort:
            return str(effort)

    thinking = llm_config.get("thinking")
    if isinstance(thinking, dict):
        thinking_type = thinking.get("type")
        if thinking_type == "disabled":
            return "none"

    if not isinstance(extra_body, dict):
        return "default"

    reasoning = extra_body.get("reasoning")
    if isinstance(reasoning, dict):
        effort = reasoning.get("effort")
        if effort:
            return str(effort)
        enabled = reasoning.get("enabled")
        if enabled is True:
            return "auto"
        if enabled is False:
            return "off"

    thinking = extra_body.get("thinking")
    if isinstance(thinking, dict):
        thinking_type = thinking.get("type")
        if thinking_type == "enabled":
            return "auto"
        if thinking_type == "disabled":
            return "off"
        if thinking_type:
            return str(thinking_type)

    return "default"
