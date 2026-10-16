from __future__ import annotations

from io import StringIO

import pytest
from rich.console import Console
from rich.text import Text

from austere.tui.blocks import ClampedOutput
from austere.tui.layout.ansi import OutputDecoder, output_lines


def _color(text, offset=0):
    return text.get_style_at_offset(Console(), offset).color


@pytest.mark.parametrize("code", ["31", "91", "38;5;123", "38;2;12;34;56"])
def test_sgr_has_no_visible_width_and_keeps_color(code):
    value = OutputDecoder().feed(f"\x1b[{code}m中文e\u0301\x1b[0m plain [red]")
    assert value.plain == "中文e\u0301 plain [red]"
    assert _color(value) is not None
    assert _color(value, len(value) - 1) is None


def test_sgr_attributes_background_and_partial_reset():
    value = OutputDecoder().feed("\x1b[1;4;32;44mA\x1b[22;24;39;49mB")
    first = value.get_style_at_offset(Console(), 0)
    last = value.get_style_at_offset(Console(), 1)
    assert first.bold and first.underline and first.color and first.bgcolor
    assert not last.bold and not last.underline
    assert last.color.is_default and last.bgcolor.is_default


def test_decoder_keeps_color_between_lines_and_split_sequences():
    decoder = OutputDecoder()
    assert decoder.feed("\x1b[38;2;12;").plain == ""
    first = decoder.feed("34;56mfirst")
    second = decoder.feed("second\x1b[0m end")
    assert _color(first) == _color(second)
    assert _color(second, 8) is None
    assert _color(first) is not None  # Later reset cannot mutate earlier snapshots.


@pytest.mark.parametrize(
    "control",
    [
        "\x1b[2J",
        "\x1b[H",
        "\x1b[?25l",
        "\x1b]52;c;ignored\x07",
        "\x1b]0;title\x1b\\",
        "\x1bPignored\x1b\\",
        "\x9d52;c;ignored\x9c",
        "\x1b[" + "9" * 10000 + "m",
        "\x1b[38:2:1:2:3m",
    ],
)
def test_terminal_commands_are_consumed_before_measurement(control):
    decoder = OutputDecoder()
    fragments = [decoder.feed(char) for char in "before" + control + "after"]
    assert Text().join(fragments).plain == "beforeafter"
    assert decoder.feed("plain").plain == "plain"


@pytest.mark.parametrize("ending", ["\x07", "\x1b\\"])
def test_osc_links_are_plain_labels_not_live_links(ending):
    value = OutputDecoder().feed(f"\x1b]8;;https://example.org{ending}label\x1b]8;;{ending}")
    assert value.plain == "label"
    assert not value.get_style_at_offset(Console(), 0).link


def test_discarded_control_payload_is_not_buffered():
    decoder = OutputDecoder()
    decoder.feed("\x1b]52;" + "x" * 100000)
    assert decoder._parameters == ""
    assert decoder.feed("\x07done\x1b[31").plain == "done"


def test_tail_preview_inherits_color_from_omitted_lines():
    lines = output_lines(["\x1b[32mfirst", "second", "third", "last\x1b[0m"])
    console = Console(file=StringIO(), width=20)
    rendered = console.render_lines(ClampedOutput(lines, max_lines=2, tail=True), pad=False)
    last = [segment for segment in rendered[-1] if "last" in segment.text]
    assert last and last[0].style.color == _color(lines[0])


def test_plain_brackets_and_source_whitespace_are_not_markup_or_cursor_commands():
    value = OutputDecoder().feed("[red]  before\rafter\tend\n  next")
    assert value.plain == "[red]  beforeafter\tend\n  next"


def test_stream_decoder_is_incremental_per_stream_and_snapshots_are_stable():
    from austere.tui.stream.state import _ToolOutputWindow
    from austere.tui.stream.tool_output import _append_tool_output, _tool_output_styled_lines

    window = _ToolOutputWindow("bash", [])
    _append_tool_output(window, "stdout", "\x1b[3")
    assert _tool_output_styled_lines(window)[0].plain == ""
    _append_tool_output(window, "stdout", "1mfirst")
    snapshot = _tool_output_styled_lines(window)
    _append_tool_output(window, "stdout", " continued\n")
    _append_tool_output(window, "stderr", "error\n")
    _append_tool_output(window, "stdout", "second\n")
    styled = _tool_output_styled_lines(window)
    assert snapshot[0].plain == "first"
    assert window.lines == ["\x1b[31mfirst continued", "error", "second"]
    assert _color(styled[0]) == _color(styled[2])
    assert _color(styled[1]) is None
    assert _color(styled[0]) is not None


