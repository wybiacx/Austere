from __future__ import annotations

import pytest

from austere.core.tools.contracts.preview import ToolPreview
from austere.tui.blocks import guess_lang
from austere.tui.tools import ToolRenderContext, get_renderer
from tests.helpers.tui_tool_renderers import _render_to_text, _syntax_blocks


@pytest.mark.parametrize("kind", ["error", "overwrite"])
def test_write_scope_notes_do_not_get_code_rails(recording_console, kind):
    ctx = ToolRenderContext(
        "write_file",
        arguments={"file_path": "/outside/file", "content": "content"},
        preview=ToolPreview(tool="write_file", path="/outside/file", kind=kind, error="preview note"),
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_scope_approval_detail(ctx))
    assert "preview note" in out
    assert "│" not in out
    if kind == "overwrite":
        assert "overwrite existing file" in out


def test_write_scope_missing_content_keeps_error(recording_console):
    ctx = ToolRenderContext("write_file", arguments={"file_path": "/outside/file"})
    out = _render_to_text(recording_console, get_renderer("write_file").render_scope_approval_detail(ctx))
    assert "missing" in out and "│" not in out


def test_write_scope_fallback_shows_full_content_with_only_one_rail(recording_console):
    ctx = ToolRenderContext(
        "write_file",
        arguments={"file_path": "/outside/file", "content": "\n".join(f"line {n}" for n in range(60))},
    )
    out = _render_to_text(recording_console, get_renderer("write_file").render_scope_approval_detail(ctx))
    lines = out.splitlines()
    assert lines[0].strip() == "new file"
    assert lines[1].lstrip().startswith("│")
    assert "line 59" in out and "more lines" not in out
    assert all(line.count("│") == 1 for line in lines[1:])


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
        assert guess_lang(path) == lang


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
    assert "50 more lines" in out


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
    assert "more lines" not in out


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
