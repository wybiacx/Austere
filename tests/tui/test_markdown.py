from __future__ import annotations

import unicodedata

import pytest
from rich.cells import cell_len
from rich.style import Style

from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.markdown import CompactMarkdown

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def _rendered_styles(recording_console, markdown: str) -> list[Style]:
    lines = recording_console.render_lines(CompactMarkdown(markdown), recording_console.options, pad=False)
    return [segment.style for line in lines for segment in line if segment.text.strip() and segment.style is not None]


def _rendered_text(recording_console, markdown: str) -> str:
    recording_console.print(CompactMarkdown(markdown))
    return recording_console.export_text()


def _rendered_lines_at_width(recording_console, markdown: str, width: int) -> list[str]:
    recording_console.width = width
    recording_console.print(CompactMarkdown(markdown))
    return [line.rstrip() for line in recording_console.export_text(clear=True).splitlines()]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("\n\nFirst.\n\n\nSecond.\n\n", ["First.", "", "Second."]),
        ("**小标题**\n\n说明文字。", ["小标题", "", "说明文字。"]),
        ("## 小标题\n说明文字。", ["小标题", "", "说明文字。"]),
        ("First\nsecond", ["First second"]),
        ("First  \nsecond", ["First", "second"]),
        ("- one\n- two", [" - one", " - two"]),
        ("```text\nfirst\n\nsecond\n```", ["first", "", "second"]),
        ("```text\n\nfirst\n\nsecond\n\n```", ["", "first", "", "second", ""]),
    ],
)
def test_markdown_preserves_paragraphs_without_expanding_line_breaks(recording_console, source, expected):
    lines = _rendered_text(recording_console, source).splitlines()

    assert [line[len(_MARGIN) :].rstrip() for line in lines] == expected


@pytest.mark.parametrize(
    "block",
    [
        "## Heading",
        "**Heading**",
        "- one\n- two",
        "1. one\n2. two",
        "> quoted",
        "```text\ncode\n```",
        "| A | B |\n| --- | --- |\n| one | two |",
        "---",
    ],
)
def test_markdown_separates_top_level_blocks_once(recording_console, block):
    lines = _rendered_text(recording_console, f"Before.\n\n{block}\n\nAfter.").splitlines()
    lines = [line.rstrip() for line in lines]

    assert lines[0] == f"{_MARGIN}Before."
    assert lines[1] == ""
    assert lines[-2] == ""
    assert lines[-1] == f"{_MARGIN}After."
    assert not any(left == right == "" for left, right in zip(lines, lines[1:], strict=False))


def test_compact_markdown_adds_single_blank_line_before_tables_after_content(recording_console):
    text = _rendered_text(
        recording_console,
        "Intro paragraph.\n\n| File | Size |\n| --- | ---: |\n| quicksort | 35.7 KB |\n",
    )

    lines = [line.rstrip() for line in text.splitlines()]
    table_start = next(index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}┌"))
    assert lines[table_start - 2] == f"{_MARGIN}Intro paragraph."
    assert lines[table_start - 1].strip() == ""


def test_compact_markdown_does_not_start_with_blank_line_for_table_only_document(recording_console):
    text = _rendered_text(
        recording_console,
        "| File | Size |\n| --- | ---: |\n| quicksort | 35.7 KB |\n",
    )

    lines = [line.rstrip() for line in text.splitlines()]
    assert lines[0].startswith(f"{_MARGIN}┌")


def test_compact_markdown_adds_blank_line_after_list_before_paragraph(recording_console):
    text = _rendered_text(
        recording_console,
        "核心特点：\n\n- one\n- two\n\n需要我帮你做什么？",
    )

    lines = [line.rstrip() for line in text.splitlines()]
    paragraph = next(index for index, line in enumerate(lines) if line == f"{_MARGIN}需要我帮你做什么？")
    assert lines[paragraph - 1].strip() == ""


def test_compact_markdown_adds_single_blank_line_after_list_before_table(recording_console):
    text = _rendered_text(
        recording_console,
        "- one\n- two\n\n| File | Size |\n| --- | ---: |\n| quicksort | 35.7 KB |\n",
    )

    lines = [line.rstrip() for line in text.splitlines()]
    table_start = next(index for index, line in enumerate(lines) if line.startswith(f"{_MARGIN}┌"))
    assert lines[table_start - 2] == f"{_MARGIN} - two"
    assert lines[table_start - 1].strip() == ""


def test_compact_markdown_renders_fenced_code_with_syntax_highlighting(recording_console):
    markdown = "```python\ndef greet(name):\n    return f'hello {name}'\n```\n"
    styles = _rendered_styles(recording_console, markdown)
    text = _rendered_text(recording_console, markdown)

    assert styles
    assert all(not style.italic for style in styles)
    assert all(not style.underline for style in styles)
    # Syntax highlighting produces non-default colors for keywords, strings, etc.
    assert any(style.color is not None and style.color.name != "default" for style in styles), (
        "expected some syntax-highlighted tokens with non-default colors"
    )
    assert all(style.bgcolor is None for style in styles)

    lines = text.splitlines()
    assert lines[0].startswith(f"{_MARGIN}def greet(name):")
    assert lines[1].startswith(f"{_MARGIN}    return f'hello {{name}}'")
    assert len(lines) == 2


