"""Call-head rendering for the git read-only tools' distinguishing arguments."""

from __future__ import annotations

from austere.tui.tool_renderers import ToolRenderContext, get_renderer
from tests.helpers.tui_tool_renderers import _render_to_text


def test_git_log_call_shows_include_body(recording_console):
    ctx = ToolRenderContext(name="git_log", arguments={"include_body": True})
    out = _render_to_text(recording_console, get_renderer("git_log").render_call(ctx))
    assert "include_body" in out

    default_ctx = ToolRenderContext(name="git_log", arguments={})
    default_out = _render_to_text(recording_console, get_renderer("git_log").render_call(default_ctx))
    assert "include_body" not in default_out


def test_git_diff_call_shows_stat(recording_console):
    ctx = ToolRenderContext(name="git_diff", arguments={"from_ref": "HEAD~3", "stat": True})
    out = _render_to_text(recording_console, get_renderer("git_diff").render_call(ctx))
    assert "HEAD~3 --stat" in out

    bare_ctx = ToolRenderContext(name="git_diff", arguments={"stat": True})
    bare_out = _render_to_text(recording_console, get_renderer("git_diff").render_call(bare_ctx))
    assert "--stat" in bare_out


def test_git_show_call_shows_stat(recording_console):
    ctx = ToolRenderContext(name="git_show", arguments={"ref": "HEAD", "stat": True})
    out = _render_to_text(recording_console, get_renderer("git_show").render_call(ctx))
    assert "HEAD --stat" in out

    default_ctx = ToolRenderContext(name="git_show", arguments={"ref": "HEAD"})
    default_out = _render_to_text(recording_console, get_renderer("git_show").render_call(default_ctx))
    assert "--stat" not in default_out
