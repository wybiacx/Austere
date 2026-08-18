"""resolve_prompt_profile semantics: precedence, escape hatch, fail-closed.

The parsing shape of the ``prompts`` section is covered in
test_settings_sections.py; this file covers the semantic layer that turns a
CLI selection plus parsed settings into a custom PromptProfile (or None for
the built-in react persona).
"""

from __future__ import annotations

import pytest

from austere.app.config import resolve_prompt_profile
from austere.app.settings_file import load_settings
from austere.core.prompts.model import PromptProfile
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
    assert profile.layers[0].content == PERSONA
    assert profile.layers[0].source == str(tmp_path / "writer.md")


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
