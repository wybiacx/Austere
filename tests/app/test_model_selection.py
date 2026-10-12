from __future__ import annotations

import json
from copy import deepcopy

import httpx2
import openai
import pytest

from austere.app.config import resolve_config, resolve_reasoning_display
from austere.app.model_selection import ModelChoice, ModelSelection
from austere.app.reasoning import (
    apply_reasoning_option,
    builtin_reasoning_options,
    native_reasoning_patch,
    only_reasoning_changes,
    reasoning_controls,
)
from austere.app.settings_file import ModelEntry, ProviderEntry, Settings, SettingsError, load_settings
from austere.core.llm.anthropic_messages import build_anthropic_messages_request
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.chat_completions_compatible import build_chat_completion_kwargs
from austere.core.llm.openai_responses import build_openai_responses_request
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
    assert catalog.resolve(catalog.current, "max").config["reasoning_effort"] == "max"
    empty = _catalog(tmp_path, model={"reasoning_options": {}})
    assert empty.options(empty.current) == {}
    assert empty.resolve(empty.current).option == "default"


def test_unknown_model_has_protocol_fallback_but_reasoning_false_disables_it(tmp_path):
    unknown = _catalog(tmp_path, model={"model_name": "unknown"})
    assert tuple(unknown.options(unknown.current)) == ("off", "high", "max")
    assert unknown.controls(unknown.current).source == "protocol"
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
    assert builtin_reasoning_options(config) == {}  # A budget is not an inferred effort scale.
    result = apply_reasoning_option(
        config, {"extra_body": {"reasoning": {"effort": "high", "max_tokens": None, "enabled": None}}}
    )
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


@pytest.mark.parametrize("provider", ["deepseek", "chat_completions"])
def test_builtin_deepseek_works_through_compatible_endpoints(provider):
    config = {"provider": provider, "model_name": "deepseek-v4-pro", "base_url": "https://local.example/v1"}
    options = builtin_reasoning_options(config)
    assert tuple(options) == ("off", "high", "max")
    result = apply_reasoning_option(config, options["max"])
    assert result["reasoning_effort"] == "max"
    assert result["extra_body"]["thinking"] == {"type": "enabled"}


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


@pytest.mark.parametrize(
    "provider,key,group",
    [
        ("chat_completions", "reasoning_effort", None),
        ("openai_responses", "effort", "reasoning"),
        ("openrouter", "effort", "extra_body"),
        ("anthropic_messages", "effort", "output_config"),
    ],
)
def test_unknown_native_models_offer_xhigh_and_accept_extensions(provider, key, group):
    config = {"provider": provider, "model_name": "unknown"}
    controls = reasoning_controls(config)
    assert tuple(controls.options) == ("low", "medium", "high", "xhigh")
    assert controls.source == "protocol" and controls.accepts_native
    for value in ("xhigh", "future-effort"):
        result = apply_reasoning_option(config, native_reasoning_patch(config, value))
        kwargs = {key: item for key, item in result.items() if key not in {"provider", "model_name"}}
        if provider == "anthropic_messages":
            wire = build_anthropic_messages_request(model_name="unknown", default_kwargs=kwargs, messages=[]).payload
        elif provider == "openai_responses":
            wire = build_openai_responses_request(model_name="unknown", default_kwargs=kwargs, messages=[]).payload
        else:
            wire = build_chat_completion_kwargs(model_name="unknown", default_kwargs=kwargs, messages=[])
        target = wire if group is None else wire[group]
        if group == "extra_body":
            target = target["reasoning"]
        assert target[key] == value
    if provider == "anthropic_messages":
        assert "thinking" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider,effort", [("chat_completions", "high"), ("deepseek", "max"), ("deepseek", "off"), ("openrouter", "high")]
)
async def test_native_effort_clears_extra_body_override_in_final_http_body(provider, effort):
    config = {
        "provider": provider,
        "model_name": "unknown",
        "reasoning_effort": "medium",
        "extra_body": {"reasoning_effort": "low", "provider": {"order": ["A"]}},
    }
    original = deepcopy(config)
    resolved = apply_reasoning_option(config, native_reasoning_patch(config, effort))
    bodies = []

    def capture(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200, json={"id": "test", "object": "chat.completion", "created": 0, "model": "unknown", "choices": []}
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(capture)) as http:
        async with openai.AsyncOpenAI(
            api_key="test-only", base_url="https://test.invalid/v1", http_client=http
        ) as client:
            for current in (resolved, config):
                kwargs = {key: value for key, value in current.items() if key not in {"provider", "model_name"}}
                await client.chat.completions.create(
                    **build_chat_completion_kwargs(
                        model_name="unknown",
                        default_kwargs=kwargs,
                        messages=[{"role": "user", "content": "hello"}],
                    )
                )
    sent, default = bodies
    if provider == "openrouter":
        assert sent["reasoning"]["effort"] == effort
        assert "reasoning_effort" not in sent
    elif effort == "off":
        assert sent["thinking"]["type"] == "disabled"
        assert "reasoning_effort" not in sent
    else:
        assert sent["reasoning_effort"] == effort
    assert resolve_reasoning_display(resolved) == ("none" if effort == "off" else effort)
    assert default["reasoning_effort"] == resolve_reasoning_display(config) == "low"
    assert sent["provider"] == default["provider"] == {"order": ["A"]}
    assert only_reasoning_changes(config, resolved)
    assert config == original


