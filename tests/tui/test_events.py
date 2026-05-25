import json
from unittest.mock import AsyncMock

import pytest

from tui import events
from tui.style import set_ui_status


@pytest.mark.asyncio
async def test_on_tool_approval_auto_mode_skips_prompt(monkeypatch):
    set_ui_status(approval_auto=True)
    select_prompt = AsyncMock()
    monkeypatch.setattr(events, "select_prompt", select_prompt)

    try:
        result = await events.on_tool_approval("run_bash", '{"command": "ls"}')
    finally:
        set_ui_status(approval_auto=False)

    assert result.approved is True
    assert result.feedback == ""
    select_prompt.assert_not_called()


def test_format_tool_result_preview_limits_lines():
    detail = "\n".join(f"line {i}" for i in range(1, 9))

    preview = events.format_tool_result_preview(detail, max_lines=3)

    assert "line 1" in preview.text
    assert "line 3" in preview.text
    assert "line 4" not in preview.text
    assert "... (5 more lines)" in preview.text


def test_format_tool_result_preview_extracts_exit_code():
    preview = events.format_tool_result_preview("hello\n[exit code: 0]")

    assert preview.text == "hello"
    assert preview.exit_code == 0


def test_format_tool_result_preview_extracts_nonzero_exit_code():
    preview = events.format_tool_result_preview("failed\n[exit code: 42]")

    assert preview.text == "failed"
    assert preview.exit_code == 42


def test_format_tool_approval_detail_shows_full_bash_command():
    command = "printf 'hello world' && " + "echo very-long-value " * 20
    detail = events.format_tool_approval_detail("run_bash", json.dumps({"command": command}))

    assert detail == f"run_bash command:\n{command}"
    assert "..." not in detail


def test_format_tool_approval_detail_includes_bash_timeout():
    detail = events.format_tool_approval_detail(
        "run_bash",
        '{"command": "sleep 5", "timeout": 10}',
    )

    assert detail == "run_bash command timeout=10:\nsleep 5"


def test_format_tool_approval_detail_keeps_non_bash_preview():
    detail = events.format_tool_approval_detail("calculator", '{"expression": "1 + 1"}')

    assert detail == "calculator(expression=1 + 1)"


def test_reasoning_delta_is_hidden(monkeypatch, capfd):
    monkeypatch.setattr(events, "render_markdown_delta", lambda text: None)

    events.on_event_styled("React", "ReasoningDelta", "hidden reasoning")

    assert "hidden reasoning" not in capfd.readouterr().out
