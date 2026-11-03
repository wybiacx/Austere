from __future__ import annotations

import pytest

from austere.app.config import (
    resolve_sandbox_writable,
    resolve_subagent_selection,
    resolve_tui_theme,
)
from austere.app.settings_file import (
    TUI_THEMES,
    SettingsError,
    load_settings,
)
from tests.helpers.settings_file import _write

# ── safety_review section ─────────────────────────────────────────────────────

_SAFETY_PROVIDERS = {
    "my-ds": {
        "type": "anthropic_messages",
        "models": {"mini": {"model_name": "small-model"}},
    }
}


def test_safety_review_absent_is_none(tmp_path):
    settings = load_settings(_write(tmp_path, {"providers": _SAFETY_PROVIDERS}))
    assert settings.safety_review is None


def test_safety_review_parses_full_shape(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": _SAFETY_PROVIDERS,
                "safety_review": {"provider": "my-ds", "model": "mini", "timeout_seconds": 8},
            },
        )
    )
    assert settings.safety_review.provider == "my-ds"
    assert settings.safety_review.model == "mini"
    assert settings.safety_review.timeout_seconds == 8.0


def test_safety_review_allows_builtin_preset_provider(tmp_path):
    settings = load_settings(_write(tmp_path, {"safety_review": {"provider": "deepseek"}}))
    assert settings.safety_review.provider == "deepseek"
    assert settings.safety_review.model is None
    assert settings.safety_review.timeout_seconds is None


@pytest.mark.parametrize(
    "section",
    [
        "not-an-object",
        {},
        {"provider": "nope"},
        {"provider": "my-ds", "model": "missing-model"},
        {"provider": "my-ds", "timeout_seconds": 0},
        {"provider": "my-ds", "timeout_seconds": -1},
        {"provider": "my-ds", "timeout_seconds": True},
        {"provider": "my-ds", "timeout_seconds": "fast"},
    ],
)
def test_safety_review_rejects_malformed_sections(tmp_path, section):
    with pytest.raises(SettingsError):
        load_settings(_write(tmp_path, {"providers": _SAFETY_PROVIDERS, "safety_review": section}))


# ── subagent section ──────────────────────────────────────────────────────────


def test_subagent_absent_is_none(tmp_path):
    settings = load_settings(_write(tmp_path, {"providers": _SAFETY_PROVIDERS}))
    assert settings.subagent is None


def test_subagent_parses_full_shape(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": _SAFETY_PROVIDERS,
                "subagent": {
                    "provider": "my-ds",
                    "model": "mini",
                    "timeout_seconds": 300,
                    "max_concurrent": 2,
                },
            },
        )
    )
    assert settings.subagent.provider == "my-ds"
    assert settings.subagent.model == "mini"
    assert settings.subagent.timeout_seconds == 300.0
    assert settings.subagent.max_concurrent == 2


def test_subagent_allows_budget_only_section(tmp_path):
    # Unlike safety_review, provider is optional: budget knobs alone are valid
    # and the model selection falls back to inheritance.
    settings = load_settings(_write(tmp_path, {"subagent": {"timeout_seconds": 300}}))
    assert settings.subagent.provider is None
    assert settings.subagent.model is None
    assert settings.subagent.timeout_seconds == 300.0


@pytest.mark.parametrize(
    "section",
    [
        "not-an-object",
        {"provider": ""},
        {"provider": "nope"},
        {"provider": "my-ds", "model": "missing-model"},
        {"model": "mini"},
        {"timeout_seconds": 0},
        {"timeout_seconds": -1},
        {"timeout_seconds": True},
        {"timeout_seconds": "slow"},
        {"max_concurrent": 0},
        {"max_concurrent": -1},
        {"max_concurrent": True},
    ],
)
def test_subagent_rejects_malformed_sections(tmp_path, section):
    with pytest.raises(SettingsError):
        load_settings(_write(tmp_path, {"providers": _SAFETY_PROVIDERS, "subagent": section}))


