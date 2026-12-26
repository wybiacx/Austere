"""Runtime configuration for the interactive REPL."""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from austere.app.provider_presets import BUILTIN_PROVIDER_PRESETS
from austere.app.settings_file import ProviderEntry, Settings, resolve_api_key
from austere.core.context import validate_compact_threshold
from austere.core.llm import ModelCapabilities
from austere.core.prompts import (
    BUILTIN_PROMPT_PRESETS,
    RESERVED_PROFILE_NAMES,
    ROLE_PROMPT,
    PromptProfile,
    custom_profile,
)
from austere.core.tools.implementations.web import (
    DEFAULT_MAX_RESULTS,
    DeepSeekSearchConfig,
    TavilySearchConfig,
    WebSearchConfig,
)

__all__ = [
    "DEFAULT_COMPACT_THRESHOLD",
    "DEFAULT_MODELS",
    "DEFAULT_TOKEN_BUDGETS",
    "SUPPORTED_PROVIDERS",
    "ROLE_PROMPT",
    "list_prompt_presets",
    "merge_llm_options",
    "resolve_config",
    "resolve_model_name",
    "resolve_prompt_profile",
    "resolve_provider_model_selection",
    "resolve_reasoning_display",
    "resolve_runtime_settings",
    "resolve_sandbox_writable",
    "resolve_token_budget",
    "resolve_tui_theme",
    "resolve_web_search_config",
]

SUPPORTED_PROVIDERS = BUILTIN_PROVIDER_PRESETS

# Default fraction of the token budget at which compact triggers, used when
# neither the CLI nor setting.json specifies one.
DEFAULT_COMPACT_THRESHOLD = 0.9

DEFAULT_MODELS = {
    "deepseek": "deepseek-v4-pro",
    "openrouter": "openai/gpt-5.4-mini",
}

DEFAULT_TOKEN_BUDGETS = {
    # Built-in provider presets (CLI --provider / no-file path).
    "deepseek": 1_000_000,
    "openrouter": 200_000,
    # setting.json adapter kinds (file aliases); used when the alias omits
    # token_budget in both model and provider defaults.
    "chat_completions": 200_000,
    "anthropic_messages": 1_000_000,
    "openai_responses": 200_000,
}

# The LLM API adapter shapes a setting.json alias may declare as ``type``.
_ADAPTER_KINDS = frozenset({"chat_completions", "anthropic_messages", "openai_responses"})


@dataclass(frozen=True)
class _Selection:
    """The resolved provider/model selection, before env layering."""

    type: str
    model_name: str
    base_url_override: str | None = None
    api_key: str | None = None
    api_key_source: str = "env"
    api_key_env: str | None = None
    file_params: dict = field(default_factory=dict)
    token_budget_default: int | None = None
    compact_threshold: float | None = None
    max_steps: int | None = None
    retry_delays: tuple[float, ...] | None = None
    capabilities: ModelCapabilities | None = None
    openrouter_session: bool = False


def _resolve_selection(provider: str, model: str | None, settings: Settings | None) -> _Selection:
    """Resolve a (provider, model) pair against the optional settings file.

    A ``provider`` that names a ``providers`` alias in ``settings`` follows the
    file path (resolving ``type`` / model aliases / file params); otherwise it is
    treated as a built-in provider exactly as before.
    """
    if settings is not None and provider in settings.providers:
        return _resolve_file_selection(settings.provider(provider), model, settings)

    ptype = provider.lower()
    if ptype not in DEFAULT_MODELS:
        raise ValueError(f"Unknown provider: {provider}")
    return _Selection(
        type=ptype,
        model_name=model or DEFAULT_MODELS[ptype],
        openrouter_session=ptype == "openrouter",
    )


def resolve_provider_model_selection(
    explicit_provider: str | None,
    explicit_model: str | None,
    settings: Settings | None,
) -> tuple[str, str | None]:
    """Resolve provider/model names before full config resolution.

    ``active.model`` is a model alias for file providers and a raw model name
    for built-in presets. Explicit CLI/SDK values always win.
    """
    provider = explicit_provider or (settings.active_provider if settings else None) or "deepseek"
    model = explicit_model
    if model is None and settings is not None and settings.active_provider == provider:
        model = settings.active_model
    return provider, model


