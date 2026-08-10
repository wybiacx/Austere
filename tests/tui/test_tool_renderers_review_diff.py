from __future__ import annotations

from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.tool_renderers import (
    _render_review_diff,
)
from tests.helpers.tui_tool_renderers import _render_to_text

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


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