def test_resolve_subagent_selection_inherits_without_section(tmp_path):
    settings = load_settings(_write(tmp_path, {"providers": _SAFETY_PROVIDERS}))

    assert resolve_subagent_selection(settings, parent_provider="deepseek", parent_model="chat") == ("deepseek", "chat")
    assert resolve_subagent_selection(None, parent_provider="deepseek", parent_model=None) == ("deepseek", None)


def test_resolve_subagent_max_concurrent_defaults_and_override(tmp_path):
    from austere.app.subagent import DEFAULT_SUBAGENT_MAX_CONCURRENT, resolve_subagent_max_concurrent

    assert resolve_subagent_max_concurrent(None) == DEFAULT_SUBAGENT_MAX_CONCURRENT
    without = load_settings(_write(tmp_path, {"subagent": {"timeout_seconds": 300}}))
    assert resolve_subagent_max_concurrent(without) == DEFAULT_SUBAGENT_MAX_CONCURRENT
    with_cap = load_settings(_write(tmp_path, {"subagent": {"max_concurrent": 2}}))
    assert resolve_subagent_max_concurrent(with_cap) == 2


def test_resolve_subagent_selection_replaces_pair_wholesale(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {"providers": _SAFETY_PROVIDERS, "subagent": {"provider": "my-ds"}},
        )
    )

    # The parent's model alias must not leak across providers.
    assert resolve_subagent_selection(settings, parent_provider="deepseek", parent_model="chat") == ("my-ds", None)


def test_load_settings_sandbox_section_defaults_to_none(tmp_path):
    settings = load_settings(_write(tmp_path, {}))
    assert settings is not None
    assert settings.sandbox is None


def test_load_settings_parses_sandbox_writable(tmp_path):
    settings = load_settings(_write(tmp_path, {"sandbox": {"writable": ["~/.gradle", "/opt/cache"]}}))
    assert settings is not None
    assert settings.sandbox is not None
    assert settings.sandbox.writable == ("~/.gradle", "/opt/cache")


def test_load_settings_sandbox_section_allows_missing_writable(tmp_path):
    settings = load_settings(_write(tmp_path, {"sandbox": {}}))
    assert settings.sandbox is not None
    assert settings.sandbox.writable == ()


@pytest.mark.parametrize(
    "sandbox_raw",
    [
        "not-an-object",
        {"writable": "not-a-list"},
        {"writable": [123]},
        {"writable": [""]},
        {"writable": ["  "]},
    ],
)
def test_load_settings_rejects_malformed_sandbox_section(tmp_path, sandbox_raw):
    with pytest.raises(SettingsError, match="sandbox"):
        load_settings(_write(tmp_path, {"sandbox": sandbox_raw}))


def test_resolve_sandbox_writable_precedence(tmp_path):
    settings = load_settings(_write(tmp_path, {"sandbox": {"writable": ["/from/file"]}}))

    # CLI overrides the file list as a whole; [] clears it; None falls through.
    assert resolve_sandbox_writable(["/from/cli"], settings) == ["/from/cli"]
    assert resolve_sandbox_writable([], settings) == []
    assert resolve_sandbox_writable(None, settings) == ["/from/file"]
    assert resolve_sandbox_writable(None, None) == []


# ── prompts section ───────────────────────────────────────────────────────────


def test_prompts_absent_is_none(tmp_path):
    settings = load_settings(_write(tmp_path, {}))
    assert settings.prompts is None


def test_prompts_parses_full_shape(tmp_path):
    settings = load_settings(
        _write(
            tmp_path,
            {
                "prompts": {
                    "active": "writer",
                    "presets": {"writer": "~/.austere/prompts/writer.md", "researcher": "/abs/researcher.md"},
                }
            },
        )
    )
    # Paths are stored verbatim (no expansion); file existence is deferred to
    # resolve_prompt_profile.
    assert settings.prompts.presets == {
        "writer": "~/.austere/prompts/writer.md",
        "researcher": "/abs/researcher.md",
    }
    assert settings.prompts.active == "writer"