def test_stream_retains_style_when_setting_line_leaves_ring_buffer():
    from austere.tui.stream.state import _ToolOutputWindow
    from austere.tui.stream.tool_output import _append_tool_output, _tool_output_styled_lines

    window = _ToolOutputWindow("bash", [])
    _append_tool_output(window, "stdout", "\x1b[32mfirst\n" + "next\n" * 600)
    styled = _tool_output_styled_lines(window)
    assert len(window.lines) == len(styled) == 500
    assert window.omitted == 101
    assert all(_color(line) is not None and line.plain == "next" for line in styled)


def test_colored_live_frames_reuse_decoding_and_bound_rich_input(recording_console, monkeypatch):
    from austere.core.runtime.event import EventKind
    from austere.tui.stream import on_event_v2
    from austere.tui.stream.retained import refresh_retained_tools
    from austere.tui.transcript.model import TranscriptStore
    from austere.tui.transcript.render import render_block
    from tests.helpers.tui_events import _event

    store = recording_console.transcript = TranscriptStore()
    raw = "\x1b[32m" + "x" * 200_000 + "END\x1b[0m"
    on_event_v2(_event(EventKind.TOOL_OUTPUT_DELTA, name="bash", text=raw, stream="stdout"))
    sizes = []
    original = Console.render_lines

    def measure(self, renderable, *args, **kwargs):
        if isinstance(renderable, Text):
            sizes.append(len(renderable.plain))
        return original(self, renderable, *args, **kwargs)

    def unexpected_decode(*_args):
        pytest.fail("unchanged live frame decoded the raw log again")

    monkeypatch.setattr(Console, "render_lines", measure)
    monkeypatch.setattr(OutputDecoder, "feed", unexpected_decode)
    for _ in range(3):
        refresh_retained_tools()
        rows = render_block(store.blocks[0], 80)
        colored = "".join(value for row in rows for style, value in row if "ansigreen" in style)
        assert colored.endswith("END")
    assert max(sizes) <= 4096


def test_legacy_tail_clips_visible_columns_and_keeps_color(recording_console):
    from rich.cells import cell_len

    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    recording_console.width = 40
    rows = _tool_tail_rows(ToolTail("bash", ("\x1b[32m" + "x" * 60 + "\x1b[0m",)), 1)
    body = rows[-1]
    text = "".join(value for _, value in body)
    assert cell_len(text) == 40 and text.endswith("…")
    assert "\x1b" not in text
    assert any("ansigreen" in style and "x" in value for style, value in body)


@pytest.mark.parametrize("colored", [False, True])
def test_legacy_tail_expands_tabs_before_clipping(recording_console, colored):
    from rich.cells import cell_len

    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    recording_console.width = 40
    raw = "a\t" * 8 + "END"
    if colored:
        raw = "\x1b[32m" + raw + "\x1b[0m"
    rows = _tool_tail_rows(ToolTail("bash", (raw, raw)), 1)
    assert len(rows) == 3
    for row in rows[1:]:
        text = "".join(value for _, value in row)
        assert cell_len(text) == 40
        assert text.endswith("…")
        assert "\t" not in text and "END" not in text
        if colored:
            assert any("ansigreen" in style and "a" in value for style, value in row)


@pytest.mark.parametrize("tab_size", [4, 8])
@pytest.mark.parametrize("raw", ["a\tEND", "a\t" * 8 + "END"])
def test_clip_output_expands_tabs_without_mutating_source(raw, tab_size):
    from austere.tui.layout.ansi import clip_output_line

    source = Text(raw, style="green", tab_size=tab_size)
    expanded = source.copy()
    expanded.expand_tabs()
    clipped = clip_output_line(source, 34)
    expected = expanded.plain if expanded.cell_len <= 34 else expanded.plain[:33] + "…"
    assert clipped.plain == expected
    assert clipped.get_style_at_offset(Console(), 0).color == source.get_style_at_offset(Console(), 0).color
    assert source.plain == raw and source.tab_size == tab_size


