"""Tool renderer registry + per-tool renderers."""

from __future__ import annotations

from tui.v2.tool_renderers import (
    ToolRenderContext,
    ToolRenderer,
    _strip_exit_code,
    get_renderer,
    register,
)


def _render_to_text(recording_console, renderable) -> str:
    if renderable is None:
        return ""
    recording_console.print(renderable)
    return recording_console.export_text(clear=True)


def test_registry_returns_generic_for_unknown():
    renderer = get_renderer("definitely_not_registered")
    assert isinstance(renderer, ToolRenderer)
    assert renderer.name == "generic"


def test_registry_finds_registered():
    assert get_renderer("read_file").name == "read_file"
    assert get_renderer("update_file").name == "update_file"
    assert get_renderer("run_bash").name == "run_bash"


def test_register_custom_renderer_overrides():
    class CustomEcho(ToolRenderer):
        name = "echo_custom"

    register(CustomEcho())
    assert get_renderer("echo_custom").name == "echo_custom"


def test_render_context_from_payload_defaults():
    ctx = ToolRenderContext.from_payload({})
    assert ctx.name == "tool"
    assert ctx.arguments == {}
    assert ctx.status == ""
    assert ctx.result_text == ""


def test_render_context_from_payload_full():
    ctx = ToolRenderContext.from_payload(
        {"name": "read_file", "arguments": {"path": "x"}, "status": "ok", "text": "hi"}
    )
    assert ctx.name == "read_file"
    assert ctx.arguments == {"path": "x"}
    assert ctx.status == "ok"
    assert ctx.result_text == "hi"


def test_strip_exit_code_parses_trailing_marker():
    code, body = _strip_exit_code("line one\nline two\n[exit code: 0]")
    assert code == 0
    assert "line one" in body
    assert "[exit code" not in body


def test_strip_exit_code_returns_none_when_missing():
    code, body = _strip_exit_code("just text")
    assert code is None
    assert body == "just text"


def test_read_file_call_renders_path(recording_console):
    ctx = ToolRenderContext(name="read_file", arguments={"path": "core_v2/runtime/event.py"})
    out = _render_to_text(recording_console, get_renderer("read_file").render_call(ctx))
    assert "read_file" in out
    assert "core_v2/runtime/event.py" in out


def test_read_file_quiet_on_ok(recording_console):
    ctx = ToolRenderContext(name="read_file", status="ok", result_text="contents")
    assert get_renderer("read_file").render_result(ctx) is None


def test_read_file_renders_error(recording_console):
    ctx = ToolRenderContext(name="read_file", status="error", result_text="no such file")
    rendered = get_renderer("read_file").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "no such file" in out


def test_write_file_call_includes_content_preview(recording_console):
    ctx = ToolRenderContext(
        name="write_file",
        arguments={"path": "foo.txt", "content": "hello\nworld\n"},
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_call(ctx))
    assert "write_file" in out
    assert "foo.txt" in out
    assert "hello" in out


def test_update_file_approval_includes_diff(recording_console):
    ctx = ToolRenderContext(
        name="update_file",
        arguments={"path": "x.py", "old_text": "foo", "new_text": "bar"},
    )
    rendered = get_renderer("update_file").render_approval_detail(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "x.py" in out
    assert "-foo" in out or "foo" in out
    assert "+bar" in out or "bar" in out


def test_update_file_approval_flags_missing_args(recording_console):
    ctx = ToolRenderContext(
        name="update_file", arguments={"path": "x.py"}
    )
    rendered = get_renderer("update_file").render_approval_detail(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "missing" in out


def test_run_bash_result_extracts_exit_code(recording_console):
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="hello\n[exit code: 0]",
        arguments={"command": "echo hello"},
    )
    rendered = get_renderer("run_bash").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "exit 0" in out
    assert "hello" in out


def test_run_bash_non_zero_marks_error(recording_console):
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="boom\n[exit code: 1]",
        arguments={"command": "false"},
    )
    rendered = get_renderer("run_bash").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "exit 1" in out


def test_calculator_result_shows_value(recording_console):
    ctx = ToolRenderContext(name="calculator", status="ok", result_text="42")
    rendered = get_renderer("calculator").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "42" in out


def test_generic_renderer_handles_unknown_tool(recording_console):
    ctx = ToolRenderContext(name="mystery_tool", arguments={"foo": "bar"}, status="ok", result_text="done")
    renderer = get_renderer("mystery_tool")
    out_call = _render_to_text(recording_console, renderer.render_call(ctx))
    out_result = _render_to_text(recording_console, renderer.render_result(ctx))
    assert "mystery_tool" in out_call
    assert "foo" in out_call
    assert "ok" in out_result
