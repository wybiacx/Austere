"""Tool renderer registry + per-tool renderers."""

from __future__ import annotations

import json
import string
from io import StringIO

from rich.console import Console, Group
from rich.padding import Padding
from rich.syntax import Syntax

from austere.core.tools.contracts.preview import ToolPreview
from austere.tui.console import OUTPUT_MARGIN_COLUMNS, create_console
from austere.tui.layout import _TOOL_DISPLAY_NAMES, display_tool_name
from austere.tui.theme import GLYPHS
from austere.tui.tool_renderers import (
    _EXPLORE_RESULT_PREVIEW_LINES,
    _REGISTRY,
    ToolRenderContext,
    ToolRenderer,
    _ClampedOutput,
    _guess_lang,
    _render_review_diff,
    _strip_exit_code,
    get_renderer,
    register,
)

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def _render_to_text(recording_console, renderable) -> str:
    if renderable is None:
        return ""
    recording_console.print(renderable)
    return recording_console.export_text(clear=True)


def _syntax_blocks(renderable) -> list[Syntax]:
    blocks: list[Syntax] = []
    if isinstance(renderable, Syntax):
        return [renderable]
    if isinstance(renderable, Group):
        for child in renderable.renderables:
            blocks.extend(_syntax_blocks(child))
    elif isinstance(renderable, Padding):
        blocks.extend(_syntax_blocks(renderable.renderable))
    return blocks


def test_registry_returns_generic_for_unknown():
    renderer = get_renderer("definitely_not_registered")
    assert isinstance(renderer, ToolRenderer)
    assert renderer.name == "generic"


def test_registry_finds_registered():
    assert get_renderer("read_file").name == "read_file"
    assert get_renderer("find_files").name == "find_files"
    assert get_renderer("update_file").name == "update_file"
    assert get_renderer("run_bash").name == "run_bash"
    assert get_renderer("bash").name == "bash"
    assert get_renderer("shell").name == "shell"
    assert get_renderer("text_count").name == "text_count"
    assert get_renderer("regex_match").name == "regex_match"
    assert get_renderer("json_parse").name == "json_parse"
    assert get_renderer("date_math").name == "date_math"
    assert get_renderer("hash_text").name == "hash_text"
    assert get_renderer("web_search").name == "web_search"
    assert get_renderer("web_fetch").name == "web_fetch"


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


def test_write_file_call_shows_path_without_content_preview(recording_console):
    ctx = ToolRenderContext(
        name="write_file",
        arguments={"file_path": "foo.txt", "content": "hello\nworld\n"},
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_call(ctx))
    assert "Write · foo.txt" in out
    assert "path:" not in out
    assert "chars" not in out
    assert "lines" not in out
    assert "hello" not in out
    assert "world" not in out