@pytest.mark.parametrize("width", [40, 80, 152])
@pytest.mark.parametrize("name", ["bash", "run_bash", "shell", "bash_output", "shell_output"])
@pytest.mark.parametrize("exit_code", [0, 1])
def test_colored_and_plain_results_have_identical_wrapping(width, name, exit_code):
    from austere.tui.console import OutputMargin
    from austere.tui.tools import ToolRenderContext, get_renderer
    from austere.tui.transcript.model import TranscriptBlock
    from austere.tui.transcript.render import render_block

    plain = "\n".join("中文 e\u0301 [red] " + "long_path_" * 10 for _ in range(8))
    renderer = get_renderer(name)
    outputs = []
    for text in (plain, "\x1b[38;2;12;34;56m" + plain + "\x1b[0m"):
        ctx = ToolRenderContext(
            name,
            status="ok",
            result_text=f"{text}\n[exit code: {exit_code}]",
            arguments={"command": "preview", "task_id": "task"},
        )
        rows = render_block(TranscriptBlock(1, 0, (OutputMargin(renderer.render_result(ctx), 2),), {}), width)
        outputs.append(["".join(value for _, value in row) for row in rows])
    assert outputs[0] == outputs[1]


def test_ansi_preview_copy_matches_visible_text_and_never_restores_hidden_tail():
    from austere.tui.console import OutputMargin
    from austere.tui.transcript.copy_map import render_copy_layout
    from austere.tui.transcript.model import TranscriptBlock
    from austere.tui.transcript.render import render_block

    raw = "\x1b[32m" + "visible words " * 10 + "HIDDEN\x1b[0m"
    body = ClampedOutput(raw, max_lines=2, ansi_output=True)
    block = TranscriptBlock(1, 0, (OutputMargin(body, 2),), {})
    layout = render_copy_layout(block, 24)
    assert layout.rows == render_block(block, 24)
    copied = layout.extract((0, 0), (len(layout.rows) - 1, 1000))
    assert "HIDDEN" not in copied and "\x1b" not in copied
    assert "visible words" in copied


def test_ansi_output_is_opt_in_not_applied_to_file_details():
    from austere.tui.blocks.execution_details import ExecutionDetails
    from austere.tui.tools import get_renderer

    raw = "\x1b[32mliteral file data"
    details = ExecutionDetails(Text("file"), "", raw, chunks=(raw,), ready=True)
    assert details.parts()[1].body.plain == raw
    assert ClampedOutput(raw, max_lines=4).lines == [raw]
    for name in ("read_file", "write_file", "web_fetch", "explore", "bash_kill", "shell_kill"):
        assert not get_renderer(name).ansi_output


@pytest.mark.parametrize(
    "payload",
    ["x" * 100000, "\x1b[31mx" * 10000, "\x1b]52;" + "x" * 100000],
    ids=["plain", "sgr", "unfinished-osc"],
)
def test_decoder_checks_cancellation_inside_large_inputs(payload):
    from austere.tui.transcript.copy_map import CopyCancelled

    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise CopyCancelled

    with pytest.raises(CopyCancelled):
        OutputDecoder(check=check).feed(payload)
    assert calls == 2


def test_non_tty_output_cannot_forward_input_terminal_commands():
    from austere.tui.console import create_console
    from austere.tui.tools import ToolRenderContext, get_renderer

    output = StringIO()
    console = create_console(file=output, width=80, force_terminal=True)
    raw = "\x1b[2J\x1b]52;c;bad\x07\x1b]8;;https://example.org\x1b\\label\x1b]8;;\x1b\\"
    ctx = ToolRenderContext("bash", status="ok", result_text=raw)
    console.print(get_renderer("bash").render_result(ctx))
    assert "label" in output.getvalue()
    assert "\x1b[2J" not in output.getvalue() and "\x1b]" not in output.getvalue()
