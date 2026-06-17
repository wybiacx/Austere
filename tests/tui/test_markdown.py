from __future__ import annotations

from rich.style import Style

from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.markdown import CompactMarkdown

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def _rendered_styles(recording_console, markdown: str) -> list[Style]:
    lines = recording_console.render_lines(CompactMarkdown(markdown), recording_console.options, pad=False)
    return [
        segment.style
        for line in lines
        for segment in line
        if segment.text.strip() and segment.style is not None
    ]


def _rendered_text(recording_console, markdown: str) -> str:
    recording_console.print(CompactMarkdown(markdown))
    return recording_console.export_text()


def test_compact_markdown_uses_plain_inline_styles(recording_console):
    styles = _rendered_styles(
        recording_console,
        "# Heading\n\n"
        "Plain *emphasis* **strong** [link](https://example.com) `inline_code`.\n\n"
        "> quoted text\n\n"
        "- list item\n\n"
        "---\n",
    )

    assert all(not style.italic for style in styles)
    assert all(not style.underline for style in styles)
    # Inline code (`…`) is styled via markdown.code (tool blue bold);
    # other inline elements (emphasis, strong, link) remain plain.
    non_code = [s for s in styles if s.color is None or s.color.name == "default"]
    assert len(non_code) >= len(styles) - 2, "only inline code may have color"
    assert all(s.bgcolor is None for s in styles)


def test_compact_markdown_adds_single_blank_line_before_tables_after_content(recording_console):
    text = _rendered_text(
        recording_console,
        "Intro paragraph.\n\n"
        "| File | Size |\n"
        "| --- | ---: |\n"
        "| quicksort | 35.7 KB |\n",
    )

    lines = [line.rstrip() for line in text.splitlines()]
    table_start = next(index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}┌"))
    assert lines[table_start - 2] == f"{_MARGIN}Intro paragraph."
    assert lines[table_start - 1].strip() == ""


def test_compact_markdown_does_not_start_with_blank_line_for_table_only_document(recording_console):
    text = _rendered_text(
        recording_console,
        "| File | Size |\n"
        "| --- | ---: |\n"
        "| quicksort | 35.7 KB |\n",
    )

    lines = [line.rstrip() for line in text.splitlines()]
    assert lines[0].startswith(f"{_MARGIN}┌")


def test_compact_markdown_adds_blank_line_after_list_before_paragraph(recording_console):
    text = _rendered_text(
        recording_console,
        "核心特点：\n\n"
        "- one\n"
        "- two\n\n"
        "需要我帮你做什么？",
    )

    lines = [line.rstrip() for line in text.splitlines()]
    paragraph = next(index for index, line in enumerate(lines) if line == f"{_MARGIN}需要我帮你做什么？")
    assert lines[paragraph - 1].strip() == ""


def test_compact_markdown_adds_single_blank_line_after_list_before_table(recording_console):
    text = _rendered_text(
        recording_console,
        "- one\n"
        "- two\n\n"
        "| File | Size |\n"
        "| --- | ---: |\n"
        "| quicksort | 35.7 KB |\n",
    )

    lines = [line.rstrip() for line in text.splitlines()]
    table_start = next(index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}┌"))
    assert lines[table_start - 2] == f"{_MARGIN} • two"
    assert lines[table_start - 1].strip() == ""


def test_compact_markdown_renders_fenced_code_with_syntax_highlighting(recording_console):
    styles = _rendered_styles(
        recording_console,
        "```python\n"
        "def greet(name):\n"
        "    return f'hello {name}'\n"
        "```\n",
    )

    assert styles
    assert all(not style.italic for style in styles)
    assert all(not style.underline for style in styles)
    # Syntax highlighting produces non-default colors for keywords, strings, etc.
    assert any(
        style.color is not None and style.color.name != "default"
        for style in styles
    ), "expected some syntax-highlighted tokens with non-default colors"
    # Code blocks carry a dark background (PALETTE["code_bg"] = "#1c1a18").
    bg_styles = [s for s in styles if s.bgcolor is not None]
    assert bg_styles, "expected code block tokens to have background color"
    assert all(s.bgcolor.name == "#1c1a18" for s in bg_styles)


def test_compact_markdown_renders_tables_without_colored_header_or_rule(recording_console):
    markdown = "| File | Size |\n" "| --- | ---: |\n" "| quicksort | 35.7 KB |\n"
    styles = _rendered_styles(recording_console, markdown)
    text = _rendered_text(recording_console, markdown)

    assert styles
    assert "┌" in text
    assert "┬" in text
    assert "├" in text
    assert "┼" in text
    assert "└" in text
    assert "│ File" in text
    assert "│ quicksort │ 35.7 KB │" in text
    assert all(not style.italic for style in styles)
    assert all(not style.underline for style in styles)
    assert all(style.color is None or style.color.name == "default" for style in styles)
    assert all(style.bgcolor is None for style in styles)