@pytest.mark.asyncio
@pytest.mark.parametrize("reasoning", [{"enabled": False}, {"enabled": True}, {}, {"exclude": True}])
@pytest.mark.parametrize("overrides", [False, True])
async def test_reasoning_object_without_effort_keeps_its_path_in_http_and_default(reasoning, overrides):
    params = {"extra_body": {"reasoning": reasoning, "provider": {"order": ["A"]}}}
    if overrides:
        params["reasoning_effort"] = "medium"
        params["extra_body"]["reasoning_effort"] = "low"
    original = deepcopy(params)
    settings = Settings(
        providers={
            "gateway": ProviderEntry(
                alias="gateway",
                type="chat_completions",
                api_key="test-only",
                base_url="https://test.invalid/v1",
                models={"model": ModelEntry(alias="model", model_name="unknown", params=params)},
            )
        }
    )
    selection = ModelSelection(settings=settings, provider="gateway", model="model")
    default = selection.resolve(selection.current)
    controls = selection.controls(selection.current)
    assert controls.options["high"] == native_reasoning_patch(default.config, "high")
    high = selection.resolve(selection.current, "high")
    selection.commit(high)
    restored = selection.resolve(selection.current, "default")
    assert high.reasoning == "high"
    assert restored.config == default.config
    if reasoning.get("enabled") is False and not overrides:
        assert restored.reasoning == "off"
    assert settings.providers["gateway"].models["model"].params == original
    bodies = []

    def capture(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200, json={"id": "test", "object": "chat.completion", "created": 0, "model": "unknown", "choices": []}
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(capture)) as http:
        async with openai.AsyncOpenAI(
            api_key="test-only", base_url="https://test.invalid/v1", http_client=http
        ) as client:
            for config in (high.config, restored.config):
                await client.chat.completions.create(
                    **build_chat_completion_kwargs(
                        model_name="unknown",
                        default_kwargs={
                            key: config[key] for key in ("extra_body", "reasoning_effort") if key in config
                        },
                        messages=[{"role": "user", "content": "hello"}],
                    )
                )
    sent, reset = bodies
    assert sent["reasoning"] == {
        **{key: value for key, value in reasoning.items() if key != "enabled"},
        "effort": "high",
    }
    assert "reasoning_effort" not in sent
    assert "reasoning_effort" not in high.config.get("extra_body", {})
    assert sent["provider"] == reset["provider"] == {"order": ["A"]}
    assert reset["reasoning"] == reasoning
    assert only_reasoning_changes(default.config, high.config)


@pytest.mark.parametrize("reasoning", [None, "absent"])
def test_absent_reasoning_object_keeps_chat_effort_path(reasoning):
    config = {"provider": "chat_completions", "model_name": "unknown"}
    if reasoning is None:
        config["extra_body"] = {"reasoning": None}
    result = apply_reasoning_option(config, native_reasoning_patch(config, "high"))
    assert result["reasoning_effort"] == "high"


