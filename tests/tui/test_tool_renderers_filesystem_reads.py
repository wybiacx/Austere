from __future__ import annotations

import pytest

from austere.tui.tools import (
    ToolRenderContext,
    get_renderer,
)
from tests.helpers.tui_tool_renderers import _render_to_text


@pytest.mark.parametrize(
    "pagination", [{}, {"offset": 3, "limit": 20}, {"offset": 0, "limit": -1}, {"limit": "invalid"}]
)
def test_read_scope_detail_omits_pagination_without_changing_arguments(recording_console, pagination):
    args = {"file_path": "/outside/file", **pagination}
    ctx = ToolRenderContext("read_file", arguments=args)
    renderer = get_renderer("read_file")
    assert renderer.render_scope_approval_detail(ctx).plain == ""
    assert ctx.arguments == {"file_path": "/outside/file", **pagination}
    original = _render_to_text(recording_console, renderer.render_approval_detail(ctx))
    for key in pagination:
        assert f"{key}:" in original


def test_read_scope_detail_keeps_other_display_arguments(recording_console):
    ctx = ToolRenderContext(
        "read_file",
        arguments={"file_path": "/real/path", "offset": 3},
        display_arguments={"file_path": "display/path", "offset": 3, "extra": "visible"},
    )
    out = _render_to_text(recording_console, get_renderer("read_file").render_scope_approval_detail(ctx))
    assert "extra:" in out and "visible" in out
    assert "offset" not in out and "path" not in out
    assert ctx.arguments == {"file_path": "/real/path", "offset": 3}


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


def test_read_file_image_result_renders_info_line(recording_console):
    ctx = ToolRenderContext(
        name="read_file",
        arguments={"file_path": "assets/shot.png"},
        status="ok",
        result_text="Read image file: assets/shot.png (image/png, 1024x768, 2097152 bytes)",
        display_metadata={"image": {"mime_type": "image/png", "width": 1024, "height": 768, "size_bytes": 2097152}},
    )
    out = _render_to_text(recording_console, get_renderer("read_file").render_result(ctx))
    assert "Read" in out
    assert "assets/shot.png" in out
    assert "image/png" in out
    assert "1024x768" in out
    assert "2.0 MB" in out


def test_read_file_image_result_without_dimensions_omits_them(recording_console):
    ctx = ToolRenderContext(
        name="read_file",
        arguments={"file_path": "assets/shot.png"},
        status="ok",
        display_metadata={"image": {"mime_type": "image/png", "size_bytes": 512}},
    )
    out = _render_to_text(recording_console, get_renderer("read_file").render_result(ctx))
    assert "image/png" in out
    assert "512 B" in out
    assert "x" not in out.replace("png", "").replace("512 B", "")


def test_read_file_image_error_keeps_error_rendering(recording_console):
    ctx = ToolRenderContext(
        name="read_file",
        status="error",
        result_text="Error: image file exceeds the limit",
        display_metadata={"image": {"mime_type": "image/png", "size_bytes": 1}},
    )
    out = _render_to_text(recording_console, get_renderer("read_file").render_result(ctx))
    assert "exceeds the limit" in out
