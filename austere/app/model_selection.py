"""Process-local model catalog and resolution, independent of terminal UI."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, field

from austere.app.config import (
    DEFAULT_MODELS,
    merge_llm_options,
    resolve_config,
    resolve_reasoning_display,
    resolve_runtime_settings,
)
from austere.app.reasoning import ReasoningControls, apply_reasoning_option, native_reasoning_patch, reasoning_controls
from austere.app.settings_file import Settings


def model_source_id(config: dict, provider_alias: str = "") -> str:
    # Only non-credential identity and effective reasoning mode belong here.
    # Including the mode prevents replaying signed thinking after disabling it.
    return json.dumps(
        [
            provider_alias or config.get("provider", ""),
            config.get("provider", ""),
            config.get("model_name", ""),
            resolve_reasoning_display(config),
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


@dataclass(frozen=True)
class ModelChoice:
    provider: str
    model: str
    model_name: str


@dataclass(frozen=True)
class ResolvedModelChoice:
    choice: ModelChoice
    option: str
    config: dict = field(repr=False)
    token_budget: int
    compact_threshold: float
    max_steps: int | None
    retry_delays: tuple[float, ...] | None

    @property
    def reasoning(self) -> str:
        return resolve_reasoning_display(self.config)


class ModelSelection:
    def __init__(
        self,
        *,
        settings: Settings | None,
        provider: str,
        model: str | None,
        token_budget: int | None = None,
        compact_threshold: float | None = None,
        max_steps: int | None = None,
        retry_delays: tuple[float, ...] | None = None,
        llm_options: dict | None = None,
    ):
        self._settings = deepcopy(settings)
        self._llm_options = deepcopy(llm_options)
        self._overrides = {
            "token_budget": token_budget,
            "compact_threshold": compact_threshold,
            "max_steps": max_steps,
            "retry_delays": retry_delays,
        }
        entry = self._settings.provider(provider) if self._settings else None
        if entry is not None:
            if model is None:
                active = self._settings.active_model if self._settings.active_provider == provider else None
                selected = entry.models.get(active) if active else None
                selected = selected or entry.default_model()
                model = selected.alias if selected else None
            selected = entry.models.get(model)
            if not entry.enabled or selected is None or not selected.enabled:
                raise ValueError("the initial model selection is unavailable")
            self.current = ModelChoice(provider, selected.alias, selected.model_name)
        else:
            builtin_provider = provider.lower()
            name = model or DEFAULT_MODELS.get(builtin_provider)
            if not name or builtin_provider not in DEFAULT_MODELS:
                raise ValueError("the initial model selection is unknown")
            # Preserve spelling when normalizing would accidentally select a
            # case-sensitive file alias instead of the requested built-in.
            if self._settings is None or self._settings.provider(builtin_provider) is None:
                provider = builtin_provider
            self.current = ModelChoice(provider, name, name)
        self.option = "default"
        # Embedder llm_options were written for the starting model only; other
        # candidates keep their catalog config (base_url etc. must not leak).
        self._initial = self.current

        choices = []
        if self._settings and self._settings.providers:
            for provider_entry in self._settings.providers.values():
                if provider_entry.enabled:
                    choices.extend(
                        ModelChoice(provider_entry.alias, entry.alias, entry.model_name)
                        for entry in provider_entry.models.values()
                        if entry.enabled
                    )
        else:
            choices.extend(ModelChoice(provider, model, model) for provider, model in DEFAULT_MODELS.items())
        if self.current not in choices:
            choices.append(self.current)
        self._candidates = tuple(choices)

    def candidates(self) -> tuple[ModelChoice, ...]:
        return self._candidates

    def _config(self, choice: ModelChoice) -> dict:
        if choice not in self.candidates():
            raise ValueError("the selected model is not available in this session")
        config = resolve_config(choice.provider, choice.model, settings=self._settings)
        if choice == self._initial:
            # Before any reasoning patch, so a chosen effort still wins.
            config = merge_llm_options(config, self._llm_options)
        return config

    def options(self, choice: ModelChoice) -> dict[str, dict]:
        return self.controls(choice).options

    def controls(self, choice: ModelChoice) -> ReasoningControls:
        return self._controls(choice, self._config(choice))

    def _controls(self, choice: ModelChoice, config: dict) -> ReasoningControls:
        provider = self._settings.provider(choice.provider) if self._settings else None
        entry = provider.models.get(choice.model) if provider else None
        return reasoning_controls(config, entry.reasoning_options if entry else None)

    def resolve(self, choice: ModelChoice, option: str = "default") -> ResolvedModelChoice:
        config = self._config(choice)
        if option != "default":
            controls = self._controls(choice, config)
            patch = controls.options.get(option)
            if patch is None and controls.accepts_native:
                patch = native_reasoning_patch(config, option)
            if patch is None:
                raise ValueError("the selected reasoning option is not available for this model")
            config = apply_reasoning_option(config, patch)
        budget, threshold, steps, delays = resolve_runtime_settings(
            choice.provider, model=choice.model, settings=self._settings, **self._overrides
        )
        return ResolvedModelChoice(choice, option, config, budget, threshold, steps, delays)

    def commit(self, resolved: ResolvedModelChoice) -> None:
        self.current = resolved.choice
        self.option = resolved.option

    def parent_selection(self) -> tuple[str, str]:
        return self.current.provider, self.current.model

    @property
    def reviewer_follows_main(self) -> bool:
        return self._settings is None or self._settings.safety_review is None
