"""User settings file (``~/.austere/setting.json``) for LLM providers/models.

This is an optional, additive layer on top of the built-in provider defaults and
environment variables. When the file is absent, :func:`load_settings` returns
``None`` and the CLI behaves exactly as before.

Structure::

    {
      "active": {"provider": "<alias>", "model": "<alias>"},
      "llm_user_agent": "austere/0.1",
      "safety_review": {
        "provider": "<alias>",
        "model": "<alias>",
        "timeout_seconds": 12
      },
      "subagent": {
        "provider": "<alias>",
        "model": "<alias>",
        "timeout_seconds": 1200
      },
      "sandbox": {
        "writable": ["~/.gradle", "/opt/shared-cache"]
      },
      "prompts": {
        "active": "<name>",
        "presets": {"<name>": "~/.austere/prompts/reviewer.md"}
      },
      "tui": {
        "theme": "auto|dark|light"
      },
      "providers": {
        "<alias>": {
          "type": "chat_completions|anthropic_messages|openai_responses",
          "preset": "deepseek|openrouter",
          "base_url": "...",                    # required for plain chat_completions
          "api_key_env": "DEEPSEEK_API_KEY",   # preferred: env var name
          "api_key": "sk-...",                  # optional inline (discouraged)
          "enabled": true,
          "defaults": {"token_budget": 1000000},
          "models": {
            "<alias>": {
              "model_name": "deepseek-v4-pro",
              "enabled": true,
              "params": {"reasoning_effort": "max"}
            }
          }
        }
      }
    }

``type`` is the LLM API adapter shape, not a vendor name: ``chat_completions``
(OpenAI Chat Completions, e.g. DeepSeek / OpenRouter / vLLM), ``anthropic_messages``
(Anthropic Messages API), or ``openai_responses`` (OpenAI Responses API). ``preset``
is optional and lets a file alias reuse a built-in provider preset such as
``openrouter`` while still defining its own model aliases. Precedence is resolved
elsewhere (CLI > file > built-in defaults). This module only parses and validates
the file shape.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from austere.app.credentials import bound_key
from austere.app.provider_presets import BUILTIN_PRESET_TYPES, BUILTIN_PROVIDER_PRESETS
from austere.app.reasoning import parse_reasoning_options
from austere.core.context import validate_compact_threshold
from austere.core.prompts import BUILTIN_PROMPT_PRESETS, RESERVED_PROFILE_NAMES

__all__ = [
    "DEFAULT_SETTINGS_PATH",
    "ModelEntry",
    "PromptsSettings",
    "ProviderEntry",
    "SafetyReviewEntry",
    "SandboxSettings",
    "Settings",
    "SubagentEntry",
    "TUI_THEMES",
    "TuiSettings",
    "DeepSeekSearchEntry",
    "TavilySearchEntry",
    "WebFetchEntry",
    "WebSearchEntry",
    "SettingsError",
    "load_settings",
    "resolve_api_key",
]

DEFAULT_SETTINGS_PATH = Path.home() / ".austere" / "setting.json"

# LLM API adapter shapes a file alias may reference via ``type``.
_KNOWN_TYPES = frozenset({"chat_completions", "anthropic_messages", "openai_responses"})

# Terminal color themes (``tui.theme`` / ``--theme``). The app layer does not
# import the TUI; the TUI's own list (``austere.tui.terminal_background``) is
# kept equal to this one by a test.
TUI_THEMES = ("auto", "dark", "light")


class SettingsError(ValueError):
    """Raised when ``setting.json`` exists but is malformed or invalid."""


@dataclass(frozen=True)
class ModelEntry:
    alias: str
    model_name: str
    enabled: bool = True
    params: dict = field(default_factory=dict)
    capabilities: dict = field(default_factory=dict)
    reasoning_options: dict[str, dict] | None = field(default=None, kw_only=True)
    token_budget: int | None = None
    compact_threshold: float | None = None
    max_steps: int | None = None
    # LLM retry backoff schedule in seconds; the length IS the retry budget.
    retry_delays: tuple[float, ...] | None = None


@dataclass(frozen=True)
class ProviderEntry:
    alias: str
    type: str
    preset: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    api_key: str | None = None
    enabled: bool = True
    defaults: dict = field(default_factory=dict)
    preset_options: dict = field(default_factory=dict)
    models: dict[str, ModelEntry] = field(default_factory=dict)
    credential_ref: str | None = None
    credentials_path: Path | None = None

    def default_model(self) -> ModelEntry | None:
        """Return the first enabled model, or None when none are usable."""
        for entry in self.models.values():
            if entry.enabled:
                return entry
        return None


@dataclass(frozen=True)
class SafetyReviewEntry:
    """Reviewer model for the command safety review (auto_edits mode).

    ``provider``/``model`` reference aliases the same way ``active`` does.
    When the section is absent the reviewer falls back to the main session
    model configuration.
    """

    provider: str
    model: str | None = None
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class WebFetchEntry:
    """Optional dedicated model and total deadline for web page queries."""

    provider: str | None = None
    model: str | None = None
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class TavilySearchEntry:
    api_key_env: str | None = None
    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = None
    timeout_seconds: int | None = None
    include_answer: str | bool | None = None
    search_depth: str | None = None


@dataclass(frozen=True)
class DeepSeekSearchEntry:
    api_key_env: str | None = None
    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = None
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class WebSearchEntry:
    """Optional web_search backend selection and per-backend settings.

    ``backend`` chooses the adapter; the ``tavily`` / ``deepseek`` blocks hold
    connection overrides for each adapter independently. Absent fields fall
    back to the built-in defaults in the core search config.
    """

    backend: str | None = None
    max_results: int | None = None
    tavily: TavilySearchEntry | None = None
    deepseek: DeepSeekSearchEntry | None = None


@dataclass(frozen=True)
class SubagentEntry:
    """Model and budget overrides for spawned read-only subagents.

    Every field is optional: with the section absent (or a field unset) the
    subagent inherits the parent session's resolved provider/model and the
    built-in timeout default. Unlike ``safety_review``, ``provider`` may be
    omitted while other fields are set.
    """

    provider: str | None = None
    model: str | None = None
    timeout_seconds: float | None = None
    # Cap on concurrently running background spawns; a spawn over the cap
    # returns an error tool result (no queueing).
    max_concurrent: int | None = None


@dataclass(frozen=True)
class SandboxSettings:
    """Sandbox tool-mode options (``--tool-mode sandbox`` only).

    ``writable`` lists extra directories the shell sandbox may write to,
    treated like workspace roots (git-metadata protection included). Only the
    shape is validated here; path existence and the hard deny-list are
    enforced fail-closed at execution-tool configure time.
    """

    writable: tuple[str, ...] = ()


@dataclass(frozen=True)
class PromptsSettings:
    """Named custom system-prompt presets for the main surface.

    ``presets`` maps preset names to markdown file paths (stored verbatim, no
    expansion), overriding same-named shipped presets; ``active`` selects a
    configured or shipped preset. Only the shape is
    validated here; file existence and non-empty content are enforced
    fail-closed when the preset is resolved into a profile.
    """

    presets: dict[str, str] = field(default_factory=dict)
    active: str | None = None


@dataclass(frozen=True)
class TuiSettings:
    """Terminal UI options.

    ``theme`` is one of :data:`TUI_THEMES`; ``auto`` (the default when unset)
    reads COLORFGBG once at startup and falls back to dark.
    """

    theme: str | None = None


@dataclass(frozen=True)
class ContextSettings:
    """Runtime context options.

    ``time_reminder`` toggles the current-local-time runtime reminder; ``None``
    (unset) keeps the default (on).
    """

    time_reminder: bool | None = None


@dataclass(frozen=True)
class Settings:
    providers: dict[str, ProviderEntry] = field(default_factory=dict)
    active_provider: str | None = None
    active_model: str | None = None
    llm_user_agent: str | None = None
    safety_review: SafetyReviewEntry | None = None
    subagent: SubagentEntry | None = None
    web_fetch: WebFetchEntry | None = None
    web_search: WebSearchEntry | None = None
    sandbox: SandboxSettings | None = None
    prompts: PromptsSettings | None = None
    tui: TuiSettings | None = None
    context: ContextSettings | None = None

    def provider(self, alias: str) -> ProviderEntry | None:
        return self.providers.get(alias)


def load_settings(path: Path | str | None = None) -> Settings | None:
    """Load and validate the settings file.

    Returns ``None`` when the file does not exist (fully backward compatible).
    Raises :class:`SettingsError` when it exists but cannot be parsed/validated.
    """
    settings_path = Path(path) if path is not None else DEFAULT_SETTINGS_PATH
    if not settings_path.exists():
        return None

    try:
        raw = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SettingsError(f"Failed to read settings file {settings_path}: {exc}") from exc

    return parse_settings(raw, settings_path, personal=path is None)


def parse_settings(raw: object, settings_path: Path, *, personal: bool = False) -> Settings:
    if not isinstance(raw, dict):
        raise SettingsError(f"Settings file {settings_path} must contain a JSON object")

    providers = _parse_providers(raw.get("providers"), settings_path, personal=personal)
    active_provider, active_model = _parse_active(raw.get("active"), providers, settings_path)
    return Settings(
        providers=providers,
        active_provider=active_provider,
        active_model=active_model,
        llm_user_agent=_opt_str(raw.get("llm_user_agent"), "llm_user_agent", settings_path),
        safety_review=_parse_safety_review(raw.get("safety_review"), providers, settings_path),
        subagent=_parse_subagent(raw.get("subagent"), providers, settings_path),
        web_fetch=_parse_web_fetch(raw.get("web_fetch"), providers, settings_path),
        web_search=_parse_web_search(raw.get("web_search"), settings_path),
        sandbox=_parse_sandbox(raw.get("sandbox"), settings_path),
        prompts=_parse_prompts(raw.get("prompts"), settings_path),
        tui=_parse_tui(raw.get("tui"), settings_path),
        context=_parse_context(raw.get("context"), settings_path),
    )


def _parse_providers(raw: object, settings_path: Path, *, personal: bool) -> dict[str, ProviderEntry]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SettingsError(f"'providers' in {settings_path} must be an object")

    providers: dict[str, ProviderEntry] = {}
    for alias, value in raw.items():
        if not isinstance(value, dict):
            raise SettingsError(f"Provider '{alias}' in {settings_path} must be an object")

        preset = _opt_str(value.get("preset"), f"providers.{alias}.preset", settings_path)
        if preset is not None:
            preset = preset.lower()
            if preset not in BUILTIN_PRESET_TYPES:
                raise SettingsError(
                    f"Provider '{alias}' has invalid 'preset' {preset!r}; "
                    f"expected one of {sorted(BUILTIN_PRESET_TYPES)}"
                )

        raw_type = value.get("type")
        if raw_type is None and preset is not None:
            ptype = BUILTIN_PRESET_TYPES[preset]
        elif isinstance(raw_type, str) and raw_type.lower() in _KNOWN_TYPES:
            ptype = raw_type.lower()
        else:
            raise SettingsError(
                f"Provider '{alias}' has invalid 'type' {raw_type!r}; expected one of {sorted(_KNOWN_TYPES)}"
            )

        if preset is not None and ptype != BUILTIN_PRESET_TYPES[preset]:
            raise SettingsError(
                f"Provider '{alias}' preset '{preset}' requires type '{BUILTIN_PRESET_TYPES[preset]}', got '{ptype}'"
            )

        base_url = _opt_str(value.get("base_url"), f"providers.{alias}.base_url", settings_path)
        if ptype == "chat_completions" and preset is None and not base_url:
            raise SettingsError(
                f"Provider '{alias}' of type 'chat_completions' requires a 'base_url' in {settings_path}"
            )

        ref = _opt_non_empty_str(value.get("credential_ref"), f"providers.{alias}.credential_ref", settings_path)
        if ref is not None:
            if not base_url or value.get("api_key_env") is not None or value.get("api_key") is not None:
                raise SettingsError(f"Provider '{alias}' with credential_ref needs base_url and no other key source")
            _opt_http_url(base_url, f"providers.{alias}.base_url", settings_path)
        providers[alias] = ProviderEntry(
            credential_ref=ref,
            credentials_path=settings_path.with_name("credentials.json") if personal and ref else None,
            alias=alias,
            type=ptype,
            preset=preset,
            base_url=base_url,
            api_key_env=_opt_str(value.get("api_key_env"), f"providers.{alias}.api_key_env", settings_path),
            api_key=_opt_str(value.get("api_key"), f"providers.{alias}.api_key", settings_path),
            enabled=_as_bool(value.get("enabled", True), f"providers.{alias}.enabled", settings_path),
            defaults=_as_dict(value.get("defaults", {}), f"providers.{alias}.defaults", settings_path),
            preset_options=_as_dict(
                value.get("preset_options", {}), f"providers.{alias}.preset_options", settings_path
            ),
            models=_parse_models(value.get("models"), alias, settings_path),
        )
    return providers


def _parse_models(raw: object, provider_alias: str, settings_path: Path) -> dict[str, ModelEntry]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SettingsError(f"'models' for provider '{provider_alias}' in {settings_path} must be an object")

    models: dict[str, ModelEntry] = {}
    for alias, value in raw.items():
        if not isinstance(value, dict):
            raise SettingsError(f"Model '{provider_alias}.{alias}' in {settings_path} must be an object")
        model_name = value.get("model_name")
        if not isinstance(model_name, str) or not model_name:
            raise SettingsError(f"Model '{provider_alias}.{alias}' is missing a non-empty 'model_name'")
        where = f"models.{provider_alias}.{alias}"
        reasoning_options = None
        if "reasoning_options" in value:
            try:
                reasoning_options = parse_reasoning_options(value["reasoning_options"])
            except ValueError as exc:
                raise SettingsError(f"Invalid reasoning_options for '{provider_alias}.{alias}': {exc}") from None
        models[alias] = ModelEntry(
            alias=alias,
            model_name=model_name,
            enabled=_as_bool(value.get("enabled", True), f"{where}.enabled", settings_path),
            params=_as_dict(value.get("params", {}), f"{where}.params", settings_path),
            capabilities=_as_capabilities(value.get("capabilities", {}), f"{where}.capabilities", settings_path),
            reasoning_options=reasoning_options,
            token_budget=_opt_int(value.get("token_budget"), f"{where}.token_budget", settings_path),
            compact_threshold=_opt_threshold(
                value.get("compact_threshold"), f"{where}.compact_threshold", settings_path
            ),
            max_steps=_opt_int(value.get("max_steps"), f"{where}.max_steps", settings_path),
            retry_delays=_opt_delays(value.get("retry_delays"), f"{where}.retry_delays", settings_path),
        )
    return models


def _parse_active(
    raw: object, providers: dict[str, ProviderEntry], settings_path: Path
) -> tuple[str | None, str | None]:
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        raise SettingsError(f"'active' in {settings_path} must be an object")

    provider = _opt_str(raw.get("provider"), "active.provider", settings_path)
    model = _opt_str(raw.get("model"), "active.model", settings_path)

    if provider is not None and provider not in providers and provider.lower() not in BUILTIN_PROVIDER_PRESETS:
        raise SettingsError(
            f"active.provider '{provider}' is not defined under 'providers' "
            f"and is not a built-in preset in {settings_path}"
        )
    if model is not None:
        if provider is None:
            raise SettingsError(f"active.model '{model}' set without active.provider in {settings_path}")
        if provider in providers and model not in providers[provider].models:
            raise SettingsError(f"active.model '{model}' is not defined under provider '{provider}' in {settings_path}")
    return provider, model


def _parse_safety_review(
    raw: object, providers: dict[str, ProviderEntry], settings_path: Path
) -> SafetyReviewEntry | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'safety_review' in {settings_path} must be an object")

    provider = _opt_str(raw.get("provider"), "safety_review.provider", settings_path)
    if not provider:
        raise SettingsError(f"'safety_review' in {settings_path} requires a non-empty 'provider'")
    if provider not in providers and provider.lower() not in BUILTIN_PROVIDER_PRESETS:
        raise SettingsError(
            f"safety_review.provider '{provider}' is not defined under 'providers' "
            f"and is not a built-in preset in {settings_path}"
        )

    model = _opt_str(raw.get("model"), "safety_review.model", settings_path)
    if model is not None and provider in providers and model not in providers[provider].models:
        raise SettingsError(
            f"safety_review.model '{model}' is not defined under provider '{provider}' in {settings_path}"
        )

    timeout_raw = raw.get("timeout_seconds")
    timeout_seconds: float | None = None
    if timeout_raw is not None:
        if isinstance(timeout_raw, bool) or not isinstance(timeout_raw, (int, float)):
            raise SettingsError(f"'safety_review.timeout_seconds' in {settings_path} must be a positive number")
        if float(timeout_raw) <= 0:
            raise SettingsError(f"'safety_review.timeout_seconds' in {settings_path} must be a positive number")
        timeout_seconds = float(timeout_raw)

    return SafetyReviewEntry(provider=provider, model=model, timeout_seconds=timeout_seconds)


def _parse_subagent(raw: object, providers: dict[str, ProviderEntry], settings_path: Path) -> SubagentEntry | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'subagent' in {settings_path} must be an object")

    provider = _opt_str(raw.get("provider"), "subagent.provider", settings_path)
    if provider is not None:
        if not provider:
            raise SettingsError(f"'subagent.provider' in {settings_path} must be non-empty")
        if provider not in providers and provider.lower() not in BUILTIN_PROVIDER_PRESETS:
            raise SettingsError(
                f"subagent.provider '{provider}' is not defined under 'providers' "
                f"and is not a built-in preset in {settings_path}"
            )

    model = _opt_str(raw.get("model"), "subagent.model", settings_path)
    if model is not None:
        if provider is None:
            raise SettingsError(f"subagent.model '{model}' set without subagent.provider in {settings_path}")
        if provider in providers and model not in providers[provider].models:
            raise SettingsError(
                f"subagent.model '{model}' is not defined under provider '{provider}' in {settings_path}"
            )

    max_concurrent = _opt_int(raw.get("max_concurrent"), "subagent.max_concurrent", settings_path)
    if max_concurrent is not None and max_concurrent <= 0:
        raise SettingsError(f"'subagent.max_concurrent' in {settings_path} must be a positive integer")

    timeout_raw = raw.get("timeout_seconds")
    timeout_seconds: float | None = None
    if timeout_raw is not None:
        if isinstance(timeout_raw, bool) or not isinstance(timeout_raw, (int, float)) or float(timeout_raw) <= 0:
            raise SettingsError(f"'subagent.timeout_seconds' in {settings_path} must be a positive number")
        timeout_seconds = float(timeout_raw)

    return SubagentEntry(
        provider=provider,
        model=model,
        timeout_seconds=timeout_seconds,
        max_concurrent=max_concurrent,
    )


def _parse_web_fetch(raw: object, providers: dict[str, ProviderEntry], settings_path: Path) -> WebFetchEntry | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'web_fetch' in {settings_path} must be an object")
    provider = _opt_str(raw.get("provider"), "web_fetch.provider", settings_path)
    model = _opt_str(raw.get("model"), "web_fetch.model", settings_path)
    if provider is not None:
        if not provider or (provider not in providers and provider.lower() not in BUILTIN_PROVIDER_PRESETS):
            raise SettingsError(f"web_fetch.provider '{provider}' is not a configured provider or built-in preset")
    if model is not None:
        if not provider:
            raise SettingsError("web_fetch.model requires web_fetch.provider")
        if provider in providers and model not in providers[provider].models:
            raise SettingsError(f"web_fetch.model '{model}' is not defined under provider '{provider}'")
    timeout = raw.get("timeout_seconds")
    if timeout is not None:
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise SettingsError("web_fetch.timeout_seconds must be a finite positive number")
        timeout = float(timeout)
    return WebFetchEntry(provider=provider, model=model, timeout_seconds=timeout)


def _parse_web_search(raw: object, settings_path: Path) -> WebSearchEntry | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'web_search' in {settings_path} must be an object")

    backend = _opt_str(raw.get("backend"), "web_search.backend", settings_path)
    if backend is not None:
        backend = backend.lower()
        if backend not in {"tavily", "deepseek"}:
            raise SettingsError(f"'web_search.backend' in {settings_path} must be one of 'tavily', 'deepseek'")

    max_results = _opt_int(raw.get("max_results"), "web_search.max_results", settings_path)
    if max_results is not None and not 1 <= max_results <= 10:
        raise SettingsError(f"'web_search.max_results' in {settings_path} must be between 1 and 10")

    return WebSearchEntry(
        backend=backend,
        max_results=max_results,
        tavily=_parse_tavily_search(raw.get("tavily"), settings_path),
        deepseek=_parse_deepseek_search(raw.get("deepseek"), settings_path),
    )


def _parse_tavily_search(raw: object, settings_path: Path) -> TavilySearchEntry | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'web_search.tavily' in {settings_path} must be an object")

    common = _parse_search_common(raw, "web_search.tavily", settings_path)

    include_answer = raw.get("include_answer")
    if include_answer is not None and not isinstance(include_answer, bool):
        if not isinstance(include_answer, str) or include_answer not in {"basic", "advanced"}:
            raise SettingsError(
                f"'web_search.tavily.include_answer' in {settings_path} must be 'basic', 'advanced', true, or false"
            )

    search_depth = raw.get("search_depth")
    if search_depth is not None and (not isinstance(search_depth, str) or search_depth not in {"basic", "advanced"}):
        raise SettingsError(f"'web_search.tavily.search_depth' in {settings_path} must be 'basic' or 'advanced'")

    return TavilySearchEntry(
        **common,
        timeout_seconds=_opt_tavily_timeout(
            raw.get("timeout_seconds"), "web_search.tavily.timeout_seconds", settings_path
        ),
        include_answer=include_answer,
        search_depth=search_depth,
    )


def _parse_deepseek_search(raw: object, settings_path: Path) -> DeepSeekSearchEntry | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'web_search.deepseek' in {settings_path} must be an object")
    return DeepSeekSearchEntry(
        **_parse_search_common(raw, "web_search.deepseek", settings_path),
        timeout_seconds=_opt_positive_float(
            raw.get("timeout_seconds"), "web_search.deepseek.timeout_seconds", settings_path
        ),
    )


def _parse_search_common(raw: dict, where: str, settings_path: Path) -> dict:
    return {
        "api_key_env": _opt_non_empty_str(raw.get("api_key_env"), f"{where}.api_key_env", settings_path),
        "api_key": _opt_non_empty_str(raw.get("api_key"), f"{where}.api_key", settings_path),
        "base_url": _opt_http_url(raw.get("base_url"), f"{where}.base_url", settings_path),
    }


def _parse_sandbox(raw: object, settings_path: Path) -> SandboxSettings | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'sandbox' in {settings_path} must be an object")

    writable_raw = raw.get("writable", [])
    if not isinstance(writable_raw, list):
        raise SettingsError(f"'sandbox.writable' in {settings_path} must be a list of strings")
    writable: list[str] = []
    for index, item in enumerate(writable_raw):
        if not isinstance(item, str) or not item.strip():
            raise SettingsError(f"'sandbox.writable[{index}]' in {settings_path} must be a non-empty string")
        writable.append(item)
    return SandboxSettings(writable=tuple(writable))


def _parse_prompts(raw: object, settings_path: Path) -> PromptsSettings | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'prompts' in {settings_path} must be an object")

    presets_raw = raw.get("presets", {})
    if not isinstance(presets_raw, dict):
        raise SettingsError(f"'prompts.presets' in {settings_path} must be an object mapping names to file paths")
    presets: dict[str, str] = {}
    for name, path in presets_raw.items():
        if not isinstance(name, str) or not name.strip():
            raise SettingsError(f"'prompts.presets' in {settings_path} keys must be non-empty strings")
        if name in RESERVED_PROFILE_NAMES:
            raise SettingsError(
                f"prompts preset name '{name}' in {settings_path} is reserved "
                f"(reserved names: {sorted(RESERVED_PROFILE_NAMES)})"
            )
        if not isinstance(path, str) or not path.strip():
            raise SettingsError(f"'prompts.presets.{name}' in {settings_path} must be a non-empty file path string")
        presets[name] = path

    active = _opt_str(raw.get("active"), "prompts.active", settings_path)
    if active is not None and active not in presets and active not in BUILTIN_PROMPT_PRESETS:
        raise SettingsError(
            f"prompts.active '{active}' is not a built-in preset or defined under 'prompts.presets' in {settings_path}"
        )
    return PromptsSettings(presets=presets, active=active)


def _parse_tui(raw: object, settings_path: Path) -> TuiSettings | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'tui' in {settings_path} must be an object")

    theme = _opt_str(raw.get("theme"), "tui.theme", settings_path)
    if theme is not None and theme not in TUI_THEMES:
        raise SettingsError(f"'tui.theme' in {settings_path} must be one of {', '.join(TUI_THEMES)}")
    return TuiSettings(theme=theme)


def _parse_context(raw: object, settings_path: Path) -> ContextSettings | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingsError(f"'context' in {settings_path} must be an object")

    time_reminder = raw.get("time_reminder")
    if time_reminder is not None and not isinstance(time_reminder, bool):
        raise SettingsError(f"'context.time_reminder' in {settings_path} must be a boolean")
    return ContextSettings(time_reminder=time_reminder)


def resolve_api_key(entry: ProviderEntry) -> tuple[str | None, str]:
    """Resolve a provider's API key, preferring an env-var reference.

    Returns ``(key, source)`` where ``source`` is one of:

    - ``"saved"`` — wizard credential bound to a service URL and protocol.
    - ``"env"`` — resolved from the ``api_key_env`` variable.
    - ``"inline"`` — resolved from the inline ``api_key``.
    - ``"env_missing"`` — ``api_key_env`` was configured but the variable is
      unset/empty and no inline key is available. The caller should treat this as
      a configuration error rather than silently falling back to a default key.
    - ``"unconfigured"`` — no key source was configured at all; the caller may
      fall back to the built-in provider default env var.

    The caller must never log or echo the key value/length.
    """
    if entry.credential_ref:
        if entry.credentials_path is None or not entry.base_url:
            raise SettingsError(
                "Personal credentials require the default user settings, not an explicit settings file."
            )
        return bound_key(
            entry.credentials_path, entry.credential_ref, entry.preset or entry.type, entry.base_url
        ), "saved"
    if entry.api_key_env:
        value = os.getenv(entry.api_key_env)
        if value:
            return value, "env"
        if entry.api_key:
            return entry.api_key, "inline"
        return None, "env_missing"
    if entry.api_key:
        return entry.api_key, "inline"
    return None, "unconfigured"


def _opt_str(value: object, where: str, settings_path: Path) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SettingsError(f"'{where}' in {settings_path} must be a string")
    return value


def _opt_non_empty_str(value: object, where: str, settings_path: Path) -> str | None:
    parsed = _opt_str(value, where, settings_path)
    if parsed is not None and not parsed.strip():
        raise SettingsError(f"'{where}' in {settings_path} must be a non-empty string")
    return parsed


def _opt_http_url(value: object, where: str, settings_path: Path) -> str | None:
    parsed = _opt_str(value, where, settings_path)
    if parsed is None:
        return None
    try:
        url = urlparse(parsed)
        hostname = url.hostname
    except ValueError as exc:
        raise SettingsError(f"'{where}' in {settings_path} must be a valid HTTP(S) URL: {exc}") from exc
    if url.scheme not in {"http", "https"} or not hostname or url.username or url.password:
        raise SettingsError(f"'{where}' in {settings_path} must be an HTTP(S) URL with a host and no credentials")
    if url.query or url.fragment:
        raise SettingsError(f"'{where}' in {settings_path} must not contain a query or fragment")
    return parsed


def _opt_positive_float(value: object, where: str, settings_path: Path) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise SettingsError(f"'{where}' in {settings_path} must be a finite positive number")
    return float(value)


def _opt_tavily_timeout(value: object, where: str, settings_path: Path) -> int | None:
    if value is None:
        return None
    # Tavily's SDK expects integer seconds and clamps above 120. Reject values
    # it cannot honor instead of silently flooring or capping them.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(f"'{where}' in {settings_path} must be an integer between 1 and 120")
    if not 1 <= value <= 120 or (isinstance(value, float) and not value.is_integer()):
        raise SettingsError(f"'{where}' in {settings_path} must be an integer between 1 and 120")
    return int(value)


def _as_bool(value: object, where: str, settings_path: Path) -> bool:
    if not isinstance(value, bool):
        raise SettingsError(f"'{where}' in {settings_path} must be a boolean")
    return value


def _as_dict(value: object, where: str, settings_path: Path) -> dict:
    if not isinstance(value, dict):
        raise SettingsError(f"'{where}' in {settings_path} must be an object")
    return value


def _opt_int(value: object, where: str, settings_path: Path) -> int | None:
    if value is None:
        return None
    # bool is a subclass of int; reject it so `true`/`false` aren't silently 1/0.
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError(f"'{where}' in {settings_path} must be an integer")
    return value


def _opt_delays(value: object, where: str, settings_path: Path) -> tuple[float, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not value:
        raise SettingsError(f"'{where}' in {settings_path} must be a non-empty array of positive numbers")
    delays: list[float] = []
    for item in value:
        # isfinite: JSON numbers like 1e309 parse as +inf and NaN literals are
        # accepted by json.loads — either would make asyncio.sleep hang a turn.
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) or item <= 0:
            raise SettingsError(f"'{where}' in {settings_path} must contain only positive finite numbers")
        delays.append(float(item))
    return tuple(delays)


def _opt_threshold(value: object, where: str, settings_path: Path) -> float | None:
    if value is None:
        return None
    try:
        return validate_compact_threshold(value)
    except ValueError as exc:
        raise SettingsError(f"'{where}' in {settings_path}: {exc}") from exc


# Capability field name -> accepted JSON value type, derived from ModelCapabilities.
_CAPABILITY_FIELDS: dict[str, type] = {
    "tool_calling": bool,
    "json_mode": bool,
    "structured_output": bool,
    "reasoning": bool,
    "vision": bool,
    "stream_usage": bool,
    "parallel_tool_calls": bool,
    "context_window": int,
    "max_output_tokens": int,
}


def _as_capabilities(value: object, where: str, settings_path: Path) -> dict:
    if not isinstance(value, dict):
        raise SettingsError(f"'{where}' in {settings_path} must be an object")
    result: dict = {}
    for key, raw in value.items():
        expected = _CAPABILITY_FIELDS.get(key)
        if expected is None:
            raise SettingsError(
                f"'{where}.{key}' in {settings_path} is not a known capability; "
                f"expected one of {sorted(_CAPABILITY_FIELDS)}"
            )
        if raw is None:
            continue  # explicit null means "inherit"; drop it
        # bool is a subclass of int; guard both directions.
        if expected is bool and not isinstance(raw, bool):
            raise SettingsError(f"'{where}.{key}' in {settings_path} must be a boolean")
        if expected is int and (isinstance(raw, bool) or not isinstance(raw, int)):
            raise SettingsError(f"'{where}.{key}' in {settings_path} must be an integer")
        result[key] = raw
    return result