def test_compact_markdown_renders_tables_with_default_foreground_and_bold_header(recording_console):
    markdown = "| File | Size |\n| --- | ---: |\n| quicksort | 35.7 KB |\n"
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
    lines = recording_console.render_lines(CompactMarkdown(markdown), recording_console.options, pad=False)
    assert all(style.color is None or style.color.name == "default" for style in styles)
    bold = [seg for line in lines for seg in line if seg.text.strip() and seg.style is not None and seg.style.bold]
    assert {seg.text.strip() for seg in bold} == {"File", "Size"}
    assert all(seg.style.color.name == "default" for seg in bold)
    assert all(style.bgcolor is None for style in styles)


@pytest.mark.parametrize("width", [100, 160])
def test_compact_markdown_fills_mixed_english_cjk_lines(recording_console, width):
    markdown = (
        "**austere/core/prompts/catalog.py:** 在 Communication "
        "部分新增了一条指引——“优先使用平实语言和简单格式，只在提升精确度时才用技术术语，"
        "只在真正提升可读性时才用标题、列表或表格。” 这条指引与上下文的风格和粒度一致。"
    )

    lines = _rendered_lines_at_width(recording_console, markdown, width)

    assert "Communication 部分" in lines[0]
    assert all(cell_len(line) <= width for line in lines)


def test_compact_markdown_keeps_ascii_word_wrapping(recording_console):
    lines = _rendered_lines_at_width(
        recording_console,
        "alpha beta gamma delta epsilon supercalifragilisticexpialidocious",
        24,
    )

    assert lines == [
        f"{_MARGIN}alpha beta gamma",
        f"{_MARGIN}delta epsilon",
        f"{_MARGIN}supercalifragilistic",
        f"{_MARGIN}expialidocious",
    ]


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ("# 中文标题中文标题中文标题中文标题", "中文标题中文标题"),
        ("- 中文列表中文列表中文列表中文列表", "中文列表中文"),
        ("> 中文引用中文引用中文引用中文引用", "中文引用中文"),
    ],
)
def test_compact_markdown_wraps_cjk_in_structural_prose(recording_console, markdown, expected):
    lines = _rendered_lines_at_width(recording_console, markdown, 20)

    assert len(lines) >= 2
    assert expected in lines[0]
    assert all(cell_len(line) <= 20 for line in lines)


def test_compact_markdown_wraps_cjk_table_cells(recording_console):
    markdown = "| 项目 | 说明 |\n|---|---|\n| 中文 | 中文说明中文说明中文说明中文说明 |"

    lines = _rendered_lines_at_width(recording_console, markdown, 24)

    assert "…" not in "".join(lines)
    assert sum(line.count("中文说明") for line in lines) == 4
    assert all(cell_len(line) <= 24 for line in lines)


def test_compact_markdown_preserves_link_style_across_cjk_wrap(recording_console):
    recording_console.width = 24
    markdown = "前缀中文 [链接中文链接中文链接中文](https://example.com) 后续中文后续中文"

    lines = recording_console.render_lines(CompactMarkdown(markdown), recording_console.options, pad=False)
    linked_text = "".join(
        segment.text
        for line in lines
        for segment in line
        if segment.style is not None and segment.style.link == "https://example.com"
    )

    assert linked_text == "链接中文链接中文链接中文"
    assert len(lines) >= 2


def test_strong_cjk_prose_wraps_like_plain_text(recording_console):
    source = "中文段落需要自然填满一行，不能因为强调样式而被当作代码。"
    plain = _rendered_lines_at_width(recording_console, source, 20)
    strong = _rendered_lines_at_width(recording_console, f"**{source}**", 20)

    assert strong == plain


@pytest.mark.parametrize("strong", [False, True])
def test_compact_markdown_keeps_inline_code_atomic_when_it_fits(recording_console, strong):
    markdown = "前缀 `中文代码中文代码` 后续中文后续中文"
    if strong:
        markdown = f"**{markdown}**"

    lines = _rendered_lines_at_width(recording_console, markdown, 20)

    assert f"{_MARGIN}中文代码中文代码" in lines
    assert all(cell_len(line) <= 20 for line in lines)


def test_compact_markdown_folds_oversized_inline_code(recording_console):
    markdown = "中文前缀 `中文代码中文代码中文代码中文代码` 后续中文后续中文后续中文"

    lines = _rendered_lines_at_width(recording_console, markdown, 16)
    visible_text = "".join(line[len(_MARGIN) :].strip() for line in lines)

    assert len(lines) >= 3
    assert "…" not in "".join(lines)
    assert "中文代码中文代码中文代码中文代码" in visible_text
    assert visible_text.count("后续中文") == 3
    assert all(cell_len(line) <= 16 for line in lines)


def test_compact_markdown_keeps_cjk_punctuation_with_neighbors(recording_console):
    markdown = "这是用于验证（起始标点）以及句末标点，能够正确换行的中文内容。"

    lines = _rendered_lines_at_width(recording_console, markdown, 18)
    body_lines = [line[len(_MARGIN) :] for line in lines]

    assert all(not line.startswith(tuple("，。！？；：、）》」】〕〉…）］｝’”")) for line in body_lines)
    assert all(not line.endswith(tuple("（《「【〔〈“‘［｛")) for line in body_lines)


def test_compact_markdown_does_not_split_combining_or_zwj_sequences(recording_console):
    markdown = "中文内容e\u0301继续中文👩\u200d💻继续中文内容"

    lines = _rendered_lines_at_width(recording_console, markdown, 12)
    body_lines = [line[len(_MARGIN) :] for line in lines]

    assert all(not line.startswith(("\u0301", "\u200d")) for line in body_lines)
    assert all(not line.endswith("\u200d") for line in body_lines)
    assert all(not line or unicodedata.combining(line[0]) == 0 for line in body_lines)