def _resolve_file_selection(entry: ProviderEntry, model: str | None, settings: Settings) -> _Selection:
    if not entry.enabled:
        raise ValueError(f"Provider '{entry.alias}' is disabled (enabled=false) in setting.json")

    if model is not None:
        model_entry = entry.models.get(model)
        if model_entry is None:
            raise ValueError(f"Model '{model}' is not defined under provider '{entry.alias}'")
    else:
        alias = settings.active_model if settings.active_provider == entry.alias else None
        model_entry = entry.models.get(alias) if alias else None
        if model_entry is None:
            model_entry = entry.default_model()
        if model_entry is None:
            raise ValueError(f"Provider '{entry.alias}' has no usable (enabled) model")

    # Reject an explicitly selected (--model / active.model) disabled model.
    # default_model() only ever returns enabled entries, so this is a no-op there.
    if not model_entry.enabled:
        raise ValueError(f"Model '{entry.alias}.{model_entry.alias}' is disabled (enabled=false) in setting.json")

    api_key, source = resolve_api_key(entry)

    # Generation params (raw passthrough to the LLM request) merge provider
    # defaults under model params. Runtime keys and capabilities live in their
    # own fields and must not leak into the LLM kwargs.
    gen_defaults = {k: v for k, v in entry.defaults.items() if k not in _RUNTIME_KEYS and k != "capabilities"}
    model_params = {k: v for k, v in model_entry.params.items() if k not in _RUNTIME_KEYS and k != "capabilities"}
    merged = _merge_generation_params(gen_defaults, model_params)

    # Runtime params: per-model override > provider defaults.
    token_budget = (
        model_entry.token_budget
        if model_entry.token_budget is not None
        else _defaults_int(entry.defaults, "token_budget", entry.alias)
    )
    compact_threshold = (
        model_entry.compact_threshold
        if model_entry.compact_threshold is not None
        else _defaults_threshold(entry.defaults, entry.alias)
    )
    max_steps = (
        model_entry.max_steps
        if model_entry.max_steps is not None
        else _defaults_int(entry.defaults, "max_steps", entry.alias)
    )
    retry_delays = (
        model_entry.retry_delays
        if model_entry.retry_delays is not None
        else _defaults_delays(entry.defaults, entry.alias)
    )

    capabilities = ModelCapabilities(**model_entry.capabilities) if model_entry.capabilities else None

    return _Selection(
        type=entry.preset or entry.type,
        model_name=model_entry.model_name,
        base_url_override=entry.base_url,
        api_key=api_key,
        api_key_source=source,
        api_key_env=entry.api_key_env,
        file_params=merged,
        token_budget_default=token_budget,
        compact_threshold=compact_threshold,
        max_steps=max_steps,
        retry_delays=retry_delays,
        capabilities=capabilities,
        openrouter_session=_openrouter_session_enabled(entry),
    )


_RUNTIME_KEYS = ("token_budget", "compact_threshold", "max_steps", "retry_delays")


def _openrouter_session_enabled(entry: ProviderEntry) -> bool:
    if entry.preset != "openrouter":
        return False
    value = entry.preset_options.get("openrouter_session")
    if value is None:
        return True
    if not isinstance(value, bool):
        raise ValueError(f"openrouter_session for provider '{entry.alias}' must be a boolean")
    return value


def _merge_generation_params(*sources: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for source in sources:
        for key, value in source.items():
            if key == "extra_body" and isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = _deep_merge_dicts(merged[key], value)
            else:
                merged[key] = value
    return merged


def _deep_merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        existing = result.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            result[key] = _deep_merge_dicts(existing, value)
        else:
            result[key] = value
    return result


def _defaults_int(defaults: dict, key: str, alias: str) -> int | None:
    value = defaults.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} for provider '{alias}' must be an integer")
    return value


def _defaults_threshold(defaults: dict, alias: str) -> float | None:
    value = defaults.get("compact_threshold")
    if value is None:
        return None
    try:
        return validate_compact_threshold(value)
    except ValueError as exc:
        raise ValueError(f"{exc} (for provider '{alias}')") from exc


