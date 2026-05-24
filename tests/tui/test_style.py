from __future__ import annotations

from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from tui.style import COMMAND_COMPLETER, set_ui_status


def _command_completions() -> list[str]:
    return [
        completion.text
        for completion in COMMAND_COMPLETER.get_completions(Document("/"), CompleteEvent())
    ]


def test_react_v2_completer_includes_compact_commands():
    set_ui_status(mode="react-v2")

    commands = _command_completions()

    assert "/compact" in commands
    assert "/summary" in commands
    assert "/tools" in commands
    assert "/mode plan" not in commands
    assert "/mode reflect" not in commands


def test_react_completer_no_longer_exposes_plan_or_reflect_modes():
    set_ui_status(mode="react")

    commands = _command_completions()

    assert "/mode plan" not in commands
    assert "/mode reflect" not in commands
    assert "/clarify " not in commands
    assert "/rounds " not in commands
