from __future__ import annotations

from austere.tui.tool_renderers import (
    ToolRenderContext,
    get_renderer,
)
from tests.helpers.tui_tool_renderers import _render_to_text


def test_read_file_call_renders_path(recording_console):
    ctx = ToolRenderContext(
        name="read_file",
        arguments={"file_path": "austere.core/runtime/event.py", "offset": 10, "limit": 20},
    )
    out = _render_to_text(recording_console, get_renderer("read_file").render_call(ctx))
    assert "Read · austere.core/runtime/event.py" in out
    assert "austere.core/runtime/event.py" in out
    assert "path:" not in out
    assert "offset" not in out
    assert "limit" not in out
    assert "range" not in out


def test_update_file_call_renders_path_without_args(recording_console):
    ctx = ToolRenderContext(
        name="update_file",
        arguments={
            "file_path": "src/main.rs",
            "old_string": "a",
            "new_string": "b",
        },
    )
    out = _render_to_text(recording_console, get_renderer("update_file").render_call(ctx))
    assert "Update · src/main.rs" in out
    assert "path:" not in out
    assert "expected:" not in out
    assert "3" not in out


def test_list_directory_call_renders_depth_path(recording_console):
    ctx = ToolRenderContext(
        name="list_directory",
        arguments={"path": ".", "depth": 3},
    )
    out = _render_to_text(recording_console, get_renderer("list_directory").render_call(ctx))
    assert "List · ." in out
    assert "depth 3" in out


def test_read_file_quiet_on_ok(recording_console):
    ctx = ToolRenderContext(name="read_file", status="ok", result_text="contents")
    assert get_renderer("read_file").render_result(ctx) is None


def test_expanded_read_only_filesystem_tools_quiet_on_ok(recording_console):
    ctx = ToolRenderContext(name="find_files", status="ok", result_text="contents")
    assert get_renderer("find_files").render_result(ctx) is None


def test_read_file_renders_error(recording_console):
    ctx = ToolRenderContext(name="read_file", status="error", result_text="no such file")
    rendered = get_renderer("read_file").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "no such file" in out