def _defaults_delays(defaults: dict, alias: str) -> tuple[float, ...] | None:
    value = defaults.get("retry_delays")
    if value is None:
        return None
    return _validate_retry_delays(value, f"for provider '{alias}'")


def _validate_retry_delays(value: object, where: str) -> tuple[float, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"retry_delays {where} must be a non-empty sequence of positive finite numbers")
    delays: list[float] = []
    for item in value:
        # isfinite: 1e309 overflows to +inf and NaN passes `<= 0` — either
        # would make asyncio.sleep hang a turn instead of exhausting retries.
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) or item <= 0:
            raise ValueError(f"retry_delays {where} must contain only positive finite numbers")
        delays.append(float(item))
    return tuple(delays)


def resolve_model_name(provider: str, model: str | None, settings: Settings | None = None) -> str:
    return _resolve_selection(provider, model, settings).model_name


def resolve_token_budget(
    provider: str,
    token_budget: int | None,
    settings: Settings | None = None,
    model: str | None = None,
) -> int:
    if token_budget is not None:
        return token_budget
    selection = _resolve_selection(provider, model, settings)
    if selection.token_budget_default is not None:
        return selection.token_budget_default
    return DEFAULT_TOKEN_BUDGETS[selection.type]


def resolve_runtime_settings(
    provider: str,
    *,
    token_budget: int | None = None,
    compact_threshold: float | None = None,
    max_steps: int | None = None,
    retry_delays: Sequence[float] | None = None,
    settings: Settings | None = None,
    model: str | None = None,
) -> tuple[int, float, int | None, tuple[float, ...] | None]:
    """Resolve the runtime-global knobs (precedence: explicit arg > file > default).

    Returns ``(token_budget, compact_threshold, max_steps, retry_delays)``.
    Explicit keyword args come from the CLI or ``HeadlessRuntimeConfig``;
    ``None`` means "not set explicitly" so the file value (per-model override
    > provider defaults) or built-in default applies. ``retry_delays`` has no
    CLI flag — its explicit channel is the SDK/headless config; the final
    ``None`` means the built-in schedule in ``austere.core.llm.retry``.
    """
    selection = _resolve_selection(provider, model, settings)
    resolved_budget = resolve_token_budget(provider, token_budget, settings, model)
    if compact_threshold is not None:
        resolved_threshold = validate_compact_threshold(compact_threshold)
    elif selection.compact_threshold is not None:
        resolved_threshold = selection.compact_threshold
    else:
        resolved_threshold = DEFAULT_COMPACT_THRESHOLD
    resolved_max_steps = max_steps if max_steps is not None else selection.max_steps
    if retry_delays is not None:
        resolved_delays = _validate_retry_delays(retry_delays, "from the caller")
    else:
        resolved_delays = selection.retry_delays
    return resolved_budget, resolved_threshold, resolved_max_steps, resolved_delays


def resolve_time_reminder(explicit: bool | None, settings: Settings | None) -> bool:
    """Resolve the time-context reminder toggle (explicit > file > on)."""
    if explicit is not None:
        return explicit
    if settings is not None and settings.context is not None and settings.context.time_reminder is not None:
        return settings.context.time_reminder
    return True


def resolve_sandbox_writable(
    cli_value: list[str] | None,
    settings: Settings | None,
) -> list[str]:
    """Resolve extra sandbox-writable roots (precedence: CLI > file > none).

    The CLI value overrides the file list as a whole (an explicit empty list
    clears the file configuration); ``None`` means "not set on the CLI".
    """
    if cli_value is not None:
        return list(cli_value)
    if settings is not None and settings.sandbox is not None:
        return list(settings.sandbox.writable)
    return []


def resolve_tui_theme(cli_value: str | None, settings: Settings | None) -> str:
    """Resolve the terminal theme mode (precedence: CLI > file > ``auto``)."""
    if cli_value is not None:
        return cli_value
    if settings is not None and settings.tui is not None and settings.tui.theme is not None:
        return settings.tui.theme
    return "auto"


