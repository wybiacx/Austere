from __future__ import annotations

import unicodedata

import pytest
from rich.cells import cell_len
from rich.default_styles import DEFAULT_STYLES
from rich.style import Style

from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.markdown import CompactMarkdown
from austere.tui.theme import PALETTE, THEME_STYLES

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


def test_compact_markdown_inline_styles_match_adjudicated_theme(recording_console):
    # 强调用终端默认前景色，行内代码用紫蓝但不加粗；其余文字不额外染色。
    lines = recording_console.render_lines(
        CompactMarkdown(
            "# Heading\n\n"
            "Plain *emphasis* **strong** [link](https://example.com) `inline_code`.\n\n"
            "> quoted text\n\n"
            "- list item\n\n"
            "---\n"
        ),
        recording_console.options,
        pad=False,
    )
    segments = [seg for line in lines for seg in line if seg.text.strip() and seg.style is not None]

    assert segments
    assert all(not seg.style.italic for seg in segments)
    assert {seg.text for seg in segments if seg.style.underline} == {"Heading", "link"}
    colored = {
        seg.text: seg.style for seg in segments if seg.style.color is not None and seg.style.color.name != "default"
    }
    assert set(colored) == {"inline_code"}
    emphasized = [seg.style for seg in segments if seg.text in {"Heading", "strong"}]
    assert len(emphasized) == 2
    assert all(style.color.name == "default" and style.bold is True for style in emphasized)
    assert colored["inline_code"].color.name == PALETTE["inline_code"]
    assert colored["inline_code"].bold is False
    assert all(seg.style.bgcolor is None for seg in segments)


def test_markdown_headings_are_two_tier_h1_underlined():
    assert THEME_STYLES["markdown.h1"] == f"{PALETTE['markdown_strong']} bold underline"
    assert all(THEME_STYLES[f"markdown.h{level}"] == f"{PALETTE['markdown_strong']} bold" for level in range(2, 7))


@pytest.mark.parametrize(
    "markdown",
    ["**strong `code`**", "# Heading `code`", "| Heading `code` |\n| --- |\n| body |"],
)
def test_inline_code_does_not_inherit_surrounding_emphasis(recording_console, markdown):
    lines = recording_console.render_lines(CompactMarkdown(markdown), recording_console.options, pad=False)
    code_styles = [seg.style for line in lines for seg in line if seg.text == "code"]

    assert code_styles
    assert all(style.color.name == PALETTE["inline_code"] and style.bold is False for style in code_styles)


@pytest.mark.parametrize("source", ["**strong *emphasis***", "## Heading *emphasis*"])
def test_emphasis_does_not_reset_surrounding_strong_color(recording_console, source):
    lines = recording_console.render_lines(CompactMarkdown(source), recording_console.options, pad=False)
    styles = [seg.style for line in lines for seg in line if seg.text == "emphasis"]

    assert styles
    assert all(style.color.name == PALETTE["markdown_strong"] and style.bold for style in styles)
    assert all(not style.italic for style in styles)


def test_markdown_kbd_joins_inline_code_family_and_strike_is_pinned(recording_console):
    # <kbd> 键位归行内代码族（不再泄漏 rich 默认 bold
    # bright_yellow），~~删除线~~ 钉住 rich 默认 strike（零外观变化）。
    assert THEME_STYLES["markdown.kbd"] == THEME_STYLES["markdown.code"]
    assert THEME_STYLES["markdown.s"] == "strike"

    lines = recording_console.render_lines(
        CompactMarkdown("按 <kbd>Ctrl</kbd> 键，~~删除~~。"), recording_console.options, pad=False
    )
    # (text, style) 列表而非按文本建字典——同文本片段不互相覆盖断言力。
    spans = [(seg.text, seg.style) for line in lines for seg in line if seg.style is not None]
    kbd = [style for text, style in spans if text == "Ctrl"]
    struck = [style for text, style in spans if text == "删除"]
    assert kbd and all(s.bold is False and s.color is not None and s.color.name == PALETTE["inline_code"] for s in kbd)
    assert struck and all(s.strike for s in struck)


def test_rich_markdown_defaults_have_no_uncovered_leak(recording_console):
    # 主题闭合的机器检查，两层：
    # 1) 集合相等（不是子集）：rich 默认表里的每个 markdown.* key 要么被
    #    THEME_STYLES 覆盖，要么在不可达清单里——抓「rich 升级给默认表
    #    新增 key」。清单依据（rich 15.0.0）：h1.border / list / text 源码
    #    零消费；h7 —— markdown-it 把 7 个 # 解析为普通段落，标题只有
    #    h1–h6。
    unreachable = {"markdown.h1.border", "markdown.h7", "markdown.list", "markdown.text"}
    rich_defaults = {key for key in DEFAULT_STYLES if key.startswith("markdown.")}
    ours = {key for key in THEME_STYLES if key.startswith("markdown.")}
    assert rich_defaults - ours == unreachable

    # 2) 渲染证据：集合相等看不见「rich 恢复消费既有 key」（消费事实不改
    #    默认表）。渲染无序列表 + 7 个 #，断言无色、无 dim/italic——抓的
    #    是这两个渲染面上未被 item 层 default 钉扎中和的着色与 dim/italic：
    #    h7（dim italic）复活即现形；list（cyan）则被 markdown.item /
    #    item.bullet 的 default（显式默认前景）盖掉，复活与否均无视觉影响
    #    （实测外层施色被中和）；text / h1.border 默认 none，复活也无泄漏。
    #    当前 7 个 # 渲染为样式 None 的普通段落片段（被下面的过滤器丢弃），
    #    非空断言由列表半句独自承担。
    lines = recording_console.render_lines(
        CompactMarkdown("- 列表项\n\n####### 深层标题"), recording_console.options, pad=False
    )
    styles = [seg.style for line in lines for seg in line if seg.text.strip() and seg.style is not None]
    assert styles
    assert all(style.color is None or style.color.name == "default" for style in styles)
    assert all(not style.dim and not style.italic for style in styles)


def test_fenced_code_blocks_share_the_transcript_background(recording_console):
    # `markdown.code_block` 定义了 `default on code_bg`，但 `CompactCodeBlock` 走
    # `background_color=None`，刻意不消费它——代码块与正文同底，只靠语法高亮区分。
    # 那条 key 存在只为中和 rich 的 `cyan on black` 默认（见 theme.py）。
    #
    # 上面的闭合守卫只看 key 集合，看不见「消费与否」；没有这条断言，谁把
    # `background_color` 接上，theme.py 那段注释就又变成谎话。带 lexer 与裸围栏
    # 各测一次：后者 lexer 是 `text`，走的是 `Syntax` 里另一条路径。
    assert THEME_STYLES["markdown.code_block"] == f"default on {PALETTE['code_bg']}"

    fences = (("```python\ndef main() -> int:\n    return 0\n```", "return"), ("```\nplain\n```", "plain"))
    for markdown, body in fences:
        lines = recording_console.render_lines(CompactMarkdown(markdown), recording_console.options, pad=False)
        segments = [seg for line in lines for seg in line if seg.text.strip()]
        # 裸围栏（lexer=text）的片段样式是 None，所以过滤器不能按 `style is not
        # None` 收——那样这一半会连同证据一起被丢掉，断言恒真。
        assert body in "".join(seg.text for seg in segments), markdown
        assert all(seg.style is None or seg.style.bgcolor is None for seg in segments), markdown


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