def test_explicit_patch_can_repair_conflicting_default_effort_paths():
    config = {
        "provider": "openrouter",
        "model_name": "unknown",
        "reasoning_effort": "high",
        "extra_body": {"reasoning": {"effort": "low"}},
    }
    patch = {"reasoning_effort": None, "extra_body": {"reasoning": {"effort": "medium"}}}
    controls = reasoning_controls(config, {"fixed": patch})
    assert not controls.accepts_native and controls.options == {"fixed": patch}
    result = apply_reasoning_option(config, controls.options["fixed"])
    assert "reasoning_effort" not in result
    assert result["extra_body"]["reasoning"]["effort"] == "medium"


def test_existing_extra_body_path_is_preserved_and_conflicts_are_rejected():
    config = {
        "provider": "chat_completions",
        "model_name": "unknown",
        "extra_body": {"provider": {"order": ["A"]}, "reasoning": {"effort": "low", "exclude": True}},
    }
    result = apply_reasoning_option(config, native_reasoning_patch(config, "xhigh"))
    assert "reasoning_effort" not in result
    assert result["extra_body"] == {
        "provider": {"order": ["A"]},
        "reasoning": {"effort": "xhigh", "exclude": True},
    }
    with pytest.raises(ValueError, match="conflicting"):
        reasoning_controls({**config, "reasoning_effort": "high"})


@pytest.mark.parametrize("value", ["", "high extra", "high\n", "'high'", '"high"', "default", "high\x00"])
def test_raw_effort_rejects_non_tokens_without_affecting_custom_names(tmp_path, value):
    catalog = _catalog(tmp_path)
    with pytest.raises(ValueError):
        native_reasoning_patch(catalog.resolve(catalog.current).config, value)
    custom = _catalog(tmp_path, model={"reasoning_options": {"Quick pass": {"reasoning_effort": "high"}}})
    assert custom.resolve(custom.current, "Quick pass").reasoning == "high"


@pytest.mark.parametrize(
    "params",
    [
        {"thinking": {"type": "enabled", "budget_tokens": 1024}},
        {"extra_body": {"reasoning": {"max_tokens": 1024}}},
    ],
)
def test_budget_models_require_explicit_options(params):
    config = {"provider": "anthropic_messages", "model_name": "unknown", **params}
    controls = reasoning_controls(config)
    assert controls.disabled_reason == "budget_only" and not controls.accepts_native
    assert not controls.options
    custom = reasoning_controls(config, {"small": {"thinking": {"type": "enabled", "budget_tokens": 2048}}})
    assert tuple(custom.options) == ("small",) and not custom.accepts_native


@pytest.mark.parametrize("model", [{"reasoning_options": {}}, {"capabilities": {"reasoning": False}}])
def test_explicit_disable_cannot_be_bypassed_by_native_input(tmp_path, model):
    catalog = _catalog(tmp_path, model=model)
    with pytest.raises(ValueError, match="not available"):
        catalog.resolve(catalog.current, "future-effort")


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


def test_llm_options_bind_to_the_starting_model_before_effort_patches(tmp_path):
    catalog = _catalog(tmp_path, llm_options={"temperature": 0.9, "reasoning_effort": "low"})
    start = catalog.resolve(catalog.current)
    assert (start.config["temperature"], start.config["reasoning_effort"]) == (0.9, "low")
    patched = catalog.resolve(catalog.current, "max")
    assert (patched.config["temperature"], patched.config["reasoning_effort"]) == (0.9, "max")
    other = catalog.resolve(ModelChoice("ds", "small", "deepseek-v4-flash"))
    assert other.config["temperature"] != 0.9


def test_llm_options_keep_their_forbidden_keys_rule(tmp_path):
    catalog = _catalog(tmp_path, llm_options={"api_key": "leak"})
    with pytest.raises(ValueError, match="cannot override api_key"):
        catalog.resolve(catalog.current)
