from __future__ import annotations

from copy import deepcopy

import pytest

from austere.app.config import resolve_config, resolve_reasoning_display
from austere.app.model_selection import ModelChoice, ModelSelection
from austere.app.reasoning import apply_reasoning_option, builtin_reasoning_options
from austere.app.settings_file import SettingsError, load_settings
from austere.core.llm.capabilities import ModelCapabilities
from tests.helpers.settings_file import _write


def _catalog(tmp_path, *, model=None, **kwargs):
    entry = {"model_name": "deepseek-v4-pro", **(model or {})}
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "ds": {
                        "preset": "deepseek",
                        "api_key": "test-only",
                        "models": {
                            "pro": entry,
                            "small": {"model_name": "deepseek-v4-flash", "token_budget": 4000},
                            "disabled": {"model_name": "hidden", "enabled": False},
                        },
                    },
                    "hidden": {"preset": "deepseek", "enabled": False, "models": {"x": entry}},
                },
            },
        )
    )
    return ModelSelection(settings=settings, provider="ds", model="pro", **kwargs)


def test_candidates_do_not_include_disabled_models_or_resolve_credentials(tmp_path, monkeypatch):
    catalog = _catalog(tmp_path)
    monkeypatch.setattr("austere.app.model_selection.resolve_config", lambda *a, **k: pytest.fail("eager credentials"))
    assert [(row.provider, row.model) for row in catalog.candidates()] == [("ds", "pro"), ("ds", "small")]
    with pytest.raises(ValueError, match="not available"):
        catalog.resolve(ModelChoice("ds", "disabled", "hidden"))


def test_no_file_catalog_retains_current_raw_model(monkeypatch):
    catalog = ModelSelection(settings=None, provider="openrouter", model="custom/model")
    assert catalog.current in catalog.candidates()
    assert {row.provider for row in catalog.candidates()} == {"deepseek", "openrouter"}


@pytest.mark.parametrize("configured", [False, True])
def test_startup_model_remains_available_after_switching_away(tmp_path, monkeypatch, configured):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    settings = None
    if configured:
        settings = load_settings(
            _write(
                tmp_path,
                {
                    "providers": {
                        "configured": {
                            "preset": "deepseek",
                            "api_key": "test-only",
                            "models": {
                                "pro": {"model_name": "deepseek-v4-pro"},
                            },
                        },
                    }
                },
            )
        )
    catalog = ModelSelection(settings=settings, provider="deepseek", model="deepseek-v4-flash")
    initial = catalog.current
    candidates = catalog.candidates()
    target = next(choice for choice in candidates if choice.model_name == "deepseek-v4-pro")
    catalog.commit(catalog.resolve(target))
    assert catalog.candidates() == candidates
    assert initial in catalog.candidates()
    catalog.commit(catalog.resolve(initial))
    assert catalog.current == initial
    assert catalog.candidates() == candidates


@pytest.mark.parametrize(
    "provider,model", [("DEEPSEEK", None), ("DeEpSeEk", "deepseek-v4-flash"), ("OPENROUTER", None)]
)
def test_builtin_provider_case_matches_existing_resolution(monkeypatch, provider, model):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only")
    expected = resolve_config(provider, model)
    catalog = ModelSelection(settings=None, provider=provider, model=model)
    assert catalog.resolve(catalog.current).config == expected
    assert catalog.current.provider == provider.lower()
    assert len({(row.provider.lower(), row.model) for row in catalog.candidates()}) == len(catalog.candidates())


@pytest.mark.parametrize(
    "provider,model,expected_model",
    [
        ("DEEPSEEK", "pro", "upper-model"),
        ("deepseek", "pro", "lower-model"),
        ("DeEpSeEk", None, "deepseek-v4-pro"),
    ],
)
def test_provider_aliases_stay_case_sensitive(tmp_path, monkeypatch, provider, model, expected_model):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "deepseek": {
                        "preset": "deepseek",
                        "api_key": "test-only",
                        "models": {"pro": {"model_name": "lower-model"}},
                    },
                    "DEEPSEEK": {
                        "preset": "deepseek",
                        "api_key": "test-only",
                        "models": {"pro": {"model_name": "upper-model"}},
                    },
                }
            },
        )
    )
    expected = resolve_config(provider, model, settings=settings)
    catalog = ModelSelection(settings=settings, provider=provider, model=model)
    assert catalog.resolve(catalog.current).config == expected
    assert catalog.current.model_name == expected_model
    assert catalog.current.provider == provider


def test_default_alias_is_canonicalized_and_disabled_shadow_cannot_escape(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {"providers": {"deepseek": {"preset": "deepseek", "enabled": False, "models": {"a": {"model_name": "x"}}}}},
        )
    )
    with pytest.raises(ValueError, match="unavailable"):
        ModelSelection(settings=settings, provider="deepseek", model=None)


def test_builtin_changes_are_not_cumulative_and_default_restores_config(tmp_path):
    catalog = _catalog(tmp_path, model={"params": {"reasoning_effort": "max"}})
    off = catalog.resolve(catalog.current, "off")
    assert "reasoning_effort" not in off.config
    assert off.config["extra_body"]["thinking"]["type"] == "disabled"
    catalog.commit(off)
    assert catalog.resolve(catalog.current, "high").config["reasoning_effort"] == "high"
    assert catalog.resolve(catalog.current).config["reasoning_effort"] == "max"
    assert "test-only" not in repr(off)


