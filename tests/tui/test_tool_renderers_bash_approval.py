from __future__ import annotations

import pytest

from austere.tui.tools import (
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


@pytest.mark.parametrize(
    ("arguments", "sandboxed", "suffix"),
    [
        ({"command": "uv run pytest", "explanation": "run focused tests"}, True, "run focused tests · in sandbox"),
        ({"command": "uv run pytest"}, False, "out of sandbox"),
        ({"command": "uv run pytest", "sandbox": False}, False, "out of sandbox"),
    ],
    ids=["in-sandbox", "out-of-sandbox", "per-call-escape"],
)
def test_bash_approval_title_labels_sandbox(arguments, sandboxed, suffix):
    ctx = ToolRenderContext(name="bash", arguments=arguments, execution_sandboxed=sandboxed)

    assert get_renderer("bash").approval_title_suffix(ctx) == suffix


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


def test_bash_approval_omits_blank_explanation():
    ctx = ToolRenderContext(name="bash", arguments={"command": "ls", "explanation": "  "})
    assert get_renderer("bash").approval_title_suffix(ctx) == ""


_EXPLAINED = [
    ("bash", "Bash", "rm build/cache", "clear the stale build cache", "clear the stale build cache"),
    # Newlines and runs of whitespace collapse to single spaces for the title.
    ("shell", "Shell", "Remove-Item cache", "drop\n  stale   cache", "drop stale cache"),
]


@pytest.mark.parametrize(("name", "label", "command", "explanation", "title"), _EXPLAINED, ids=["bash", "shell"])
def test_approval_shows_explanation_in_title(recording_console, name, label, command, explanation, title):
    ctx = ToolRenderContext(name=name, arguments={"command": command, "explanation": explanation})
    renderer = get_renderer(name)
    assert renderer.approval_title_suffix(ctx) == title
    out = _render_to_text(recording_console, renderer.render_approval_detail(ctx))
    assert command in out


@pytest.mark.parametrize(("name", "label", "command", "explanation", "title"), _EXPLAINED, ids=["bash", "shell"])
def test_call_shows_explanation_in_title(recording_console, name, label, command, explanation, title):
    ctx = ToolRenderContext(name=name, arguments={"command": command, "explanation": explanation})

    out = _render_to_text(recording_console, get_renderer(name).render_call(ctx))

    assert f"{label} · {title}" in out
    assert "tool ·" not in out
    assert command in out
