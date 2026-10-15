from __future__ import annotations

import pytest
from rich.segment import Segment
from rich.text import Text

from austere.tui.blocks import (
    block,
    branch_row,
    branch_row_body_options,
    capped_code,
    labeled_block,
    result_block,
)
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.layout import omitted_earlier_note, omitted_more_note

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def _lines(console) -> list[str]:
    return console.export_text().splitlines()


def test_branch_form_hangs_the_body_directly_under_the_head(recording_console):
    # The default block: head, then the body on a ⎿ branch with no blank
    # between them — the command → output grammar. The branch is indented two
    # cells (D20), where a bash block's command line sits.
    recording_console.print(block(Text("Bash · echo"), Text("hello\nworld")))

    assert _lines(recording_console) == [
        f"{_MARGIN}Bash · echo",
        f"{_MARGIN}  ⎿ hello",
        f"{_MARGIN}    world",
    ]


def test_rule_form_separates_the_head_with_a_blank_and_a_rail(recording_console):
    recording_console.print(block(Text("Read"), Text("path: a.py"), form="rule"))

    assert _lines(recording_console) == [
        f"{_MARGIN}Read",
        _MARGIN,
        f"{_MARGIN}│ path: a.py",
    ]


def test_rule_flush_form_keeps_the_rail_but_drops_the_blank(recording_console):
    # 事件流的通知块（node failed / policy denied / 崩溃后未知调用）：正文常只有
    # 一行，`rule` 的那个空行会让一条通知读成一个完整的块。
    #
    # 与 `rule` 的差别**只有**这一个空行，所以这条断言必须逐行精确——它是那一位
    # 唯一的守卫。实测过：把本形态误写成 `Group(head, Text(""), left_ruled(…))`
    # 时全仓 pytest 照样全绿，只有快照 A/B 对账能看出来（3 个场景 / 6 份产物）。
    recording_console.print(block(Text("node · tools · failed"), Text("boom"), form="rule_flush"))

    assert _lines(recording_console) == [
        f"{_MARGIN}node · tools · failed",
        f"{_MARGIN}│ boom",
    ]


def test_labeled_block_is_the_rule_flush_form_with_a_styled_string_head(recording_console):
    # `labeled_block` 是 `rule_flush` 的便捷入口（从 `layout/rules.py` 搬来）：
    # 唯一的区别是头行收 `str` 并自己包成带样式的 `Text`。
    recording_console.print(labeled_block("node · tools · failed", Text("boom"), label_style="danger"))

    assert _lines(recording_console) == [
        f"{_MARGIN}node · tools · failed",
        f"{_MARGIN}│ boom",
    ]


def test_bare_form_keeps_the_blank_but_drops_the_rail(recording_console):
    # Approval detail bodies: the panel already draws the boundary, so the
    # block only owes the separating blank.
    recording_console.print(block(Text("new file"), Text("content"), form="bare"))

    assert _lines(recording_console) == [f"{_MARGIN}new file", _MARGIN, f"{_MARGIN}content"]


def test_flush_form_has_neither_blank_nor_rail(recording_console):
    # Docked approval frames (D53): the frame is the boundary and the label
    # names the code right under it.
    recording_console.print(block(Text("new file"), Text("content"), form="flush"))

    assert _lines(recording_console) == [f"{_MARGIN}new file", f"{_MARGIN}content"]


@pytest.mark.parametrize(("width", "expected_width"), [(160, 100), (60, 60)])
def test_clamped_command_wraps_at_the_width_cap_or_less(recording_console, width, expected_width):
    from austere.tui.blocks.clamp import COMMAND_MAX_WIDTH, ClampedCommand

    assert COMMAND_MAX_WIDTH == 100
    command = " ".join(f"arg_{index:03d}" for index in range(60))
    options = recording_console.options.update_width(width)
    lines = recording_console.render_lines(ClampedCommand(command, max_lines=2), options, pad=False)
    texts = ["".join(segment.text for segment in line).rstrip() for line in lines]
    assert len(texts) == 2
    assert all(len(text) <= expected_width for text in texts)
    # The first line fills up to the cap (or the narrower width), not beyond.
    assert len(texts[0]) > expected_width - len("arg_000 ")
    assert texts[-1].endswith("…") and len(texts[-1]) <= expected_width