@dataclass(frozen=True)
class PromptPresetChoice:
    name: str
    description: str
    source: str
    path: Path | None = None
    is_default: bool = False
    overrides_builtin: bool = False


def list_prompt_presets(settings: Settings | None) -> tuple[PromptPresetChoice, ...]:
    """Effective main-surface choices without reading any persona files."""
    prompts = settings.prompts if settings is not None else None
    active = prompts.active if prompts is not None and prompts.active is not None else "react"
    choices = {
        "react": PromptPresetChoice("react", "Built-in engineering assistant.", "builtin", is_default=active == "react")
    }
    for name, preset in BUILTIN_PROMPT_PRESETS.items():
        choices[name] = PromptPresetChoice(name, preset.description, "builtin", preset.path, active == name)
    if prompts is not None:
        for name, path in prompts.presets.items():
            choices[name] = PromptPresetChoice(
                name,
                "User-configured persona.",
                "user",
                Path(path),
                active == name,
                name in BUILTIN_PROMPT_PRESETS,
            )
    return tuple(choices[name] for name in sorted(choices))


def resolve_prompt_profile(
    cli_prompt: str | None,
    settings: Settings | None,
) -> PromptProfile | None:
    """Resolve the custom main-surface persona (CLI --prompt > file prompts.active).

    ``None`` means the built-in react profile applies. ``--prompt react`` is
    the explicit escape hatch back to the built-in persona and overrides a
    configured ``prompts.active``. Fail-closed: an unknown preset name, a
    missing/unreadable preset file, or an empty file raises ``ValueError``
    instead of silently falling back to the built-in persona.
    """
    if cli_prompt == "react":
        return None
    if cli_prompt in RESERVED_PROFILE_NAMES:
        raise ValueError(
            f"--prompt {cli_prompt!r} is not a main-surface persona; "
            "only 'react', a built-in preset, or a name from setting.json prompts.presets is accepted"
        )
    prompts = settings.prompts if settings is not None else None
    preset_name = cli_prompt if cli_prompt is not None else (prompts.active if prompts is not None else None)
    if preset_name is None:
        return None
    choice = next((item for item in list_prompt_presets(settings) if item.name == preset_name), None)
    if choice is None or choice.path is None:
        available = [item.name for item in list_prompt_presets(settings)]
        raise ValueError(f"prompt preset {preset_name!r} is not defined; available presets: {available}")
    # Resolve only the selected path: even an unexpandable unused user path
    # must not block listing or selecting a different (possibly shipped) preset.
    path = choice.path.expanduser()
    if not path.is_file():
        raise ValueError(f"prompt preset {preset_name!r} file does not exist or is not a file: {path}")
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"prompt preset {preset_name!r} file {path} could not be read: {exc}") from exc
    if not content.strip():
        raise ValueError(f"prompt preset {preset_name!r} file {path} is empty")
    return custom_profile(content, name=preset_name, source=str(path))


def _env_api_key(provider_type: str) -> str | None:
    # Built-in provider presets.
    if provider_type == "deepseek":
        return os.getenv("DEEPSEEK_API_KEY")
    if provider_type == "openrouter":
        return os.getenv("OPENROUTER_API_KEY")
    # Adapter kinds (file aliases): only the vendor-specific shapes have a
    # canonical env var; chat_completions has none, so the alias must declare an
    # api_key_env or inline api_key.
    if provider_type == "anthropic_messages":
        return os.getenv("ANTHROPIC_API_KEY")
    if provider_type == "openai_responses":
        return os.getenv("OPENAI_API_KEY")
    if provider_type == "chat_completions":
        return None
    raise ValueError(f"Unknown provider: {provider_type}")


