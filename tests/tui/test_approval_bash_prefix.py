from __future__ import annotations

import pytest

from austere.core.tools.implementations.shell.bash_prefix_approval import BASH_APPROVAL_CANCEL_REASON
from austere.tui import adapter as v2_adapter
from austere.tui.controls.select import ChoiceLabel
from tests.helpers.tui_approval import _frontend, _invocation


@pytest.mark.asyncio
async def test_bash_approval_shows_accept_remember_and_cancel(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["title"] = title
        captured["choices"] = [(value, str(label)) for value, label in choices]
        assert kw["presentation"] == "auto"
        assert all(isinstance(label, ChoiceLabel) for _, label in choices)
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend(lambda _inv: "uv run *").request_tool_approval(
        _invocation("bash", {"command": "uv run pytest", "prefix": "uv run"})
    )

    assert result.approved is True
    assert captured["title"] == "select an action"
    assert [value for value, _label in captured["choices"]] == ["approve", "remember", "cancel_to_human"]
    assert captured["choices"][0][1] == "accept · run once"
    assert captured["choices"][1][1] == "remember · allow `uv run …` without asking"
    assert captured["choices"][2][1] == "cancel · return to user"


@pytest.mark.asyncio
async def test_bash_approval_hides_remember_for_spoofed_prefix(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["choices"] = [(value, str(label)) for value, label in choices]
        assert all(isinstance(label, ChoiceLabel) for _, label in choices)
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend(lambda _inv: "uv run *").request_tool_approval(
        _invocation("bash", {"command": "rm -rf .", "prefix": "uv run pytest"})
    )

    assert result.approved is True
    assert [value for value, _label in captured["choices"]] == ["approve", "cancel_to_human"]


@pytest.mark.asyncio
async def test_bash_approval_shows_remember_for_compound_command_with_matching_prefix(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["choices"] = [(value, str(label)) for value, label in choices]
        assert all(isinstance(label, ChoiceLabel) for _, label in choices)
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend(lambda _inv: "uv run *").request_tool_approval(
        _invocation("bash", {"command": "uv run pytest | tail -20", "prefix": "uv run pytest"})
    )

    assert result.approved is True
    assert [value for value, _label in captured["choices"]] == ["approve", "remember", "cancel_to_human"]
    assert captured["choices"][1][1] == "remember · allow `uv run …` without asking"


@pytest.mark.asyncio
async def test_bash_approval_remember_writes_prefix_and_approves(recording_console, monkeypatch):
    remembered = []
    messages = []

    async def fake_select(self, title, choices, default_index=0, **kw):
        return "remember"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.TerminalAdapter, "print_info", lambda self, message: messages.append(message))

    frontend = _frontend(lambda inv: remembered.append(inv.arguments["command"]) or "uv run *")
    result = await frontend.request_tool_approval(_invocation("bash", {"command": "uv run pytest"}))

    assert remembered == ["uv run pytest"]
    assert result.approved is True
    assert result.continue_batch is True
    assert result.continue_graph is True
    assert messages == ["remembered bash approval prefix: uv run"]


@pytest.mark.asyncio
async def test_bash_approval_cancel_returns_to_human(recording_console, monkeypatch):
    async def fake_select(self, title, choices, default_index=0, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend(lambda _inv: "uv run *").request_tool_approval(
        _invocation("shell", {"command": "uv run pytest"})
    )

    assert result.approved is False
    assert result.continue_batch is False
    assert result.continue_graph is True
    assert result.reason == BASH_APPROVAL_CANCEL_REASON


@pytest.mark.asyncio
async def test_bash_approval_detail_has_no_left_rule(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    await _frontend().request_tool_approval(
        _invocation("bash", {"command": "wc -l data.txt", "explanation": "验证文件行数"})
    )
    out = recording_console.export_text()
    command_line = next(line for line in out.splitlines() if "wc -l data.txt" in line)
    assert "│" not in command_line
    # Head and body are separated by a blank line here too.
    lines = out.splitlines()
    title_index = next(index for index, line in enumerate(lines) if line.strip() == "Bash · 验证文件行数")
    assert lines[title_index + 1].strip() == ""
