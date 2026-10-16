from __future__ import annotations

from io import StringIO

import pytest
from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from rich.color import Color, ColorSystem
from rich.console import Console
from rich.control import Control
from rich.segment import Segment
from rich.style import Style
from rich.text import Text

from austere.tui.console import OUTPUT_MARGIN_COLUMNS, OutputMargin, create_console
from austere.tui.theme import PALETTE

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
    # `/help` 左列曾因此上屏成 `/rollback `。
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


@pytest.mark.parametrize("systems", [("256", "truecolor"), ("truecolor", "256")])
@pytest.mark.parametrize("style_kind", ["theme", "explicit", "combined", "already_rendered"])
def test_console_styles_do_not_share_ansi_between_color_systems(systems, style_kind):
    style = Style(color=PALETTE["subtle"])
    if style_kind == "theme":
        style = "left_rule.tool"
    elif style_kind == "combined":
        style += Style(bold=True)
    elif style_kind == "already_rendered":
        style.render("seed", color_system=ColorSystem.EIGHT_BIT)

    consoles = [
        create_console(file=StringIO(), force_terminal=True, color_system=system, no_color=False) for system in systems
    ]
    for index in (0, 1, 0, 1):
        console = consoles[index]
        with console.capture() as captured:
            console.print(Text("sample", style=style), margin=False)
        color_system = ColorSystem.EIGHT_BIT if systems[index] == "256" else ColorSystem.TRUECOLOR
        expected = Color.parse(PALETTE["subtle"]).downgrade(color_system).get_truecolor().hex
        styles = [value for value, text in to_formatted_text(ANSI(captured.get())) if text.strip()]
        assert styles and all(expected in value for value in styles)
        if style_kind == "combined":
            assert all("bold" in value for value in styles)


@pytest.mark.parametrize("legacy_windows", [False, True], ids=["modern", "legacy"])
def test_console_serialization_preserves_source_segments_and_style_data(monkeypatch, legacy_windows):
    style = Style(color=PALETTE["subtle"], bold=True, link="https://example.com", meta={"copy": False})
    style.render("seed", color_system=ColorSystem.EIGHT_BIT)
    before = style.render("sample", color_system=ColorSystem.TRUECOLOR)
    segments = [Segment("first", style), Segment("second", style), Control.home().segment]
    captured = []
    original = Console._render_buffer

    def inspect_buffer(self, buffer):
        buffer = list(buffer)
        captured.extend(buffer)
        return original(self, buffer)

    monkeypatch.setattr(Console, "_render_buffer", inspect_buffer)
    console = create_console(
        file=StringIO(), force_terminal=True, color_system="truecolor", no_color=False, legacy_windows=legacy_windows
    )
    output = console._render_buffer(segments)
    first, second, last = captured
    assert first.text == "first" and second.text == "second"
    assert first.style is second.style and first.style is not style
    assert first.style == style
    assert first.style.link == style.link and first.style.meta == style.meta
    assert last == segments[-1]
    assert segments[0].style is style and segments[1].style is style
    assert style.render("sample", color_system=ColorSystem.TRUECOLOR) == before
    assert ("https://example.com" in output) is not legacy_windows
    assert ("\x1b]8;" in output) is not legacy_windows
    assert "\x1b[H" in output
    assert ";".join(Color.parse(PALETTE["subtle"]).get_ansi_codes()) in output


@pytest.mark.parametrize("force_terminal", [False, True])
def test_console_isolated_styles_preserve_no_color_and_recording(force_terminal):
    console = create_console(
        file=StringIO(), force_terminal=force_terminal, color_system="truecolor", no_color=True, record=True
    )
    console.print(Text("sample", style=Style(color=PALETTE["subtle"], bold=True)), margin=False)
    styles = [style for style, text in to_formatted_text(ANSI(console.file.getvalue())) if text.strip()]
    assert styles and all("#" not in style for style in styles)
    assert console.export_text(clear=False) == "sample\n"
    assert PALETTE["subtle"] in to_formatted_text(ANSI(console.export_text(styles=True)))[0][0]