def test_block_without_a_body_is_just_the_head():
    head = Text("Read · a.py")
    assert block(head) is head


def test_block_rejects_an_unknown_form():
    with pytest.raises(ValueError):
        block(Text("head"), Text("body"), form="boxed")


def test_branch_row_indent_is_two_cells_and_leaves_no_trailing_fill(recording_console):
    # One indent route, one value (D20): the connector always sits two cells in
    # — where a bash block's command line starts — and the row is never padded
    # out to the right edge. Trailing fill is invisible on a terminal but makes
    # the block's width follow the terminal's, and a byte-for-byte comparison
    # then reads whitespace instead of content.
    recording_console.width = 24

    with recording_console.capture() as captured:
        recording_console.print(branch_row(Text("hello")), margin=False)

    assert captured.get() == "  ⎿ hello\n"


def test_branch_body_options_measure_at_the_width_the_branch_renders_at(recording_console):
    # The streamed output box measures its body BEFORE rendering it (the head's
    # "latest N lines" and the footer must agree), so the measuring width and
    # the rendering width need one source: the connector column plus the branch
    # indent. Moving the indent must move both.
    class _WidthProbe:
        width = 0

        def __rich_console__(self, console, options):
            _WidthProbe.width = options.max_width
            yield Segment("")

    recording_console.width = 60
    recording_console.render_lines(branch_row(_WidthProbe()), pad=False)
    measured = branch_row_body_options(recording_console.options.update(width=60, max_width=60)).max_width

    assert _WidthProbe.width == measured


def test_capped_code_footer_counts_the_whole_file_not_the_prefix(recording_console):
    # Only a bounded prefix is highlighted (a 10-line preview must not cost a
    # whole-file lex), so the lines cut before `Syntax` ever saw them still have
    # to reach the footer — otherwise a big write would under-report what is
    # hidden.
    recording_console.print(capped_code("\n".join(f"row {index}" for index in range(500)), "python", cap=10))

    lines = [line for line in _lines(recording_console) if line.strip()]
    assert len(lines) == 11
    assert lines[-1].endswith(omitted_more_note(490))


def test_omitted_more_note_counts_what_is_below():
    # 名词是目录键，脚注两族都经计数格式化器造词形：`(s)` 括号式已消亡，
    # 单数分支必须真的读成单数。
    assert omitted_more_note(3) == "… 3 more lines"
    assert omitted_more_note(1) == "… 1 more line"
    assert omitted_more_note(12, noun="diff line") == "… 12 more diff lines"
    assert omitted_more_note(1, noun="diff line") == "… 1 more diff line"
    assert omitted_more_note(1, noun="match") == "… 1 more match"
    assert omitted_more_note(2, noun="match") == "… 2 more matches"


def test_omitted_earlier_note_leads_when_reading_from_the_tail():
    # Both footer families carry a count (D19): the count-less variant the
    # streamed window used to print is gone — its ring buffer was tallying the
    # dropped lines all along.
    assert omitted_earlier_note(4) == "… 4 earlier lines omitted"
    assert omitted_earlier_note(1) == "… 1 earlier line omitted"
    with pytest.raises(TypeError):
        omitted_earlier_note()


def test_result_block_budget_counts_visual_lines_not_source_lines(recording_console):
    # One 1000-char source line wraps to more rows than the budget; a source-line
    # budget would let all of them through and blow the block open (D18).
    recording_console.width = 40
    recording_console.print(result_block("read_file", "ok", "x" * 1000))

    body = [line for line in _lines(recording_console)[1:] if line.strip()]
    assert len(body) <= 12
    assert body[-1].rstrip().endswith("…")
