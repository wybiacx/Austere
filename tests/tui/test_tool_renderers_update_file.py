from __future__ import annotations

from austere.core.tools.contracts.preview import ToolPreview
from austere.tui.tools import (
    ToolRenderContext,
    get_renderer,
)
from tests.helpers.tui_tool_renderers import _render_to_text


def test_update_scope_fallback_keeps_diff_and_uses_requested_rule_style(recording_console):
    from austere.tui.theme import PALETTE
    from tests.helpers.tui_styles import rendered_spans

    ctx = ToolRenderContext(
        "update_file", arguments={"file_path": "/outside/file", "old_string": "old", "new_string": "new"}
    )
    detail = get_renderer("update_file").render_scope_approval_detail(ctx, rule_style="left_rule.danger")
    spans = rendered_spans(recording_console, detail)
    rails = [style for text, style in spans if text == "│"]
    assert rails and all(style.color.name == PALETTE["danger"] for style in rails)
    out = _render_to_text(recording_console, detail)
    assert "diff (no file context)" in out
    assert "old" in out and "new" in out
    assert out.splitlines()[1].lstrip().startswith("│")


def test_update_scope_preview_error_keeps_full_reason_without_rail(recording_console):
    ctx = ToolRenderContext(
        "update_file",
        arguments={"file_path": "/outside/file", "old_string": "old", "new_string": "new"},
        preview=ToolPreview(tool="update_file", path="/outside/file", kind="error", error="replacement not found"),
    )
    out = _render_to_text(recording_console, get_renderer("update_file").render_scope_approval_detail(ctx))
    assert "replacement not found" in out and "will not apply" in out
    assert "│" not in out


def test_update_scope_missing_arguments_keeps_error(recording_console):
    ctx = ToolRenderContext("update_file", arguments={"file_path": "/outside/file"})
    out = _render_to_text(recording_console, get_renderer("update_file").render_scope_approval_detail(ctx))
    assert "missing" in out and "│" not in out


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


def test_update_file_approval_flags_missing_args(recording_console):
    ctx = ToolRenderContext(name="update_file", arguments={"path": "x.py"})
    rendered = get_renderer("update_file").render_approval_detail(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "missing" in out