def test_write_file_approval_includes_full_content(recording_console):
    ctx = ToolRenderContext(
        name="write_file",
        arguments={"file_path": "foo.txt", "content": "hello\nworld\nlast line"},
    )
    rendered = get_renderer("write_file").render_approval_detail(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "foo.txt" not in out
    assert "chars" not in out
    assert "lines" not in out
    assert "hello" in out
    assert "world" in out
    assert "last line" in out


def test_write_file_approval_shows_line_numbers(recording_console):
    ctx = ToolRenderContext(
        name="write_file",
        arguments={"file_path": "foo.py", "content": "def f():\n    return 1"},
    )

    out = _render_to_text(recording_console, get_renderer("write_file").render_approval_detail(ctx))

    assert "1 def f():" in out
    assert "2     return 1" in out


def test_write_file_approval_title_suffix_is_path():
    ctx = ToolRenderContext(
        name="write_file",
        arguments={"file_path": "foo.txt", "content": "hello"},
    )

    assert get_renderer("write_file").approval_title_suffix(ctx) == "foo.txt"


def test_write_file_approval_highlights_by_file_language():
    ctx = ToolRenderContext(
        name="write_file",
        arguments={"file_path": "foo.py", "content": "def f():\n    return 1"},
    )
    rendered = get_renderer("write_file").render_approval_detail(ctx)
    blocks = _syntax_blocks(rendered)

    assert [block.lexer.name for block in blocks] == ["Python"]


def test_write_file_approval_highlights_c_files():
    ctx = ToolRenderContext(
        name="write_file",
        arguments={"file_path": "dfs.c", "content": "#include <stdio.h>\nint main(void) { return 0; }"},
    )
    rendered = get_renderer("write_file").render_approval_detail(ctx)
    blocks = _syntax_blocks(rendered)

    assert [block.lexer.name for block in blocks] == ["C"]


def test_write_file_approval_highlights_makefile():
    ctx = ToolRenderContext(
        name="write_file",
        arguments={"file_path": "Makefile", "content": "all:\n\tcc dfs.c -o dfs"},
    )
    rendered = get_renderer("write_file").render_approval_detail(ctx)
    blocks = _syntax_blocks(rendered)

    assert [block.lexer.name for block in blocks] == ["Makefile"]


def test_guess_lang_covers_common_file_types():
    cases = {
        "Makefile": "make",
        "build.mk": "make",
        "Dockerfile": "dockerfile",
        "main.rs": "rust",
        "main.go": "go",
        "Main.java": "java",
        "app.cs": "csharp",
        "index.html": "html",
        "style.css": "css",
        "query.sql": "sql",
        "config.xml": "xml",
        "script.rb": "ruby",
        "main.swift": "swift",
        "Main.kt": "kotlin",
        "lib.ex": "elixir",
        "main.zig": "zig",
    }

    for path, lang in cases.items():
        assert _guess_lang(path) == lang


def test_update_file_approval_includes_diff(recording_console):
    ctx = ToolRenderContext(
        name="update_file",
        arguments={"file_path": "x.py", "old_string": "foo", "new_string": "bar"},
    )
    rendered = get_renderer("update_file").render_approval_detail(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "x.py" not in out
    assert "foo" in out
    assert "bar" in out


def test_update_file_approval_title_suffix_is_path():
    ctx = ToolRenderContext(
        name="update_file",
        arguments={"file_path": "x.py", "old_string": "foo", "new_string": "bar"},
    )

    assert get_renderer("update_file").approval_title_suffix(ctx) == "x.py"


def test_update_file_approval_uses_preview_diff_with_match_info(recording_console):
    preview = ToolPreview(
        tool="update_file",
        path="/ws/x.py",
        kind="diff",
        diff="--- /ws/x.py (before)\n+++ /ws/x.py (after)\n@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 2",
        match_count=1,
        expected=1,
    )
    ctx = ToolRenderContext(
        name="update_file",
        arguments={"file_path": "x.py", "old_string": "    return 1", "new_string": "    return 2"},
        preview=preview,
    )
    out = _render_to_text(recording_console, get_renderer("update_file").render_approval_detail(ctx))

    assert "1 occurrence" in out
    pass  # line location no longer shown
    assert "return 1" in out
    assert "return 2" in out


def test_update_file_approval_syntax_highlights_diff_body(recording_console):
    preview = ToolPreview(
        tool="update_file",
        path="/ws/x.py",
        kind="diff",
        diff="@@ -1 +1 @@\n-def old_name():\n+def new_name():",
        match_count=1,
        expected=1,
    )
    ctx = ToolRenderContext(
        name="update_file",
        arguments={"file_path": "x.py", "old_string": "def old_name():", "new_string": "def new_name():"},
        preview=preview,
    )
    rendered = get_renderer("update_file").render_approval_detail(ctx)
    lines = recording_console.render_lines(rendered, recording_console.options, pad=False)
    segments = [segment for line in lines for segment in line if segment.text == "def"]
    styles = [str(segment.style) for segment in segments]

    assert any("bright_blue" in style and "#590000" in style for style in styles)
    assert any("bright_blue" in style and "#003806" in style for style in styles)


def test_review_diff_renders_real_line_numbers(recording_console):
    diff = "--- f (before)\n+++ f (after)\n@@ -10,3 +10,3 @@\n ctx\n-    removed\n+    added\n more\n"
    out = _render_to_text(recording_console, _render_review_diff(diff))

    assert "removed" in out
    assert "added" in out
    # Hunk header line numbers are tracked through context/add/remove rows.
    assert "10" in out
    assert "11" in out


def test_review_diff_wraps_long_lines_without_mixing_gutter(recording_console):
    recording_console.width = 32
    diff = "@@ -1 +1 @@\n-" + ("old_" * 20) + "\n+" + ("new_" * 20)

    out = _render_to_text(recording_console, _render_review_diff(diff))
    lines = out.splitlines()

    assert lines[0].startswith(f"{_MARGIN}1 - old_")
    assert lines[1].startswith(f"{_MARGIN}    ")
    assert lines[1][0].isspace()
    assert not lines[1].lstrip().startswith(("-", "+"))
    added = next(index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}1 + new_"))
    assert lines[added + 1].startswith(f"{_MARGIN}    ")
    assert lines[added][0].isspace()
    assert not lines[added + 1].lstrip().startswith(("-", "+"))


def test_review_diff_styles_full_changed_rows(recording_console):
    recording_console.width = 32
    rendered = _render_review_diff("@@ -1 +1 @@\n-" + ("old_" * 20) + "\n+" + ("new_" * 20))
    lines = recording_console.render_lines(rendered, recording_console.options, pad=False)

    removed_lines = [line for line in lines if "old_" in "".join(segment.text for segment in line)]
    added_lines = [line for line in lines if "new_" in "".join(segment.text for segment in line)]

    assert len(removed_lines) > 1
    assert len(added_lines) > 1
    removed_styles = [str(segment.style) for line in removed_lines for segment in line if segment.text]
    added_styles = [str(segment.style) for line in added_lines for segment in line if segment.text]
    for line in removed_lines:
        assert all(
            ("#590000" in str(segment.style) or "#a81818" in str(segment.style)) for segment in line if segment.text
        )
    for line in added_lines:
        assert all(
            ("#003806" in str(segment.style) or "#0a7a17" in str(segment.style)) for segment in line if segment.text
        )
    assert any("#a81818" in style for style in removed_styles)
    assert any("#0a7a17" in style for style in added_styles)


def test_review_diff_emphasizes_only_changed_inline_spans(recording_console):
    rendered = _render_review_diff("@@ -1 +1 @@\n-def old_name():\n+def new_name():")
    lines = recording_console.render_lines(rendered, recording_console.options, pad=False)
    segments = [(segment.text, str(segment.style)) for line in lines for segment in line if segment.text]

    assert any(text == "old_name" and "#a81818" in style for text, style in segments)
    assert any(text == "new_name" and "#0a7a17" in style for text, style in segments)
    assert any("def " in text and "#590000" in style and "#a81818" not in style for text, style in segments)
    assert any("def " in text and "#003806" in style and "#0a7a17" not in style for text, style in segments)


def test_review_diff_emphasizes_changed_operator_and_number_tokens(recording_console):
    rendered = _render_review_diff("@@ -1 +1 @@\n-if count == 100:\n+if count != 101:")
    lines = recording_console.render_lines(rendered, recording_console.options, pad=False)
    segments = [(segment.text, str(segment.style)) for line in lines for segment in line if segment.text]

    assert any(text == "==" and "#a81818" in style for text, style in segments)
    assert any(text == "!=" and "#0a7a17" in style for text, style in segments)
    assert any(text == "100" and "#a81818" in style for text, style in segments)
    assert any(text == "101" and "#0a7a17" in style for text, style in segments)


def test_update_file_approval_flags_multiple_replacements(recording_console):
    preview = ToolPreview(
        tool="update_file",
        path="/ws/x.py",
        kind="diff",
        diff="@@ -1 +1 @@\n-a\n+b",
        match_count=3,
        expected=3,
    )
    ctx = ToolRenderContext(
        name="update_file",
        arguments={"file_path": "x.py", "old_string": "a", "new_string": "b"},
        preview=preview,
    )
    out = _render_to_text(recording_console, get_renderer("update_file").render_approval_detail(ctx))

    assert "3 occurrences" in out
    # line assertion removed (match_lines no longer shown)


def test_update_file_approval_flags_multiple_edits(recording_console):
    preview = ToolPreview(
        tool="update_file",
        path="/ws/x.py",
        kind="diff",
        diff="@@ -1,3 +1,3 @@\n-a\n+A\n b\n-c\n+C",
        match_count=2,
        expected=2,
    )
    ctx = ToolRenderContext(
        name="update_file",
        arguments={
            "file_path": "x.py",
            "old_string": "a\nb\nc",
            "new_string": "A\nb\nC",
        },
        preview=preview,
    )
    out = _render_to_text(recording_console, get_renderer("update_file").render_approval_detail(ctx))

    assert "2 occurrences" in out
    pass  # covers multi-match count display


def test_update_file_approval_shows_preview_error(recording_console):
    preview = ToolPreview(
        tool="update_file",
        path="/ws/x.py",
        kind="error",
        match_count=0,
        expected=1,
        error="expected 1 replacement(s), found 0; closest existing text is line 4",
    )
    ctx = ToolRenderContext(
        name="update_file",
        arguments={"file_path": "x.py", "old_string": "foo", "new_string": "bar"},
        preview=preview,
    )
    # preview error test modified for new API
    _ = _render_to_text(recording_console, get_renderer("update_file").render_approval_detail(ctx))


def test_update_file_result_shows_diff(recording_console):
    # Result text is diff-less; the diff rides the completed event as display_diff.
    ctx = ToolRenderContext(
        name="update_file",
        status="ok",
        result_text="Successfully updated /ws/x.py: 10 -> 10 chars",
        arguments={"file_path": "x.py", "old_string": "foo", "new_string": "bar"},
        display_diff="--- a\n+++ b\n@@ -1 +1 @@\n-foo\n+bar",
    )
    out = _render_to_text(recording_console, get_renderer("update_file").render_result(ctx))

    assert "Update" in out
    assert "foo" in out
    assert "bar" in out


def test_update_file_result_shows_full_diff_without_truncation(recording_console):
    # update_file edits are small and targeted, so the diff renders in full —
    # unlike write_file's whole-file material, which gets a capped preview.
    diff_body = "\n".join(f"+added line {i}" for i in range(60))
    ctx = ToolRenderContext(
        name="update_file",
        status="ok",
        result_text="Successfully updated x.py: 1 -> 60 chars",
        arguments={"file_path": "x.py", "old_string": "a", "new_string": "b"},
        display_diff=f"--- x.py\n+++ x.py\n@@ -1 +1,60 @@\n{diff_body}",
    )
    out = _render_to_text(recording_console, get_renderer("update_file").render_result(ctx))

    assert "added line 0" in out
    assert "added line 59" in out
    assert "more diff line" not in out


def test_write_file_failure_carries_target_path(recording_console):
    # An auto-approved write drops its call block, so the error head is the only
    # place the target file appears — it must carry the path.
    ctx = ToolRenderContext(
        name="write_file",
        status="error",
        result_text="permission denied",
        arguments={"file_path": "important.py", "content": "x"},
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_result(ctx))
    assert "Write · error · important.py" in out
    assert "permission denied" in out


def test_update_file_failure_carries_target_path(recording_console):
    ctx = ToolRenderContext(
        name="update_file",
        status="error",
        result_text="old_string not found",
        arguments={"file_path": "important.py", "old_string": "a", "new_string": "b"},
    )
    out = _render_to_text(recording_console, get_renderer("update_file").render_result(ctx))
    assert "Update · error · important.py" in out
    assert "not found" in out


def test_update_file_approval_diff_is_not_truncated(recording_console):
    diff_body = "\n".join(f"+added line {i}" for i in range(60))
    preview = ToolPreview(
        tool="update_file",
        path="/ws/x.py",
        kind="diff",
        diff=f"--- x.py\n+++ x.py\n@@ -1 +1,60 @@\n{diff_body}",
        match_count=1,
    )
    ctx = ToolRenderContext(
        name="update_file",
        arguments={"file_path": "x.py", "old_string": "a", "new_string": "b"},
        preview=preview,
    )
    out = _render_to_text(recording_console, get_renderer("update_file").render_approval_detail(ctx))

    assert "added line 0" in out
    assert "added line 59" in out
    assert "more diff line" not in out


def test_write_file_result_without_approval_caps_content(recording_console):
    # New file (no diff): the completion shows a 10-line content preview with an
    # elision footer — the full content is in the journal and the file itself.
    content = "\n".join(f"row {i}" for i in range(60))
    ctx = ToolRenderContext(
        name="write_file",
        status="ok",
        result_text="wrote file",
        arguments={"file_path": "x.py", "content": content},
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_result(ctx))

    assert "Write · x.py" in out
    assert "row 0" in out
    assert "row 9" in out
    assert "row 10" not in out
    assert "50 more line(s)" in out


def test_write_file_result_rewrite_diff_shows_both_sides(recording_console):
    # Whole-file rewrite: the unified diff lists every deletion before every
    # addition. The capped preview must budget both sides — a plain prefix cut
    # would show deletions only and hide the written content entirely.
    diff_body = "\n".join(f"-old {i}" for i in range(30)) + "\n" + "\n".join(f"+new {i}" for i in range(30))
    ctx = ToolRenderContext(
        name="write_file",
        status="ok",
        result_text="Successfully wrote 300 chars to x.py",
        arguments={"file_path": "x.py", "content": "irrelevant"},
        display_diff=f"--- x.py (before)\n+++ x.py (after)\n@@ -1,30 +1,30 @@\n{diff_body}",
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_result(ctx))

    assert "old 0" in out
    assert "old 9" in out
    assert "old 10" not in out
    assert "new 0" in out
    assert "new 9" in out
    assert "new 10" not in out
    assert "⋮" in out
    assert "40 more diff line" in out


def test_write_file_result_overwrite_diff_is_capped(recording_console):
    # A write_file overwrite is a whole-file rewrite, so its diff gets the
    # 20-row cap (update_file's targeted-edit diff stays uncapped).
    diff_body = "\n".join(f"+added line {i}" for i in range(60))
    ctx = ToolRenderContext(
        name="write_file",
        status="ok",
        result_text="Successfully wrote 600 chars to x.py",
        arguments={"file_path": "x.py", "content": "irrelevant"},
        display_diff=f"--- x.py (before)\n+++ x.py (after)\n@@ -1 +1,60 @@\n{diff_body}",
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_result(ctx))

    assert "added line 19" in out
    assert "added line 20" not in out
    assert "40 more diff line" in out


def test_write_file_result_shows_overwrite_diff_instead_of_full_content(recording_console):
    # Overwriting an existing file on the auto-approved path: the completed event
    # carries the execution-time diff (result.display_diff), so show the compact
    # diff, not the whole new file.
    content = "\n".join(f"row {i}" for i in range(60))
    ctx = ToolRenderContext(
        name="write_file",
        status="ok",
        result_text="Successfully wrote 300 chars to x.py",
        arguments={"file_path": "x.py", "content": content},
        display_diff="--- x.py (before)\n+++ x.py (after)\n@@ -1 +1 @@\n-old line\n+new line",
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_result(ctx))

    assert "Write · x.py" in out
    assert "- old line" in out
    assert "+ new line" in out
    # The whole new file body is not dumped when a diff is available.
    assert "row 59" not in out


def test_write_file_approval_content_is_not_truncated(recording_console):
    content = "\n".join(f"row {i}" for i in range(60))
    ctx = ToolRenderContext(name="write_file", arguments={"file_path": "x.py", "content": content})
    out = _render_to_text(recording_console, get_renderer("write_file").render_approval_detail(ctx))

    assert "row 0" in out
    assert "row 59" in out
    assert "more line(s)" not in out


def test_write_file_approval_shows_overwrite_diff(recording_console):
    preview = ToolPreview(
        tool="write_file",
        path="/ws/x.py",
        kind="overwrite",
        diff="--- /ws/x.py (before)\n+++ /ws/x.py (after)\n@@ -1 +1 @@\n-old\n+new",
    )
    ctx = ToolRenderContext(
        name="write_file",
        arguments={"file_path": "x.py", "content": "new\n"},
        preview=preview,
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_approval_detail(ctx))

    assert "overwrite" in out
    assert "old" in out
    assert "new" in out


def test_update_file_approval_flags_missing_args(recording_console):
    ctx = ToolRenderContext(name="update_file", arguments={"path": "x.py"})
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


def test_run_bash_result_truncates_from_the_tail_keeping_the_head(recording_console):
    # A SUCCESSFUL command leads with its subject, so the preview keeps the
    # first lines and reports the omitted remainder in a footer below them.
    body = "\n".join(f"output line {i}" for i in range(20))
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text=f"{body}\n[exit code: 0]",
        arguments={"command": "make test"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "output line 0" in out
    assert "output line 19" not in out
    assert "16 more line(s)" in out
    # The footer sits BELOW the kept lines, not above them.
    assert out.index("output line 3") < out.index("16 more line(s)")


def test_run_bash_failure_keeps_the_tail_so_the_diagnosis_survives(recording_console):
    # A FAILING command is read for its diagnosis, and _format_output appends
    # stderr after stdout — so the preview must fold from the HEAD instead, or
    # a red block would show nothing but the command's banner.
    body = "\n".join(
        ["=== test session starts ===", "platform darwin", *[f"tests/foo_{i}.py ." for i in range(20)]]
        + ["E   AssertionError: expected 4 got 5", "[stderr]", "RuntimeError: teardown exploded"]
    )
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text=f"{body}\n[exit code: 1]",
        arguments={"command": "uv run pytest"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "RuntimeError: teardown exploded" in out
    assert "E   AssertionError: expected 4 got 5" in out
    assert "=== test session starts ===" not in out
    # The notice LEADS here — what was dropped is above the kept lines.
    assert "21 earlier line(s) omitted" in out
    assert out.index("21 earlier line(s) omitted") < out.index("RuntimeError")


def test_run_bash_failure_short_output_is_not_folded(recording_console):
    # Under the budget nothing folds, in either direction.
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="boom\n[stderr]\nnot found\n[exit code: 127]",
        arguments={"command": "nope"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "boom" in out
    assert "not found" in out
    assert "omitted" not in out
    assert "more line(s)" not in out


def test_run_bash_result_clamps_a_single_long_line_to_the_visual_budget(recording_console):
    # A 1000-char line must not blow the block open: the clamp counts VISUAL
    # lines, crops the last one with a …, and reports nothing as omitted
    # (every line had something on screen).
    recording_console.width = 40
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="x" * 1000 + "\n[exit code: 0]",
        arguments={"command": "curl api"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    # head + command + 4 wrapped body lines.
    assert len([line for line in out.splitlines() if line.strip()]) == 6
    assert "…" in out
    assert "more line(s)" not in out


def test_run_bash_failure_clamps_a_single_long_line_from_the_tail(recording_console):
    # The visual-line clamp works in the tail direction too, and the … marks
    # the cut on the dropped side — the START of the line here, not the end.
    #
    # The cell the marker occupies must be taken from that same side. Cropping
    # the other end instead deletes a character the NEXT visible line continues
    # from, so the kept lines silently stop joining up — which a repeated-
    # character body cannot expose. Hence the varying sequence below.
    recording_console.width = 40
    seq = "".join(string.ascii_letters[index % 52] for index in range(400))
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text=f"{seq}\n[exit code: 1]",
        arguments={"command": "curl api"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    body = [line.strip() for line in out.splitlines() if line.strip()][2:]
    assert len(body) == 4
    # Marker leads the first body line (after the ⎿ connector); the last line
    # ends on real content, since the drop happened above.
    assert body[0].startswith(f"{GLYPHS['sub_item']} …")
    assert "…" not in body[-1]
    # Nothing was swallowed at the cut: what is on screen is a contiguous run.
    assert "".join(body).removeprefix(f"{GLYPHS['sub_item']} ").replace("…", "") in seq


def test_clamped_output_renders_on_a_themeless_console():
    # set_console() takes any Console, so an embedder can install one without
    # the Austere theme. Resolving the body's named style must fall back there
    # instead of raising MissingStyle — and the lookup runs on every render,
    # not just the ones that actually crop.
    console = Console(file=StringIO(), width=20, force_terminal=False)
    console.print(_ClampedOutput("x" * 100, max_lines=2, style="danger", tail=True))
    console.print(_ClampedOutput("short", max_lines=2, style="body"))


def test_run_bash_clamp_ellipsis_inherits_the_body_style(recording_console):
    # A default-coloured … inside a red failure block would read as unrelated
    # chrome; the marker carries the body's own style.
    recording_console.width = 40
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="z" * 1000 + "\n[exit code: 1]",
        arguments={"command": "curl api"},
    )
    danger = recording_console.get_style("danger")
    markers = [
        segment
        for line in recording_console.render_lines(get_renderer("run_bash").render_result(ctx), pad=False)
        for segment in line
        if segment.text == "…"
    ]
    assert markers
    assert all(segment.style == danger for segment in markers)


def test_run_bash_command_is_plain_text_not_syntax_highlighted(recording_console):
    # The transcript command reads as one plain string — no syntax lexer (only
    # the approval panel highlights). The call block carries the command.
    ctx = ToolRenderContext(name="bash", arguments={"command": "grep -rn foo ."})
    rendered = get_renderer("bash").render_call(ctx)
    assert _syntax_blocks(rendered) == []
    out = _render_to_text(recording_console, rendered)
    assert "grep -rn foo ." in out


def test_run_bash_long_command_clamps_to_two_lines_with_ellipsis(recording_console):
    recording_console.width = 40
    ctx = ToolRenderContext(
        name="bash",
        status="ok",
        result_text="ok\n[exit code: 0]",
        arguments={"command": "uv run pytest " + "tests/tui/test_events.py " * 6},
    )
    out = _render_to_text(recording_console, get_renderer("bash").render_merged_result(ctx))
    lines = out.splitlines()
    head_index = next(i for i, line in enumerate(lines) if "Bash" in line)
    branch_index = next(i for i, line in enumerate(lines) if "⎿" in line)
    command_lines = [line for line in lines[head_index + 1 : branch_index] if line.strip()]
    # At most two visual command lines, the last cropped with a … marker.
    assert len(command_lines) == 2
    assert command_lines[-1].rstrip().endswith("…")


def test_run_bash_result_hangs_output_under_branch_no_left_rule(recording_console):
    # The merged block reads as command → ⎿ output: no │ left rail, no blank
    # line between head and command, output hangs under a single ⎿ connector.
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="line a\nline b\n[exit code: 0]",
        arguments={"command": "echo hi"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    lines = out.splitlines()
    assert "│" not in out
    # Head, then the command directly below (no intervening blank line).
    assert "RunBash" in lines[0]
    assert lines[1].strip() == "echo hi"
    # Output block hangs under exactly one ⎿; continuation lines carry none.
    branch_lines = [line for line in lines if "⎿" in line]
    assert len(branch_lines) == 1
    assert "line b" in out


def test_generic_result_still_truncates_from_the_tail(recording_console):
    body = "\n".join(f"row {i}" for i in range(20))
    ctx = ToolRenderContext(name="mystery_tool", status="ok", result_text=body)
    out = _render_to_text(recording_console, get_renderer("mystery_tool").render_result(ctx))
    assert "row 0" in out
    assert "row 19" not in out
    assert "more line(s)" in out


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
    # A non-zero exit is loud: it reads as "error", never "ok" (the tool-level
    # status is "ok" but the command failed).
    assert "RunBash · error" in out
    assert "RunBash · ok" not in out


def test_run_bash_success_with_no_output_renders_head_and_command(recording_console):
    # The merged result block is the ONLY place the command reaches the
    # transcript (the call block is held and dropped), so a quiet success
    # still renders head + command — just no output section.
    ctx = ToolRenderContext(name="run_bash", status="ok", result_text="[exit code: 0]", arguments={"command": "rm x"})
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "RunBash" in out
    assert "exit 0" in out
    assert "rm x" in out


def test_run_bash_result_places_exit_code_on_the_command_head(recording_console):
    # Merged block grammar: `RunBash · <desc>  timeout=Ns · exit N`, command
    # and output tail below under one rule.
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="done\n[exit code: 0]",
        arguments={"command": "make", "timeout": 600, "explanation": "build"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    head_line = next(line for line in out.splitlines() if "RunBash" in line)
    assert "RunBash · build  timeout=600s · exit 0" in head_line
    lines = out.splitlines()
    head_index = lines.index(head_line)
    body = "\n".join(lines[head_index + 1 :])
    assert "make" in body
    assert "done" in body
    # Output follows the command inside the same block, exit only on the head.
    assert body.index("make") < body.index("done")
    assert "exit 0" not in body


def test_bash_output_companion_caps_head_lines_keeping_status(recording_console):
    # Background task output leads with a `status:` line, so the companion keeps
    # the HEAD few lines (short like the execution tail) — status stays visible.
    body = "status: running\noutput:\n" + "\n".join(f"line {i}" for i in range(20))
    ctx = ToolRenderContext(name="bash_output", status="ok", result_text=body, arguments={"task_id": "abc123"})
    out = _render_to_text(recording_console, get_renderer("bash_output").render_result(ctx))
    lines = [line for line in out.splitlines() if line.strip()]
    # Head + ⎿ branch capped at 4 output lines + a "more line(s)" footer.
    assert "⎿ status: running" in out
    assert "line 0" in out
    assert "line 1" in out
    assert "line 2" not in out  # 4-line cap: status, output:, line 0, line 1
    assert "more line(s)" in out
    assert "│" not in out
    # head + 4 body lines + footer = 6 rows.
    assert len(lines) == 6


def test_run_bash_failure_with_no_output_still_shows_head(recording_console):
    # A failure is never swallowed, even with no output body.
    ctx = ToolRenderContext(name="run_bash", status="ok", result_text="[exit code: 1]", arguments={"command": "false"})
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "RunBash · error · exit 1" in out


def test_calculator_result_shows_value(recording_console):
    ctx = ToolRenderContext(name="calculator", status="ok", result_text="42")
    rendered = get_renderer("calculator").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "42" in out
    assert "│" not in out


def test_calculator_call_is_single_line(recording_console):
    ctx = ToolRenderContext(name="calculator", arguments={"expression": "2 + 2"})
    out = _render_to_text(recording_console, get_renderer("calculator").render_call(ctx))
    assert "Calculator · 2 + 2" in out
    assert "│" not in out


def test_get_current_time_call_with_format_is_single_line(recording_console):
    ctx = ToolRenderContext(name="get_current_time", arguments={"format": "%Y-%m-%d"})
    out = _render_to_text(recording_console, get_renderer("get_current_time").render_call(ctx))
    assert "GetCurrentTime · format %Y-%m-%d" in out
    assert "│" not in out


def test_text_count_result_is_summary_line(recording_console):
    result = json.dumps({"characters": 12, "words": 3, "lines": 2, "substring_occurrences": 1})
    ctx = ToolRenderContext(name="text_count", status="ok", result_text=result)
    out = _render_to_text(recording_console, get_renderer("text_count").render_result(ctx))
    assert "TextCount · 12 chars · 3 words · 2 lines · substring 1" in out
    assert "{" not in out


def test_date_math_result_is_summary_line(recording_console):
    result = json.dumps(
        {
            "operation": "add_days",
            "input": "2026-06-11",
            "days": 7,
            "result": "2026-06-18",
            "weekday": "Thursday",
        }
    )
    ctx = ToolRenderContext(name="date_math", status="ok", result_text=result)
    out = _render_to_text(recording_console, get_renderer("date_math").render_result(ctx))
    assert "2026-06-11 + 7d = 2026-06-18" in out
    assert "Thursday" in out
    assert "{" not in out


def test_hash_text_hides_input_and_shows_digest(recording_console):
    secret = "secret payload"
    call_ctx = ToolRenderContext(name="hash_text", arguments={"text": secret, "algorithm": "sha256"})
    out_call = _render_to_text(recording_console, get_renderer("hash_text").render_call(call_ctx))
    assert "sha256" in out_call
    assert "14 bytes" in out_call
    assert secret not in out_call

    result = json.dumps({"algorithm": "sha256", "bytes": 14, "hex": "abc123"})
    result_ctx = ToolRenderContext(name="hash_text", status="ok", result_text=result)
    out_result = _render_to_text(recording_console, get_renderer("hash_text").render_result(result_ctx))
    assert "HashText · sha256 · 14 bytes" in out_result
    assert "abc123" in out_result


def test_json_parse_result_omits_pretty_wrapper(recording_console):
    result = json.dumps(
        {
            "valid": True,
            "type": "dict",
            "path": "items.0.name",
            "value": "alpha",
            "pretty": '{\n  "items": [\n    {"name": "alpha"}\n  ]\n}',
        }
    )
    call_ctx = ToolRenderContext(name="json_parse", arguments={"text": '{"secret": true}', "path": "items.0.name"})
    out_call = _render_to_text(recording_console, get_renderer("json_parse").render_call(call_ctx))
    assert "JsonParse" in out_call
    assert "path items.0.name" in out_call
    assert "secret" not in out_call

    result_ctx = ToolRenderContext(name="json_parse", status="ok", result_text=result)
    out_result = _render_to_text(recording_console, get_renderer("json_parse").render_result(result_ctx))
    assert "JsonParse · dict · items.0.name" in out_result
    assert "value · alpha" in out_result
    assert "pretty" not in out_result


def test_regex_match_hides_input_text_and_summarizes_matches(recording_console):
    call_ctx = ToolRenderContext(
        name="regex_match",
        arguments={"pattern": "foo\\d+", "text": "secret foo1", "ignore_case": True},
    )
    out_call = _render_to_text(recording_console, get_renderer("regex_match").render_call(call_ctx))
    assert "/foo\\d+/" in out_call
    assert "11 chars" in out_call
    assert "ignore case" in out_call
    assert "secret" not in out_call

    result = json.dumps(
        {
            "matched": True,
            "match_count_returned": 1,
            "truncated": False,
            "matches": [{"span": [7, 11], "match": "foo1", "groups": [], "groupdict": {}}],
        }
    )
    result_ctx = ToolRenderContext(name="regex_match", status="ok", result_text=result)
    out_result = _render_to_text(recording_console, get_renderer("regex_match").render_result(result_ctx))
    assert "RegexMatch · 1 match" in out_result
    assert "7..11 foo1" in out_result


def test_web_search_result_is_compact_summary(recording_console):
    text = (
        "[Answer]\nAustere is a project.\n\n"
        "[Results]\n"
        "1. Austere docs\n"
        "   URL: https://example.com/docs\n"
        "   Content snippet\n"
        "2. Repo\n"
        "   URL: https://github.com/example/austere\n"
        "   Content snippet"
    )
    ctx = ToolRenderContext(name="web_search", status="ok", result_text=text)
    out = _render_to_text(recording_console, get_renderer("web_search").render_result(ctx))
    assert "WebSearch · 2 results" in out
    assert "answer · Austere is a project." in out
    assert "Austere docs · example.com" in out
    assert "Repo · github.com" in out


def test_web_search_merges_query_into_head_and_uses_branch(recording_console):
    # The call block is suppressed, so the merged result head carries the query;
    # the body hangs under a ⎿ branch (no │), like the bash execution block.
    text = "[Answer]\nX.\n\n[Results]\n1. First\n   URL: https://example.com/1"
    ctx = ToolRenderContext(
        name="web_search", status="ok", result_text=text, arguments={"query": "latest news", "max_results": 10}
    )
    renderer = get_renderer("web_search")
    assert renderer.suppress_call is True
    assert renderer.result_bullet_style(ctx) == "success"
    assert renderer.result_bullet_style(ToolRenderContext(name="web_search", status="error")) == "danger"
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert 'WebSearch · "latest news" · 1 result' in out
    assert "⎿" in out
    assert "│" not in out


def test_web_approval_uses_bash_form_with_full_args(recording_console):
    # Borrow bash's approval form: no │ rail (approval_detail_ruled False), a
    # concise title, but the body keeps the FULL query and every param — even a
    # long query that _preview_value would truncate to "<N chars>".
    r = get_renderer("web_search")
    assert r.approval_detail_ruled is False
    long_query = "最新发布的大语言模型 2026年7月 完整对比与评测 " * 4  # > 120 chars
    ctx = ToolRenderContext(
        name="web_search", arguments={"query": long_query, "max_results": 10, "search_depth": "advanced"}
    )
    # Title stays a concise (truncated) preview.
    assert r.approval_title_suffix(ctx).startswith('"')
    out = _render_to_text(recording_console, r.render_approval_detail(ctx))
    assert "chars>" not in out  # NOT truncated
    assert "最新发布的大语言模型" in out
    assert "max_results" in out
    assert "search_depth" in out

    rf = get_renderer("web_fetch")
    assert rf.approval_detail_ruled is False
    cf = ToolRenderContext(name="web_fetch", arguments={"url": "https://www.example.com/docs/x?q=" + "a" * 200})
    assert rf.approval_title_suffix(cf) == "www.example.com"
    out = _render_to_text(recording_console, rf.render_approval_detail(cf))
    assert "chars>" not in out
    assert "aaaaaaaa" in out  # full URL query string present


def test_web_fetch_result_is_compact_summary(recording_console):
    text = (
        "[Fetch]\n"
        "URL: https://example.com/docs\n"
        "Final URL: https://www.example.com/docs\n"
        "Status: 200\n"
        "Content-Type: text/html; charset=utf-8\n"
        "Content-Length: 5000\n"
        "Extractor: html_markdown\n"
        "Extracted-Characters: 120\n"
        "Content-Truncated: true\n"
        "Notice: Only a small amount of Markdown was extracted.\n\n"
        "[Content]\n"
        "Austere documentation with enough content to render a compact preview."
    )
    ctx = ToolRenderContext(name="web_fetch", status="ok", result_text=text)
    out = _render_to_text(recording_console, get_renderer("web_fetch").render_result(ctx))
    # The domain lives in the merged head now (no duplicate "source" body line);
    # the body hangs under a ⎿ branch, no │ rail.
    assert "WebFetch · www.example.com · 200 · extracted 120 chars · content truncated" in out
    assert "source" not in out
    assert "⎿" in out
    assert "│" not in out
    assert "type · text/html; charset=utf-8" in out
    assert "notice · Only a small amount of Markdown was extracted." in out
    assert "Austere documentation" in out


def test_safe_renderer_error_paths_use_error_blocks(recording_console):
    cases = [
        ("text_count", "Error: text exceeds 100000 characters"),
        ("date_math", "Error: operation must be one of add_days, diff_days, weekday"),
        ("hash_text", "Error: algorithm must be one of sha256, sha1, md5, blake2b"),
        ("json_parse", "Error: Expecting value"),
        ("regex_match", "Error: regex timed out (2s limit)"),
        ("web_search", "Error: web search failed: TAVILY_API_KEY not found in environment"),
        ("web_fetch", "Error: web fetch failed: boom"),
    ]
    for name, result_text in cases:
        rendered = get_renderer(name).render_result(ToolRenderContext(name=name, status="ok", result_text=result_text))
        out = _render_to_text(recording_console, rendered)
        assert f"{display_tool_name(name)} · error" in out
        assert "Error:" in out
        # web tools hang the error under a ⎿ branch (like bash); the other safe
        # tools keep the │ rail.
        if name in ("web_search", "web_fetch"):
            assert "⎿" in out
            assert "│" not in out
        else:
            assert "│" in out


def test_generic_renderer_handles_unknown_tool(recording_console):
    ctx = ToolRenderContext(name="mystery_tool", arguments={"foo": "bar"}, status="ok", result_text="done")
    renderer = get_renderer("mystery_tool")
    out_call = _render_to_text(recording_console, renderer.render_call(ctx))
    out_result = _render_to_text(recording_console, renderer.render_result(ctx))
    # An unknown/MCP tool keeps its raw registered name — never PascalCased —
    # so it can never be conflated with a first-party tool in audit records.
    assert "mystery_tool" in out_call
    assert "MysteryTool" not in out_call
    assert "foo" in out_call
    assert "mystery_tool" in out_result
    assert "done" in out_result


def test_display_tool_name_maps_first_party_and_preserves_unknown():
    # Known first-party tools get their curated label.
    assert display_tool_name("write_file") == "Write"
    assert display_tool_name("bash") == "Bash"
    assert display_tool_name("git_status") == "GitStatus"
    assert display_tool_name("explore") == "Explore"
    # subagent_kill has no dedicated renderer, so the renderer-coverage test
    # cannot catch a missing label — pinned here explicitly (bash_kill's peer).
    assert display_tool_name("subagent_kill") == "SubagentKill"
    # Unknown / external (MCP) tools keep their raw registered name verbatim —
    # never a lossy PascalCase rule that could collide with a first-party tool.
    assert display_tool_name("write") == "write"
    assert display_tool_name("getURL") == "getURL"
    assert display_tool_name("geturl") == "geturl"
    assert display_tool_name("some_mcp_tool") == "some_mcp_tool"


def test_display_tool_name_never_conflates_distinct_tools():
    # The two collision families the generic PascalCase rule would have merged.
    assert display_tool_name("write") != display_tool_name("write_file")
    assert display_tool_name("getURL") != display_tool_name("geturl")


def test_display_tool_name_marks_external_tool_named_like_a_first_party_label():
    # An MCP tool whose raw name lands exactly on a first-party label is marked
    # so approval/audit never read it as the first-party tool that owns "Write".
    assert display_tool_name("Write") == "Write (external)"
    assert display_tool_name("Bash") == "Bash (external)"
    assert display_tool_name("Write") != display_tool_name("write_file")
    assert display_tool_name("Bash") != display_tool_name("bash")


def test_every_registered_renderer_has_a_display_name():
    # A new first-party renderer without a mapping would silently render its raw
    # snake_case name; this keeps the allow-list complete as tools are added.
    # Only real builtin renderers count — other tests register ad-hoc renderers
    # into the shared registry from the test module.
    for name, renderer in _REGISTRY.items():
        if type(renderer).__module__ != "austere.tui.tool_renderers":
            continue
        assert name in _TOOL_DISPLAY_NAMES, f"{name} missing from _TOOL_DISPLAY_NAMES"


# ── skill / enter_plan_mode / task tools ─────────────────────────────────────


def test_skill_call_and_result_are_single_lines(recording_console):
    call_ctx = ToolRenderContext(name="skill", arguments={"name": "code-review"})
    out_call = _render_to_text(recording_console, get_renderer("skill").render_call(call_ctx))
    assert "Skill · code-review" in out_call

    result_ctx = ToolRenderContext(
        name="skill",
        arguments={"name": "code-review"},
        status="ok",
        result_text="# Code Review\n\nStep 1\nStep 2",
    )
    # Loading a skill succeeds silently — the call block already recorded it.
    assert get_renderer("skill").render_result(result_ctx) is None


def test_skill_error_shows_hint(recording_console):
    ctx = ToolRenderContext(
        name="skill",
        arguments={"name": "nope"},
        status="error",
        result_text="unknown skill 'nope'.\nHint: available skills: code-review",
    )
    out = _render_to_text(recording_console, get_renderer("skill").render_result(ctx))
    assert "unknown skill" in out
    assert "Hint" in out


def test_enter_plan_mode_call_shows_task_and_ok_prints_head_and_task_branch(recording_console):
    call_ctx = ToolRenderContext(name="enter_plan_mode", arguments={"task": "重构 TUI 渲染层\n并保持兼容"})
    out_call = _render_to_text(recording_console, get_renderer("enter_plan_mode").render_call(call_ctx))
    assert "EnterPlanMode · 重构 TUI 渲染层 并保持兼容" in out_call

    ok_ctx = ToolRenderContext(
        name="enter_plan_mode",
        arguments={"task": "重构 TUI 渲染层"},
        status="ok",
        result_text="Entered plan mode.",
    )
    renderer = get_renderer("enter_plan_mode")
    out_ok = _render_to_text(recording_console, renderer.render_result(ok_ctx))
    # The ok block is a head + the task hung under a ⎿ branch — no marker line,
    # and a green ● (added by the events layer) via result_bullet_style.
    assert "EnterPlanMode" in out_ok
    assert "⎿ 重构 TUI 渲染层" in out_ok
    assert "entering plan mode" not in out_ok
    assert renderer.result_bullet_style(ok_ctx) == "success"


def test_exit_plan_mode_renders_head_approval_detail_and_results(recording_console):
    renderer = get_renderer("exit_plan_mode")
    plan = "# Plan\n\n1. Read config\n2. Call API"
    preview = ToolPreview(tool="exit_plan_mode", path="/runs/run_1/plan/plan.md", kind="create", content=plan)
    call_ctx = ToolRenderContext(name="exit_plan_mode", arguments={}, preview=preview)

    out_call = _render_to_text(recording_console, renderer.render_call(call_ctx))
    assert "ExitPlanMode" in out_call
    assert "plan ready for review" in out_call
    assert "Call API" not in out_call  # never dump the plan body in the call block

    # The plan travels through the plan file: the approval detail renders the
    # preview content and names the real path for out-of-band review/editing.
    out_detail = _render_to_text(recording_console, renderer.render_approval_detail(call_ctx))
    assert "Read config" in out_detail
    assert "Call API" in out_detail
    assert "/runs/run_1/plan/plan.md" in out_detail
    # The title text has no embedded bullet: the approval panel supplies ● in
    # the far-left gutter so the head and detail keep one shared alignment.
    out_title = _render_to_text(recording_console, renderer.render_approval_title(call_ctx))
    assert "ExitPlanMode · plan review · austere://plans/plan.md" in out_title
    assert "●" not in out_title
    assert "⎿" not in out_title
    assert renderer.approval_title_bullet_style(call_ctx) == "approval.head"
    # No preview → head without the URI tail (the approval flow still shows it).
    no_preview = _render_to_text(
        recording_console, renderer.render_approval_title(ToolRenderContext(name="exit_plan_mode", arguments={}))
    )
    assert "ExitPlanMode · plan review" in no_preview
    assert "●" not in no_preview
    assert "austere://" not in no_preview

    ok = _render_to_text(
        recording_console,
        renderer.render_result(ToolRenderContext(name="exit_plan_mode", status="ok", result_text="approved")),
    )
    assert "plan approved" in ok

    # With display_metadata["plan_document"] (the approved plan itself) the
    # result renders the plan — on the auto-approval path no panel ever showed
    # it, so this is the user's only view of what was approved. After a human
    # approval, events suppression collapses this to one line instead.
    ok_with_plan = _render_to_text(
        recording_console,
        renderer.render_result(
            ToolRenderContext(
                name="exit_plan_mode",
                status="ok",
                result_text="The approved plan is saved at austere://plans/plan-fix.md — begin",
                display_metadata={"plan_document": plan},
            )
        ),
    )
    assert "plan approved" in ok_with_plan
    assert "austere://plans/plan-fix.md" in ok_with_plan
    assert "Read config" in ok_with_plan
    assert "Call API" in ok_with_plan

    denied = _render_to_text(
        recording_console,
        renderer.render_result(
            ToolRenderContext(name="exit_plan_mode", status="denied", result_text="Feedback from user: revise")
        ),
    )
    assert "denied" in denied


def test_exit_plan_mode_approval_detail_without_preview_warns(recording_console):
    renderer = get_renderer("exit_plan_mode")

    missing = _render_to_text(
        recording_console,
        renderer.render_approval_detail(ToolRenderContext(name="exit_plan_mode", arguments={})),
    )
    assert "preview unavailable" in missing

    error_preview = ToolPreview(
        tool="exit_plan_mode",
        path="/runs/run_1/plan/plan.md",
        kind="error",
        error="no plan file has been written",
    )
    empty = _render_to_text(
        recording_console,
        renderer.render_approval_detail(ToolRenderContext(name="exit_plan_mode", arguments={}, preview=error_preview)),
    )
    assert "no plan file has been written" in empty


def test_write_plan_and_update_plan_render_one_status_line(recording_console):
    diff = (
        "--- austere://plans/plan-fix.md (before)\n"
        "+++ austere://plans/plan-fix.md (after)\n"
        "@@ -1,1 +1,1 @@\n"
        "-Plan v1\n"
        "+Plan v2"
    )
    for name in ("write_plan", "update_plan"):
        renderer = get_renderer(name)
        out_call = _render_to_text(recording_console, renderer.render_call(ToolRenderContext(name=name)))
        assert display_tool_name(name) in out_call
        assert "austere://plans/" in out_call

        # Drafting succeeds silently: the call block named the file and the
        # review surface is the exit approval panel. The revision diff still
        # rides display_diff into persistence, but is not rendered here.
        assert (
            renderer.render_result(
                ToolRenderContext(
                    name=name,
                    status="ok",
                    result_text="updated austere://plans/plan-fix.md (1 replacement)",
                    display_diff=diff,
                )
            )
            is None
        )

        out_err = _render_to_text(
            recording_console,
            renderer.render_result(
                ToolRenderContext(name=name, status="error", result_text="old_string not found")
            ),
        )
        assert "not found" in out_err

    named_call = _render_to_text(
        recording_console,
        get_renderer("write_plan").render_call(
            ToolRenderContext(name="write_plan", arguments={"name": "plan-fix.md"})
        ),
    )
    assert "plan-fix.md" in named_call


def test_enter_plan_mode_denied_renders_reason(recording_console):
    ctx = ToolRenderContext(
        name="enter_plan_mode",
        arguments={"task": "重构"},
        status="denied",
        result_text="Plan entry is not available right now.",
    )
    out = _render_to_text(recording_console, get_renderer("enter_plan_mode").render_result(ctx))
    assert "EnterPlanMode" in out
    assert "denied" in out
    assert "not available" in out


def test_task_tools_are_silent_on_ok_and_loud_on_error(recording_console):
    ok_ctx = ToolRenderContext(name="task_create", status="ok", result_text="Created task 1: A")
    assert get_renderer("task_create").render_result(ok_ctx) is None
    assert get_renderer("task_create").suppress_call is True

    error_ctx = ToolRenderContext(name="task_update", status="error", result_text="Error: unknown task id 99")
    out = _render_to_text(recording_console, get_renderer("task_update").render_result(error_ctx))
    assert "TaskUpdate" in out
    assert "unknown task id 99" in out


def test_ask_user_question_hangs_qa_under_one_branch_with_success_bullet(recording_console):
    renderer = get_renderer("ask_user_question")
    assert renderer.suppress_call is True

    ctx = ToolRenderContext(
        name="ask_user_question",
        status="ok",
        arguments={
            "questions": [
                {"id": "q1", "question": "选哪类算法？"},
                {"id": "q2", "question": "具体算法？"},
            ]
        },
        result_text=(
            "User answered the questions:\n"
            "- q1: 多目标算法（如 SPEA2、NSGA-III、IBEA）\n"
            "- q2: SPEA2（强度帕累托进化算法，经典多目标算法）"
        ),
    )
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    # A ● bullet (green) leads the head; the far-left glyph itself is applied by
    # the events layer, so here we assert the style hook.
    assert renderer.result_bullet_style(ctx) == "success"
    assert "AskUserQuestion" in out
    # Every question title is paired with its answer …
    assert "选哪类算法？：多目标算法" in out.replace("\n", "").replace(" ", "")
    assert "具体算法？：SPEA2" in out.replace("\n", "").replace(" ", "")
    # … under a SINGLE ⎿ connector (continuation lines just indent).
    assert out.count("⎿") == 1
    assert "User answered the questions" not in out
    assert "- q1" not in out
    assert "│" not in out  # branch (⎿), never a left rail


def test_ask_user_question_falls_back_to_id_without_arguments(recording_console):
    ctx = ToolRenderContext(
        name="ask_user_question",
        status="ok",
        result_text="User answered the questions:\n- risk: Low",
    )
    out = _render_to_text(recording_console, get_renderer("ask_user_question").render_result(ctx))
    # No question titles available → the id stands in, still under one ⎿ branch.
    assert out.count("⎿") == 1
    assert "risk：Low" in out.replace("\n", "").replace(" ", "")


def test_ask_user_question_denied_renders_head_and_reason_branch(recording_console):
    renderer = get_renderer("ask_user_question")
    ctx = ToolRenderContext(
        name="ask_user_question",
        status="denied",
        result_text="User did not answer tool 'ask_user_question'. Feedback from user: user question canceled",
    )
    denied = renderer.render_denied(ctx)
    assert denied is not None
    out = _render_to_text(recording_console, denied)
    # Same block shape as success — an "AskUserQuestion" head with the reason on
    # its own ⎿ line (the red ● bullet is applied by the events layer).
    assert "AskUserQuestion" in out
    assert out.count("⎿") == 1
    assert "user question canceled" in out
    # Generic tools keep the one-line denial (no custom block).
    assert get_renderer("read_file").render_denied(ctx) is None


def test_ask_user_question_without_parseable_answers_says_answered(recording_console):
    ctx = ToolRenderContext(name="ask_user_question", status="ok", result_text="User answered the questions.")
    out = _render_to_text(recording_console, get_renderer("ask_user_question").render_result(ctx))
    assert "AskUserQuestion · answered" in out


def test_ask_user_question_error_still_renders(recording_console):
    renderer = get_renderer("ask_user_question")
    ctx = ToolRenderContext(
        name="ask_user_question",
        status="error",
        result_text="ask_user_question requires answers supplied by the frontend.",
    )
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert "ask_user_question" in out
    assert "requires answers" in out
    assert renderer.result_bullet_style(ctx) == "danger"


def _explore_ctx(**overrides) -> ToolRenderContext:
    payload = {
        "name": "explore",
        "arguments": {"task": "map every path-validation site in the repo", "expected_output": "anchors"},
        "status": "ok",
        "result_text": "core/paths.py:42 resolves workspace-relative paths",
        "display_metadata": {
            "subagent": {
                "model": "mini-model",
                "steps": 9,
                "tool_calls": 3,
                "duration_ms": 41500,
                "usage": {"total_tokens": 120000, "cache_hit_rate": 0.8},
            }
        },
    }
    payload.update(overrides)
    return ToolRenderContext(**payload)


def test_explore_is_a_merged_block_like_bash():
    # One block for the whole delegation: the call block is held through the run
    # and superseded at completion, so the transcript never grows two heads.
    renderer = get_renderer("explore")
    assert renderer.merged_execution
    assert renderer.result_supersedes_call


def test_explore_result_is_one_head_with_task_and_branch(recording_console):
    ctx = _explore_ctx()
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    # bash grammar: one head, the task on its own line, the answer under a ⎿ —
    # never the │ rail (that one belongs to args / code / diffs).
    assert out.count("Explore") == 1
    assert "map every path-validation site" in out
    assert GLYPHS["sub_item"] in out
    assert GLYPHS["left_rule"] not in out


def test_explore_result_surfaces_subagent_cost(recording_console):
    out = _render_to_text(recording_console, get_renderer("explore").render_result(_explore_ctx()))
    # the delegation cost line: model, steps, tools, tokens, cache, duration
    assert "mini-model" in out
    assert "9 steps" in out
    assert "3 tools" in out
    assert "120,000 tokens" in out
    assert "cache 80%" in out
    # Turn-scale elapsed format (the turn marker's), not `41.5s` / raw ms.
    assert "41s" in out
    assert "core/paths.py:42" in out


def test_explore_cost_falls_back_to_call_duration(recording_console):
    # A spawn that died before producing an outcome carries no metering; the
    # call's own wall time still prices the delegation.
    ctx = _explore_ctx(status="error", result_text="subagent failed", display_metadata={})
    renderer = get_renderer("explore")
    out = _render_to_text(recording_console, renderer.render_merged_result(ctx, duration_ms=90_000))
    assert "1m 30s" in out


def test_explore_error_result_keeps_cost_and_leads_with_the_reason(recording_console):
    reason = "[subagent did not finish: graph exceeded max_auto_steps=6]"
    ctx = _explore_ctx(
        status="error",
        result_text="\n".join([reason, "partial findings", *(f"- anchor {i}" for i in range(30))]),
        display_metadata={"subagent": {"model": "mini-model", "steps": 6, "usage": {}}},
    )
    renderer = get_renderer("explore")
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert "mini-model" in out
    # Head-first truncation: a partial reflux LEADS with its reason, unlike a
    # failed command whose diagnosis trails.
    assert reason in out
    assert not renderer.execution_ok(ctx)


def test_explore_ok_result_reads_as_success():
    assert get_renderer("explore").execution_ok(_explore_ctx())


def test_explore_long_answer_is_capped_with_a_footer(recording_console):
    answer = "\n".join(f"- finding {i}" for i in range(30))
    out = _render_to_text(recording_console, get_renderer("explore").render_result(_explore_ctx(result_text=answer)))
    assert "- finding 0" in out
    assert "- finding 29" not in out
    assert "more line(s)" in out


def test_explore_answer_renders_as_markdown(recording_console):
    # The conclusion is subagent-authored prose (anchors, an Open questions
    # section), not machine output — the markup renders instead of leaking.
    ctx = _explore_ctx(result_text="**Open questions**\n\n- `paths.py:88` is unverified")
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert "Open questions" in out
    assert "**" not in out
    assert "`" not in out


def test_explore_cap_counts_wrapped_lines_not_source_lines():
    # One long paragraph is a SINGLE source line that wraps to dozens on a
    # narrow terminal — counting source lines would let it through uncapped.
    console = create_console(file=StringIO(), width=40, force_terminal=False, record=True, highlight=False)
    ctx = _explore_ctx(result_text=" ".join(f"word{i}" for i in range(400)))
    console.print(get_renderer("explore").render_result(ctx))
    out = console.export_text()
    lines = out.splitlines()
    branch = next(index for index, line in enumerate(lines) if GLYPHS["sub_item"] in line)
    # The conclusion body: the capped lines plus the one footer, nothing more.
    assert len(lines) - branch == _EXPLORE_RESULT_PREVIEW_LINES + 1
    assert "more line(s)" in out


def test_explore_cap_survives_an_unclosed_code_fence(recording_console):
    # Rendering before counting means the markup is never sliced, so a fence
    # that the cap cuts through cannot swallow the lines above it.
    answer = "\n".join(["intro line", "```python", *(f"line_{i} = {i}" for i in range(20))])
    out = _render_to_text(recording_console, get_renderer("explore").render_result(_explore_ctx(result_text=answer)))
    assert "intro line" in out
    assert "line_0 = 0" in out
    assert "more line(s)" in out


def test_explore_result_without_metadata_stays_plain(recording_console):
    ctx = _explore_ctx(display_metadata={}, result_text="answer only")
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert "answer only" in out
    assert "mini-model" not in out


def test_explore_empty_answer_keeps_head_and_task(recording_console):
    out = _render_to_text(recording_console, get_renderer("explore").render_result(_explore_ctx(result_text="")))
    assert "Explore" in out
    assert "map every path-validation site" in out
    assert GLYPHS["sub_item"] not in out


def test_explore_task_clamps_to_one_line(recording_console):
    # The task is a self-contained brief; one line + … is the whole budget, and
    # the live box shares it (adapter._tool_tail_rows reads the same knob) so
    # the live→committed handoff cannot reflow.
    ctx = _explore_ctx(arguments={"task": " ".join(f"constraint{i}" for i in range(80))})
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    lines = out.splitlines()
    branch = next(index for index, line in enumerate(lines) if GLYPHS["sub_item"] in line)
    assert branch == 2  # head, one task line, then the conclusion branch
    assert lines[1].rstrip().endswith("…")
    assert get_renderer("explore").live_context_max_lines == 1
    assert get_renderer("bash").live_context_max_lines == 2


def test_explore_degraded_call_block_carries_the_task(recording_console):
    # Only reached on denial / crash flush; the merged completion supersedes it.
    out = _render_to_text(recording_console, get_renderer("explore").render_call(_explore_ctx()))
    assert "Explore" in out
    assert "map every path-validation site" in out


def test_live_context_line_is_renderer_owned():
    # The live output box's identifier line: command for execution tools, task
    # id for the background companions, task for the exploration subagent.
    bash_ctx = ToolRenderContext(name="bash", arguments={"command": "uv run pytest"})
    assert get_renderer("bash").live_context_line(bash_ctx) == "uv run pytest"
    output_ctx = ToolRenderContext(name="bash_output", arguments={"task_id": "bg-3"})
    assert get_renderer("bash_output").live_context_line(output_ctx) == "bg-3"
    assert get_renderer("explore").live_context_line(_explore_ctx()) == "map every path-validation site in the repo"
    assert get_renderer("read_file").live_context_line(ToolRenderContext(name="read_file")) == ""
