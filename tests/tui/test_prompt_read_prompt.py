from __future__ import annotations

from types import SimpleNamespace

import pytest

from austere.core.tools.flow.policy import PolicySet
from austere.tui import adapter as v2_adapter
from austere.tui.adapter import TerminalAdapter


def test_read_prompt_binds_input_shortcuts():
    frontend = TerminalAdapter(PolicySet())

    keys = [binding.keys for binding in frontend._read_prompt_keys().bindings]

    assert ("c-l",) in keys
    assert ("escape", "escape") not in keys


def test_read_prompt_binds_rollback_shortcut_when_enabled():
    frontend = TerminalAdapter(PolicySet())

    keys = [binding.keys for binding in frontend._read_prompt_keys(allow_rollback_shortcut=True).bindings]

    assert ("c-l",) in keys
    assert ("escape", "escape") in keys


def test_read_prompt_double_escape_returns_rollback_command():
    frontend = TerminalAdapter(PolicySet())
    binding = next(
        binding
        for binding in frontend._read_prompt_keys(allow_rollback_shortcut=True).bindings
        if binding.keys == ("escape", "escape")
    )
    result = {}

    def exit_app(*, result: str) -> None:
        result_holder["result"] = result

    result_holder = result
    event = SimpleNamespace(app=SimpleNamespace(exit=exit_app))

    binding.handler(event)

    assert result["result"] == "/rollback"


@pytest.mark.asyncio
async def test_read_prompt_one_shot_echoes_without_rules(recording_console, monkeypatch):
    captured_keys = []

    class TtyStdin:
        def isatty(self) -> bool:
            return True

    class FakeSession:
        def __init__(self, **kwargs) -> None:
            pass

        async def prompt_async(self, prompt_text, **kwargs):
            captured_keys.append([binding.keys for binding in kwargs["key_bindings"].bindings])
            return "hello"

    frontend = TerminalAdapter(PolicySet())
    # With no persistent controller, read_prompt falls to the modal one-shot path,
    # which constructs a PromptSession; stub it so no real TTY is touched.
    monkeypatch.setattr("sys.stdin", TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(v2_adapter, "PromptSession", FakeSession)

    assert await frontend.read_prompt() == "hello"
    assert ("escape", "escape") not in captured_keys[-1]
    assert await frontend.read_prompt(allow_rollback_shortcut=True) == "hello"
    assert ("escape", "escape") in captured_keys[-1]
    # Blank-aware filter: the second echo settles the blank the first one left
    # owing (D21), so the two are separated by a whitespace-only line.
    lines = [line for line in recording_console.export_text().splitlines() if line.strip()]
    assert len(lines) == 2
    assert not any(line.startswith("─") for line in lines)
    assert all("› hello" in line for line in lines)


@pytest.mark.asyncio
async def test_one_shot_prompt_echoes_as_user_message_without_rules(recording_console, monkeypatch):
    captured: dict[str, object] = {}

    class FakeSession:
        def __init__(self, **kwargs) -> None:
            captured["erase_when_done"] = kwargs["erase_when_done"]

        async def prompt_async(self, prompt_text, **kwargs):
            captured["prompt_text"] = prompt_text
            return "hello"

    frontend = TerminalAdapter(PolicySet())
    monkeypatch.setattr(v2_adapter, "PromptSession", FakeSession)

    result = await frontend._one_shot_prompt("your view ", allow_rollback_shortcut=False)

    assert result == "hello"
    assert captured["erase_when_done"] is True
    assert captured["prompt_text"] == [("class:prompt", "› "), ("class:muted", "your view  ")]
    lines = recording_console.export_text().splitlines()
    # The echo ends blank-less and owes the separating blank to whatever renders
    # next (D21) — the live region, or the input box below it.
    assert len(lines) == 1
    assert "› your view  hello" in lines[0]
    assert not lines[0].startswith("─")


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["", "feedback"])
async def test_one_shot_only_primary_input_has_toolbar_and_mode_shortcut(recording_console, monkeypatch, label):
    captured = {}

    class FakeSession:
        def __init__(self, **kwargs):
            captured["toolbar"] = kwargs["bottom_toolbar"]

        async def prompt_async(self, prompt_text, **kwargs):
            captured["bindings"] = kwargs["key_bindings"].bindings
            return "answer"

    frontend = TerminalAdapter(PolicySet())
    monkeypatch.setattr(v2_adapter, "PromptSession", FakeSession)
    assert await frontend._one_shot_prompt(label, allow_rollback_shortcut=False) == "answer"
    toggle = next((binding for binding in captured["bindings"] if binding.keys == ("s-tab",)), None)
    if label:
        assert captured["toolbar"] is None
        assert toggle is None
        assert frontend.approval_mode_label() == "manual"
    else:
        assert captured["toolbar"] == frontend._bottom_toolbar
        assert toggle is not None
        toggle.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))
        assert frontend.approval_mode_label() == "auto edits"
