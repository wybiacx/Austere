"""运行中工具的实时尾巴。

版式镜像提交后的 merged 结果块，所以 live → committed 的交接不会重排：脉动的
● + 工具名作头，运行中的命令自成一行（第 4 列，宽度与 transcript 对齐），输出
挂在同一列的 ⎿ 下面。
"""

from __future__ import annotations

from austere.app.frontend import SUBAGENT_TOOL_NAME
from austere.tui.blocks import ClampedCommand
from austere.tui.console import OUTPUT_MARGIN_COLUMNS, get_console
from austere.tui.display import ToolTail
from austere.tui.layout import display_tool_name, format_turn_duration, truncate
from austere.tui.layout.ansi import clip_output_line, output_lines
from austere.tui.live.animation import _pulse_bullet_fragment
from austere.tui.live.head import _live_head, _tool_count_segments
from austere.tui.stream import format_subagent_action
from austere.tui.theme import GLYPHS
from austere.tui.tools import get_renderer
from austere.tui.transcript.model import TranscriptBlock
from austere.tui.transcript.render import render_block

# Columns the committed transcript reserves around the command text: 2 left +
# 2 right output margins plus a 2-column Padding indent. The live tail renders
# the command through the SAME ClampedCommand at (console width − this), so the
# live and committed command wrap/truncate identically (no reflow on handoff).
_COMMITTED_COMMAND_INSET = 6


def _clamped_command_lines(command: str, max_lines: int) -> list[str]:
    # Render the running identifier line through the SAME ClampedCommand
    # primitive the committed transcript uses, at the SAME available width, with
    # the SAME line budget and via the SAME console — so it wraps and truncates
    # identically, even on a narrow terminal or with wide characters. Extracting
    # the rendered text guarantees the live→committed handoff is byte-for-byte,
    # no reflow. The width cap (COMMAND_MAX_WIDTH, D54) applies inside the
    # primitive, so it holds here too.
    console = get_console()
    inner = max(1, console.width - _COMMITTED_COMMAND_INSET)
    options = console.options.update(width=inner, max_width=inner)
    lines = console.render_lines(ClampedCommand(command, max_lines=max_lines), options, pad=False)
    return ["".join(segment.text for segment in line).rstrip() for line in lines]


def _tool_tail_rows(tail: ToolTail, elapsed: float) -> list[list[tuple[str, str]]]:
    # Mirror the committed merged-result grammar so the live→committed handoff
    # never reflows: a pulsing ● + tool name in the head, the running command on
    # its own line (col 4, width-matched to the transcript), then output hung
    # under a ⎿ at the SAME column (col 4). The transcript later replaces the
    # pulse ● with a solid green/red bullet in place. stdout and stderr render
    # identically — no "[stderr]" marker, no distinct color.
    #
    # `elapsed` is THIS TOOL's clock, not the turn's: the question a running
    # command raises is how long IT has been going, and the spinner row below
    # already answers the other one.
    branch = GLYPHS["sub_item"]
    width = get_console().width
    # Neither an identifier line nor a head suffix (non-merged streaming tool):
    # keep the legacy `<tool> · output` head so a box whose head would otherwise
    # be the bare tool name still says what it is showing.
    said_what = bool(tail.command or tail.head_suffix)
    head = _live_head(
        display_tool_name(tail.name),
        tail.head_suffix,
        ([] if said_what else ["output"]) + _tool_count_segments(tail.tool_calls) + [format_turn_duration(elapsed)],
        max(1, width - OUTPUT_MARGIN_COLUMNS),
    )
    head_gutter = [_pulse_bullet_fragment(elapsed), ("", " ")]

    rows: list[list[tuple[str, str]]] = [[*head_gutter, ("class:toolbar.tool.line", head)]]
    if tail.command:
        # The identifier lives on its own line(s) so the ⎿ below hangs under it
        # like the committed block. The line budget comes from the renderer that
        # owns the committed block, so the two cannot disagree.
        for command_line in _clamped_command_lines(tail.command, get_renderer(tail.name).live_context_max_lines):
            rows.append([("", "    "), ("class:toolbar.tool.line", command_line)])

    # An exploration streams its sub-run's TOOL CALLS, not raw output — the only
    # live stream that does — so its lines take the same grammar the main agent
    # gives its own reads. Gated on the tool, never on the line's shape: another
    # tool's stdout may legitimately contain the same glyph.
    subagent_trail = tail.name == SUBAGENT_TOOL_NAME
    styled = tail.styled_lines
    if styled is None and get_renderer(tail.name).ansi_output:
        styled = tuple(output_lines(tail.lines))
    for index, line in enumerate(tail.lines):
        if styled is not None:
            clipped = clip_output_line(styled[index], width - 6)
            rendered = render_block(TranscriptBlock(0, 0, (clipped,), {}), max(1, width - 6))
            fragments = [
                (f"class:toolbar.tool.line {style}".strip(), value) for row in rendered for style, value in row
            ]
            prefix = [("", "    "), ("class:toolbar.tool.line", f"{branch} ")] if index == 0 else [("", "      ")]
            rows.append([*prefix, *fragments])
            continue
        if subagent_trail:
            line = format_subagent_action(line)
        # Raw output is ONE block: the ⎿ connector at col 4 on its first line,
        # continuations aligned two cells in (col 6). A sub-run's lines are not
        # one block — each is a separate tool call — so each carries its own
        # connector, the shape the read overlay and the expanded `subagent`
        # group already give those very calls. Neither has a length bound, so both clip like
        # the rest of the region rather than dying at the edge.
        if subagent_trail or index == 0:
            rows.append([("", "    "), ("class:toolbar.tool.line", truncate(f"{branch} {line}", width - 4))])
        else:
            rows.append([("", "      "), ("class:toolbar.tool.line", truncate(line, width - 6))])
    return rows
