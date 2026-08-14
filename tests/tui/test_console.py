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