def test_prompts_allows_presets_without_active(tmp_path):
    settings = load_settings(_write(tmp_path, {"prompts": {"presets": {"writer": "/w.md"}}}))
    assert settings.prompts.presets == {"writer": "/w.md"}
    assert settings.prompts.active is None


@pytest.mark.parametrize("name", ["security", "intelligence"])
def test_prompts_active_accepts_shipped_name_without_file_mapping(tmp_path, name):
    settings = load_settings(_write(tmp_path, {"prompts": {"active": name}}))
    assert settings.prompts.active == name
    assert settings.prompts.presets == {}


@pytest.mark.parametrize(
    "section",
    [
        "not-an-object",
        {"presets": "not-an-object"},
        {"presets": {"writer": 123}},
        {"presets": {"writer": ""}},
        {"presets": {"writer": "   "}},
        {"presets": {"": "/w.md"}},
        {"presets": {"react": "/w.md"}},
        {"presets": {"planner": "/w.md"}},
        {"presets": {"compact": "/w.md"}},
        {"presets": {"explorer": "/w.md"}},
        {"active": 123},
        {"active": "missing"},
        {"active": "react"},
        {"active": "explorer"},
        {"active": "compact"},
        {"active": "planner"},
        {"presets": {"writer": "/w.md"}, "active": "other"},
    ],
)
def test_prompts_rejects_malformed_sections(tmp_path, section):
    with pytest.raises(SettingsError, match="prompts"):
        load_settings(_write(tmp_path, {"prompts": section}))


# ── tui section ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("theme", TUI_THEMES)
def test_tui_theme_parses_each_mode(tmp_path, theme):
    settings = load_settings(_write(tmp_path, {"tui": {"theme": theme}}))
    assert settings.tui.theme == theme


def test_tui_absent_or_empty_leaves_theme_unset(tmp_path):
    assert load_settings(_write(tmp_path, {})).tui is None
    assert load_settings(_write(tmp_path, {"tui": {}})).tui.theme is None


@pytest.mark.parametrize("section", ["light", [], {"theme": 1}, {"theme": "solarized"}, {"theme": "Light"}])
def test_tui_rejects_malformed_sections(tmp_path, section):
    with pytest.raises(SettingsError, match="tui"):
        load_settings(_write(tmp_path, {"tui": section}))


def test_tui_theme_precedence_is_cli_then_file_then_auto(tmp_path):
    settings = load_settings(_write(tmp_path, {"tui": {"theme": "light"}}))
    assert resolve_tui_theme("dark", settings) == "dark"
    assert resolve_tui_theme(None, settings) == "light"
    assert resolve_tui_theme(None, load_settings(_write(tmp_path, {"tui": {}}))) == "auto"
    assert resolve_tui_theme(None, None) == "auto"


def test_tui_themes_match_the_terminal_modes():
    # The app layer keeps its own list (it must not import the TUI); the two
    # vocabularies have to stay the same.
    from austere.tui.terminal_background import THEME_MODES

    assert set(TUI_THEMES) == set(THEME_MODES)


# ── context section ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", [True, False])
def test_context_time_reminder_parses_booleans(tmp_path, value):
    settings = load_settings(_write(tmp_path, {"context": {"time_reminder": value}}))
    assert settings.context.time_reminder is value


def test_context_absent_or_empty_leaves_time_reminder_unset(tmp_path):
    assert load_settings(_write(tmp_path, {})).context is None
    assert load_settings(_write(tmp_path, {"context": {}})).context.time_reminder is None


@pytest.mark.parametrize("section", [True, [], {"time_reminder": "false"}, {"time_reminder": 0}])
def test_context_rejects_malformed_sections(tmp_path, section):
    with pytest.raises(SettingsError, match="context"):
        load_settings(_write(tmp_path, {"context": section}))