def resolve_config(
    provider: str,
    model: str | None,
    *,
    settings: Settings | None = None,
    llm_options: dict[str, Any] | None = None,
) -> dict:
    selection = _resolve_selection(provider, model, settings)
    provider_type = selection.type
    file_params = selection.file_params

    if selection.api_key is not None:
        api_key = selection.api_key
    elif selection.api_key_source == "env_missing":
        # The alias explicitly named an api_key_env that is unset; refuse to fall
        # back to the built-in default key, which would silently use a different
        # account. Name the env var only — never the value.
        raise RuntimeError(
            f"API key env var '{selection.api_key_env}' is configured in setting.json "
            "but is not set; export it or add an inline api_key"
        )
    else:
        api_key = _env_api_key(provider_type)

    if not api_key:
        if provider_type in _ADAPTER_KINDS:
            raise RuntimeError(
                f"No API key configured for the '{provider_type}' provider; set api_key_env or api_key in setting.json"
            )
        raise RuntimeError(f"{provider_type.upper()}_API_KEY not found in environment")

    # Seed core fields + built-in generation defaults, then overlay file params
    # (precedence: file params > built-in default). Generation parameters are no
    # longer read from env vars; tune them in setting.json instead. base_url
    # still falls back to the provider's *_BASE_URL env when unset in the file.
    llm_config: dict = {
        "provider": provider_type,
        "model_name": selection.model_name,
        "api_key": api_key,
    }
    # New profiles let the selected model choose its sampling defaults.
    # Some services reject temperature entirely. Preserve legacy profiles.
    if selection.api_key_source != "saved":
        llm_config["temperature"] = 0.3

    if provider_type == "openrouter":
        llm_config["base_url"] = (
            selection.base_url_override or os.getenv("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1"
        )
        llm_config["extra_body"] = {"reasoning": {"effort": "medium"}}
        llm_config["openrouter_session"] = selection.openrouter_session
    elif provider_type == "deepseek":
        llm_config["base_url"] = (
            selection.base_url_override or os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1"
        )
        llm_config["extra_body"] = {"thinking": {"type": "enabled"}}
        llm_config["reasoning_effort"] = "high"
    # setting.json adapter kinds: base_url comes from the file (chat_completions
    # has no sensible default and is required); no vendor-specific generation
    # defaults are injected — tune everything through the model's params.
    elif provider_type == "chat_completions":
        if not selection.base_url_override:
            raise ValueError("chat_completions provider requires 'base_url' in setting.json")
        llm_config["base_url"] = selection.base_url_override
    elif provider_type == "anthropic_messages":
        llm_config["base_url"] = (
            selection.base_url_override or os.getenv("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"
        )
    elif provider_type == "openai_responses":
        llm_config["base_url"] = (
            selection.base_url_override or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        )

    llm_config = _merge_generation_params(llm_config, file_params)

    if settings is not None and settings.llm_user_agent is not None:
        llm_config["llm_user_agent"] = settings.llm_user_agent

    if provider_type == "deepseek":
        extra_body = llm_config.get("extra_body")
        thinking = extra_body.get("thinking") if isinstance(extra_body, dict) else None
        thinking_type = thinking.get("type") if isinstance(thinking, dict) else "enabled"
        if thinking_type == "disabled":
            llm_config.pop("reasoning_effort", None)

    if selection.capabilities is not None:
        llm_config["capabilities"] = selection.capabilities

    llm_config = merge_llm_options(llm_config, llm_options)
    if selection.api_key_source == "saved":
        if (
            llm_config["base_url"] != selection.base_url_override
            or llm_config["provider"] != provider_type
            or llm_config["api_key"] != api_key
        ):
            raise ValueError("Cannot redirect a saved credential. Run 'austere init' to configure a different service.")
        # Enforce after all caller overrides. The SDK still merges ambient headers later.
        llm_config["bind_credentials"] = True
    return llm_config


def merge_llm_options(llm_config: dict, options: dict[str, Any] | None) -> dict:
    """Overlay embedder ``llm_options`` on a resolved config (top-level keys)."""
    if not options:
        return llm_config
    forbidden = {"provider", "model_name", "api_key"}
    blocked = sorted(forbidden.intersection(options))
    if blocked:
        raise ValueError(f"llm_options cannot override {', '.join(blocked)}")
    return {**llm_config, **dict(options)}


def resolve_safety_review_llm_config(settings: Settings | None) -> dict | None:
    """Resolve the reviewer model for the command safety review (auto_edits mode).

    Returns ``None`` when no ``safety_review`` section is configured — the
    caller falls back to the main session model configuration.
    """
    if settings is None or settings.safety_review is None:
        return None
    entry = settings.safety_review
    return resolve_config(
        entry.provider,
        entry.model,
        settings=settings,
    )


def resolve_web_fetch_llm_config(settings: Settings | None) -> dict | None:
    entry = settings.web_fetch if settings is not None else None
    if entry is None or entry.provider is None:
        return None
    return resolve_config(entry.provider, entry.model, settings=settings)


def resolve_web_search_config(settings: Settings | None) -> WebSearchConfig:
    """Map the optional setting.json ``web_search`` block into core tool config.

    This deliberately does not read API keys: the adapter resolves the key at
    call time, so a missing search key never blocks session startup.
    """
    entry = settings.web_search if settings is not None else None
    if entry is None:
        return WebSearchConfig()

    backend = entry.backend or "tavily"
    max_results = entry.max_results if entry.max_results is not None else DEFAULT_MAX_RESULTS

    tavily = TavilySearchConfig()
    if entry.tavily is not None:
        tavily = TavilySearchConfig(
            api_key_env=entry.tavily.api_key_env or "TAVILY_API_KEY",
            api_key=entry.tavily.api_key,
            base_url=entry.tavily.base_url or "https://api.tavily.com",
            timeout_seconds=(entry.tavily.timeout_seconds if entry.tavily.timeout_seconds is not None else 60),
            include_answer=(entry.tavily.include_answer if entry.tavily.include_answer is not None else "basic"),
            search_depth=entry.tavily.search_depth or "advanced",
        )

    deepseek = DeepSeekSearchConfig()
    if entry.deepseek is not None:
        deepseek = DeepSeekSearchConfig(
            api_key_env=entry.deepseek.api_key_env or "DEEPSEEK_API_KEY",
            api_key=entry.deepseek.api_key,
            base_url=entry.deepseek.base_url or "https://api.deepseek.com/v1",
            timeout_seconds=(entry.deepseek.timeout_seconds if entry.deepseek.timeout_seconds is not None else 20.0),
        )

    return WebSearchConfig(
        backend=backend,
        max_results=max_results,
        tavily=tavily,
        deepseek=deepseek,
    )


def resolve_subagent_selection(
    settings: Settings | None,
    *,
    parent_provider: str,
    parent_model: str | None,
) -> tuple[str, str | None]:
    """Resolve the (provider, model) selection for spawned subagents.

    Without a ``subagent`` section (or without a provider in it) the subagent
    inherits the parent session's resolved selection. When the section names a
    provider, the pair is replaced wholesale: the parent's model alias is not
    carried over, since aliases are only meaningful within their provider.
    """
    if settings is None or settings.subagent is None or settings.subagent.provider is None:
        return parent_provider, parent_model
    entry = settings.subagent
    return entry.provider, entry.model


def resolve_reasoning_display(llm_config: dict) -> str:
    """Return a compact, user-facing reasoning/thinking setting summary."""
    capabilities = llm_config.get("capabilities")
    if isinstance(capabilities, ModelCapabilities) and capabilities.reasoning is False:
        return "off"
    extra_body = llm_config.get("extra_body")
    if isinstance(extra_body, dict):
        thinking = extra_body.get("thinking")
        if isinstance(thinking, dict):
            thinking_type = thinking.get("type")
            if thinking_type == "disabled":
                return "none"

    thinking = llm_config.get("thinking")
    if isinstance(thinking, dict) and thinking.get("type") == "disabled":
        return "none"

    reasoning_effort = llm_config.get("reasoning_effort")
    if isinstance(extra_body, dict) and llm_config.get("provider") in {"chat_completions", "deepseek", "openrouter"}:
        reasoning_effort = extra_body.get("reasoning_effort", reasoning_effort)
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
        if thinking.get("budget_tokens") is not None:
            return f"budget:{thinking['budget_tokens']}"
        if thinking_type:
            return str(thinking_type)

    if not isinstance(extra_body, dict):
        return "default"

    reasoning = extra_body.get("reasoning")
    if isinstance(reasoning, dict):
        effort = reasoning.get("effort")
        if effort:
            return str(effort)
        if reasoning.get("max_tokens") is not None:
            return f"budget:{reasoning['max_tokens']}"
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
