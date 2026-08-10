from __future__ import annotations

from austere.tui.tool_renderers import (
    ToolRenderContext,
    get_renderer,
)
from tests.helpers.tui_tool_renderers import _render_to_text


def test_bash_approval_shows_full_long_command(recording_console):
    command = "printf '%s\\n' " + " ".join(f"item_{i}" for i in range(30))
    ctx = ToolRenderContext(
        name="bash",
        arguments={"command": command, "timeout": 120},
    )

    rendered = get_renderer("bash").render_approval_detail(ctx)
    out = _render_to_text(recording_console, rendered)

    assert "printf" in out
    assert "item_29" in out
    assert "timeout" not in out
    assert "120" not in out
    assert "chars" not in out
    assert "<" not in out
    assert "chars>" not in out
    assert "sandbox" not in out


def test_bash_approval_title_shows_in_sandbox():
    ctx = ToolRenderContext(
        name="bash",
        arguments={"command": "uv run pytest", "explanation": "run focused tests"},
        execution_sandboxed=True,
    )

    assert get_renderer("bash").approval_title_suffix(ctx) == "run focused tests · in sandbox"


def test_bash_approval_title_shows_out_of_sandbox():
    ctx = ToolRenderContext(
        name="bash",
        arguments={"command": "uv run pytest"},
        execution_sandboxed=False,
    )

    assert get_renderer("bash").approval_title_suffix(ctx) == "out of sandbox"


def test_bash_approval_title_labels_per_call_escape_as_out_of_sandbox():
    ctx = ToolRenderContext(
        name="bash",
        arguments={"command": "uv run pytest", "sandbox": False},
        execution_sandboxed=False,
    )

    assert get_renderer("bash").approval_title_suffix(ctx) == "out of sandbox"


def test_shell_approval_title_shows_out_of_sandbox(recording_console):
    ctx = ToolRenderContext(
        name="shell",
        arguments={"command": "Get-ChildItem"},
        execution_sandboxed=False,
    )

    renderer = get_renderer("shell")
    out = _render_to_text(recording_console, renderer.render_approval_detail(ctx))

    assert renderer.approval_title_suffix(ctx) == "out of sandbox"
    assert "Get-ChildItem" in out


def test_bash_approval_shows_explanation_in_title(recording_console):
    ctx = ToolRenderContext(
        name="bash",
        arguments={"command": "rm build/cache", "explanation": "clear the stale build cache"},
    )
    renderer = get_renderer("bash")
    assert renderer.approval_title_suffix(ctx) == "clear the stale build cache"
    out = _render_to_text(recording_console, renderer.render_approval_detail(ctx))
    assert "rm build/cache" in out


def test_bash_call_shows_explanation_in_title(recording_console):
    ctx = ToolRenderContext(
        name="bash",
        arguments={"command": "rm build/cache", "explanation": "clear the stale build cache"},
    )

    out = _render_to_text(recording_console, get_renderer("bash").render_call(ctx))

    assert "Bash · clear the stale build cache" in out
    assert "tool ·" not in out
    assert "rm build/cache" in out


def test_bash_approval_omits_blank_explanation():
    ctx = ToolRenderContext(name="bash", arguments={"command": "ls", "explanation": "  "})
    assert get_renderer("bash").approval_title_suffix(ctx) == ""


def test_shell_approval_shows_explanation_in_title(recording_console):
    ctx = ToolRenderContext(
        name="shell",
        arguments={"command": "Remove-Item cache", "explanation": "drop\n  stale   cache"},
    )
    renderer = get_renderer("shell")
    # Newlines and runs of whitespace collapse to single spaces for the title.
    assert renderer.approval_title_suffix(ctx) == "drop stale cache"
    out = _render_to_text(recording_console, renderer.render_approval_detail(ctx))
    assert "Remove-Item cache" in out


def test_shell_call_shows_explanation_in_title(recording_console):
    ctx = ToolRenderContext(
        name="shell",
        arguments={"command": "Remove-Item cache", "explanation": "drop\n  stale   cache"},
    )

    out = _render_to_text(recording_console, get_renderer("shell").render_call(ctx))

    assert "Shell · drop stale cache" in out
    assert "tool ·" not in out
    assert "Remove-Item cache" in out
