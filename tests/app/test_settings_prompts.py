"""resolve_prompt_profile semantics: precedence, escape hatch, fail-closed.

The parsing shape of the ``prompts`` section is covered in
test_settings_sections.py; this file covers the semantic layer that turns a
CLI selection plus parsed settings into a custom PromptProfile (or None for
the built-in react persona).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from austere.app.config import list_prompt_presets, resolve_prompt_profile
from austere.app.settings_file import load_settings
from austere.core.prompts.model import PromptProfile
from austere.core.prompts.presets import BUILTIN_PROMPT_PRESETS
from tests.helpers.settings_file import _write

PERSONA = "You are a careful technical writer."


def _settings_with_preset(tmp_path, *, active: bool):
    prompt_file = tmp_path / "writer.md"
    prompt_file.write_text(PERSONA, encoding="utf-8")
    section = {"presets": {"writer": str(prompt_file)}}
    if active:
        section["active"] = "writer"
    return load_settings(_write(tmp_path, {"prompts": section}))


def test_returns_none_for_builtin_react_paths(tmp_path):
    assert resolve_prompt_profile(None, None) is None
    assert resolve_prompt_profile(None, load_settings(_write(tmp_path, {}))) is None
    without_active = _settings_with_preset(tmp_path, active=False)
    assert resolve_prompt_profile(None, without_active) is None


def test_cli_name_resolves_preset(tmp_path):
    settings = _settings_with_preset(tmp_path, active=False)

    profile = resolve_prompt_profile("writer", settings)

    assert isinstance(profile, PromptProfile)
    assert profile.name == "writer"
    assert profile.layers[1].content == PERSONA
    assert profile.layers[1].source == str(tmp_path / "writer.md")


def test_active_resolves_preset_without_cli(tmp_path):
    settings = _settings_with_preset(tmp_path, active=True)

    profile = resolve_prompt_profile(None, settings)

    assert isinstance(profile, PromptProfile)
    assert profile.name == "writer"


def test_prompt_react_is_the_escape_hatch_even_with_active_set(tmp_path):
    settings = _settings_with_preset(tmp_path, active=True)

    assert resolve_prompt_profile("react", settings) is None


@pytest.mark.parametrize("reserved", ["planner", "compact", "explorer"])
def test_other_reserved_names_are_rejected(tmp_path, reserved):
    settings = _settings_with_preset(tmp_path, active=False)

    with pytest.raises(ValueError, match="not a main-surface persona"):
        resolve_prompt_profile(reserved, settings)


def test_unknown_preset_name_fails_and_lists_available(tmp_path):
    settings = _settings_with_preset(tmp_path, active=False)

    with pytest.raises(ValueError, match=r"'writer'"):
        resolve_prompt_profile("missing", settings)
    with pytest.raises(ValueError, match="not defined"):
        resolve_prompt_profile("missing", None)


def test_missing_preset_file_fails_closed(tmp_path):
    settings = load_settings(_write(tmp_path, {"prompts": {"presets": {"writer": str(tmp_path / "absent.md")}}}))

    with pytest.raises(ValueError, match="does not exist"):
        resolve_prompt_profile("writer", settings)


@pytest.mark.parametrize("content", ["", "   \n\t  "])
def test_empty_preset_file_fails_closed(tmp_path, content):
    prompt_file = tmp_path / "writer.md"
    prompt_file.write_text(content, encoding="utf-8")
    settings = load_settings(_write(tmp_path, {"prompts": {"presets": {"writer": str(prompt_file)}}}))

    with pytest.raises(ValueError, match="empty"):
        resolve_prompt_profile("writer", settings)


@pytest.mark.parametrize("name", ["security", "intelligence"])
def test_shipped_preset_resolves_from_cli_and_active(tmp_path, name):
    settings = load_settings(_write(tmp_path, {"prompts": {"active": name}}))
    explicit = resolve_prompt_profile(name, None)
    implicit = resolve_prompt_profile(None, settings)

    assert implicit == explicit
    assert explicit.name == name
    assert explicit.layers[1].content == BUILTIN_PROMPT_PRESETS[name].path.read_text(encoding="utf-8")
    assert explicit.layers[1].source == str(BUILTIN_PROMPT_PRESETS[name].path)
    assert resolve_prompt_profile("react", settings) is None


def test_cli_shipped_name_overrides_configured_active(tmp_path):
    settings = _settings_with_preset(tmp_path, active=True)
    assert resolve_prompt_profile("intelligence", settings).name == "intelligence"


def test_user_file_overrides_shipped_preset_in_both_selection_channels(tmp_path):
    path = tmp_path / "own.md"
    path.write_text(PERSONA, encoding="utf-8")
    settings = load_settings(_write(tmp_path, {"prompts": {"active": "security", "presets": {"security": str(path)}}}))
    for selection in (None, "security"):
        profile = resolve_prompt_profile(selection, settings)
        assert profile.layers[1].content == PERSONA
        assert profile.layers[1].source == str(path)


@pytest.mark.parametrize("state", ["missing", "empty", "unreadable", "bad_encoding"])
def test_invalid_user_override_never_falls_back_to_shipped_preset(monkeypatch, tmp_path, state):
    path = tmp_path / "override.md"
    if state == "empty":
        path.write_text("  \n", encoding="utf-8")
    elif state == "bad_encoding":
        path.write_bytes(b"\xff")
    elif state == "unreadable":
        path.write_text(PERSONA, encoding="utf-8")
    settings = load_settings(
        _write(tmp_path, {"prompts": {"active": "intelligence", "presets": {"intelligence": str(path)}}})
    )
    if state == "unreadable":
        original_read = Path.read_text

        def read_text(self, *args, **kwargs):
            if self == path:
                raise PermissionError("unreadable test file")
            return original_read(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
    for selection in (None, "intelligence"):
        with pytest.raises(ValueError, match="prompt preset 'intelligence'"):
            resolve_prompt_profile(selection, settings)


def test_prompt_listing_reports_effective_sources_without_loading_bodies(tmp_path):
    missing = tmp_path / "absent.md"
    settings = load_settings(
        _write(
            tmp_path,
            {"prompts": {"active": "security", "presets": {"security": str(missing), "writer": str(missing)}}},
        )
    )
    rows = {item.name: item for item in list_prompt_presets(settings)}
    assert set(rows) == {"react", "security", "intelligence", "writer"}
    assert rows["security"].source == "user"
    assert rows["security"].overrides_builtin
    assert rows["security"].path == missing
    assert [item.name for item in rows.values() if item.is_default] == ["security"]
    assert rows["intelligence"].source == "builtin"
    assert not rows["writer"].overrides_builtin
    assert [item.name for item in list_prompt_presets(None) if item.is_default] == ["react"]


def test_unknown_prompt_reports_builtin_and_user_choices(tmp_path):
    with pytest.raises(ValueError) as error:
        resolve_prompt_profile("unknown", _settings_with_preset(tmp_path, active=False))
    for name in ("react", "security", "intelligence", "writer"):
        assert repr(name) in str(error.value)


def test_unused_path_is_not_expanded_during_listing_or_builtin_selection(monkeypatch, tmp_path):
    unused = Path("~unavailable-user/persona.md")
    settings = load_settings(_write(tmp_path, {"prompts": {"presets": {"unused": str(unused)}}}))
    original_expand = Path.expanduser

    def expanduser(self):
        if self == unused:
            raise RuntimeError("Could not determine home directory.")
        return original_expand(self)

    monkeypatch.setattr(Path, "expanduser", expanduser)
    assert next(item for item in list_prompt_presets(settings) if item.name == "unused").path == unused
    assert resolve_prompt_profile("intelligence", settings).name == "intelligence"
    with pytest.raises(RuntimeError, match="home directory"):
        resolve_prompt_profile("unused", settings)


def test_selected_user_path_still_expands_home(tmp_path):
    prompt = Path.home() / "persona.md"
    prompt.write_text(PERSONA, encoding="utf-8")
    settings = load_settings(_write(tmp_path, {"prompts": {"presets": {"writer": "~/persona.md"}}}))
    assert resolve_prompt_profile("writer", settings).layers[1].source == str(prompt)