def test_cli_runtime_overrides_survive_switch(tmp_path):
    catalog = _catalog(tmp_path, token_budget=9000, compact_threshold=0.7, max_steps=5)
    target = catalog.candidates()[1]
    resolved = catalog.resolve(target)
    assert (resolved.token_budget, resolved.compact_threshold, resolved.max_steps) == (9000, 0.7, 5)
    assert catalog.current.model == "pro"
    catalog.commit(resolved)
    assert catalog.parent_selection() == ("ds", "small")


def test_explicit_options_replace_builtins_and_empty_disables_them(tmp_path):
    catalog = _catalog(tmp_path, model={"reasoning_options": {"quick": {"reasoning_effort": "high"}}})
    assert set(catalog.options(catalog.current)) == {"quick"}
    with pytest.raises(ValueError, match="not available"):
        catalog.resolve(catalog.current, "max")
    empty = _catalog(tmp_path, model={"reasoning_options": {}})
    assert empty.options(empty.current) == {}
    assert empty.resolve(empty.current).option == "default"


def test_unknown_model_and_reasoning_false_have_no_inferred_controls(tmp_path):
    unknown = _catalog(tmp_path, model={"model_name": "unknown"})
    assert unknown.options(unknown.current) == {}
    disabled = _catalog(tmp_path, model={"capabilities": {"reasoning": False}})
    assert disabled.options(disabled.current) == {}
    assert disabled.resolve(disabled.current).reasoning == "off"


@pytest.mark.parametrize(
    "options",
    [
        None,
        [],
        {"default": {}},
        {"x": {"api_key": "test"}},
        {"x": {"extra_body": {"provider": {}}}},
        {"x": {"thinking": {"budget_tokens": True}}},
    ],
)
def test_invalid_option_schema_is_rejected(tmp_path, options):
    with pytest.raises(SettingsError, match="reasoning_options"):
        _catalog(tmp_path, model={"reasoning_options": options})


def test_patch_tombstones_preserve_unrelated_routing_without_mutation():
    config = {
        "provider": "openrouter",
        "model_name": "openai/gpt-5.4-mini",
        "extra_body": {
            "provider": {"order": ["A"]},
            "reasoning": {"max_tokens": 1000, "enabled": False, "exclude": True},
        },
    }
    before = deepcopy(config)
    result = apply_reasoning_option(config, builtin_reasoning_options(config)["high"])
    assert result["extra_body"] == {"provider": {"order": ["A"]}, "reasoning": {"effort": "high", "exclude": True}}
    assert config == before


@pytest.mark.parametrize(
    "provider, model, expected",
    [
        ("openai_responses", "gpt-5.4-mini", {"reasoning": {"effort": "high"}}),
        ("chat_completions", "gpt-5.4-mini", {"reasoning_effort": "high"}),
        (
            "anthropic_messages",
            "claude-sonnet-4-6",
            {"thinking": {"type": "adaptive"}, "output_config": {"effort": "high"}},
        ),
    ],
)
def test_builtins_use_native_request_shape(provider, model, expected):
    config = {"provider": provider, "model_name": model}
    actual = apply_reasoning_option(config, builtin_reasoning_options(config)["high"])
    assert actual == {**config, **expected}


def test_builtin_deepseek_does_not_claim_custom_endpoints():
    assert (
        builtin_reasoning_options(
            {"provider": "deepseek", "model_name": "deepseek-v4-pro", "base_url": "https://local.example/v1"}
        )
        == {}
    )


@pytest.mark.parametrize(
    "config, patch",
    [
        ({"provider": "anthropic_messages"}, {"reasoning_effort": "high"}),
        ({"provider": "openai_responses"}, {"thinking": {"type": "adaptive"}}),
        ({"provider": "chat_completions"}, {"output_config": {"effort": "high"}}),
        (
            {"provider": "anthropic_messages", "max_tokens": 1000},
            {"thinking": {"type": "enabled", "budget_tokens": 1000}},
        ),
        (
            {
                "provider": "anthropic_messages",
                "max_tokens": 4000,
                "capabilities": ModelCapabilities(max_output_tokens=1000),
            },
            {"thinking": {"type": "enabled", "budget_tokens": 1000}},
        ),
        ({"provider": "openrouter"}, {"extra_body": {"reasoning": {"effort": "high", "enabled": False}}}),
        ({"provider": "deepseek", "reasoning_effort": "high"}, {"extra_body": {"thinking": {"type": "disabled"}}}),
    ],
)
def test_invalid_effective_controls_are_rejected(config, patch):
    with pytest.raises(ValueError):
        apply_reasoning_option(config, patch)


def test_manual_thinking_display_and_budget_validation():
    config = apply_reasoning_option(
        {"provider": "anthropic_messages", "max_tokens": 4000}, {"thinking": {"type": "enabled", "budget_tokens": 1024}}
    )
    assert resolve_reasoning_display(config) == "budget:1024"
    assert resolve_reasoning_display({"extra_body": {"reasoning": {"max_tokens": 2048}}}) == "budget:2048"
    assert resolve_reasoning_display({"thinking": {"type": "disabled"}, "output_config": {"effort": "high"}}) == "none"
    with pytest.raises(ValueError, match="1024"):
        apply_reasoning_option(
            {"provider": "anthropic_messages"}, {"thinking": {"type": "enabled", "budget_tokens": 1}}
        )
    with pytest.raises(ValueError, match="only support effort"):
        apply_reasoning_option({"provider": "openai_responses"}, {"reasoning": {"max_tokens": 2048}})
