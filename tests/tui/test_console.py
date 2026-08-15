from __future__ import annotations

import pytest
from rich.control import Control

from austere.tui.console import OUTPUT_MARGIN_COLUMNS, OutputMargin

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def test_recording_console_indents_visible_output(recording_console):
    recording_console.print("alpha\nbeta")

    assert recording_console.export_text() == f"{_MARGIN}alpha\n{_MARGIN}beta\n"


def test_recording_console_reserves_right_output_margin_for_wrapping(recording_console):
    recording_console.width = 10
    recording_console.print("abcdefgh")

    assert recording_console.export_text() == f"{_MARGIN}abcdef\n{_MARGIN}gh\n"


def test_recording_console_does_not_indent_rich_control_sequences(recording_console):
    recording_console.print(Control())

    assert recording_console.export_text() == ""


def test_recording_console_margin_false_prints_flush_left(recording_console):
    recording_console.print("alpha\nbeta", margin=False)

    assert recording_console.export_text() == "alpha\nbeta\n"


def test_recording_console_marker_replaces_first_line_gutter(recording_console):
    recording_console.print("alpha\nbeta", marker="●")

    assert recording_console.export_text() == f"● alpha\n{_MARGIN}beta\n"


def test_recording_console_marker_requires_exactly_one_renderable(recording_console):
    with pytest.raises(ValueError):
        recording_console.print("alpha", "beta", marker="●")


def test_recording_console_marker_contradicts_margin_false(recording_console):
    with pytest.raises(ValueError):
        recording_console.print("alpha", marker="●", margin=False)


def test_recording_console_marker_rejects_already_wrapped_renderable(recording_console):
    # 普通路径对已包裹对象静默跳过（防双包）；marker 路径两份 margin 指令
    # 冲突，静默任何一边都藏 bug——直接拒绝。
    with pytest.raises(ValueError):
        recording_console.print(OutputMargin("alpha", OUTPUT_MARGIN_COLUMNS), marker="●")


def test_set_console_rejects_a_plain_rich_console():
    # 渲染层普遍调用 print(margin=…/marker=…)，普通 rich Console 没有这些
    # 关键字；装入时即拒绝，而非推迟到第一次顶格打印才 TypeError。
    from rich.console import Console

    from austere.tui.console import set_console

    with pytest.raises(TypeError):
        set_console(Console())


def test_recording_console_does_not_double_wrap_explicit_output_margin(recording_console):
    recording_console.print(OutputMargin("alpha\nbeta", OUTPUT_MARGIN_COLUMNS, marker="●"))

    assert recording_console.export_text() == f"● alpha\n{_MARGIN}beta\n"


def test_recording_console_prints_brackets_instead_of_reading_them_as_markup(recording_console):
    # D27：console 不解析 rich markup。这里打的每个串都是**数据**——命令写法、
    # 路径、工具参数、模型输出——而 rich 的默认行为是把 `[...]` 当样式标记吃掉。
    # `/help` 左列曾因此上屏成 `/rollback `（阶段 10 登记的缺陷）。
    recording_console.print("/rollback [id|--last-turn]")

    assert recording_console.export_text() == f"{_MARGIN}/rollback [id|--last-turn]\n"


def test_key_value_lines_keeps_brackets_in_both_columns(recording_console):
    # 同一条裁决在表格原语上的样子：`Table.add_row(str)` 走的是 console 的 markup
    # 设置，所以 `/help`、`/stats`、`/runs` 的字段与工具参数值都在这条路上。
    from austere.tui.layout import key_value_lines

    recording_console.print(key_value_lines([("/skill [list | <name> [task]]", "[boxed]")]))

    rendered = recording_console.export_text()
    assert "/skill [list | <name> [task]]:" in rendered
    assert "[boxed]" in rendered
