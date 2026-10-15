"""后台分组面板的视图与常驻任务清单。

展开的 shell / subagent 分组是带边框的停靠面板（D47/D48）：这里只把一帧的任务
快照组装成 `controls.panel.PanelView`——标题、图例和「给定宽度下的行」；怎么
放、怎么滚由 `controls/panel.py` 决定。常驻任务清单仍在 live region 里，紧贴
输入框。两者都由 `LiveRegionView` 一帧的快照喂入，组装是纯函数。
"""

from __future__ import annotations

from collections.abc import Sequence

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.utils import get_cwidth
from rich.cells import cell_len
from rich.text import Text

from austere.app.views import ShellTaskDetail, ShellTaskRow, SubagentPanelRow, TaskPanelRow
from austere.tui import messages
from austere.tui.console import OUTPUT_MARGIN_COLUMNS, get_console
from austere.tui.controls.frame import LegendItem
from austere.tui.controls.panel import PanelBlock, PanelView
from austere.tui.layout import LABEL_SEP, format_turn_duration, truncate
from austere.tui.layout.ansi import clip_output_line, output_lines
from austere.tui.layout.tasks import TASK_PANEL_MAX_ROWS, visible_task_rows
from austere.tui.live.animation import _pulse_bullet_fragment
from austere.tui.live.head import _tool_count_segments
from austere.tui.live.view import LiveRegionView
from austere.tui.stream import format_subagent_action
from austere.tui.theme import GLYPHS
from austere.tui.transcript.model import TranscriptBlock
from austere.tui.transcript.render import render_block

# Columns before a row's label: the selection cursor slot, the pulse and a
# space. The subagent's `⎿` line hangs at the same column, under the label,
# the way a transcript block hangs its output under the head.
_LABEL_COLUMN = 4
# Gap kept between a clipped label and the right-aligned meta.
_META_GAP = 2
_SELECTED = " class:panel.row.selected"


def _panel_legend(view: LiveRegionView) -> tuple[LegendItem, ...]:
    """Shortest path first; `esc close` last so it is the one that survives a
    narrow frame (controls/frame drops from the second-to-last backwards)."""
    names = ["select", "open", "kill"]
    if view.shell_rows and view.subagent_rows:
        names.append("switch")
    names.append("close")
    return tuple(messages.hint_item(f"live.panel.keys.{name}") for name in names)


def _panel_title(key: str, count: int) -> StyleAndTextTuples:
    return [
        ("class:frame.title", messages.text(f"live.panel.title.{key}")),
        ("class:frame.title.detail", LABEL_SEP + messages.text("live.panel.title.running", count=count)),
    ]


def _row(
    width: int,
    *,
    selected: bool,
    elapsed: float,
    label: str,
    meta: str,
    armed: bool,
) -> StyleAndTextTuples:
    """`› ● label ……… meta`. The selected row is highlighted edge to edge; an
    armed kill takes the meta slot in the warning color."""
    highlight = _SELECTED if selected else ""
    plain = highlight.strip()
    right = messages.hint("live.panel.kill_hint") if armed else meta
    right_style = "class:panel.row.armed" if armed else "class:panel.row.meta"
    right_cells = get_cwidth(right) + 1
    label_room = max(1, width - _LABEL_COLUMN - right_cells - _META_GAP)
    clipped = truncate(" ".join(label.split()), label_room)
    pulse_style, pulse = _pulse_bullet_fragment(elapsed)
    cursor = ("class:toolbar.cursor" + highlight, f"{GLYPHS['menu_cursor']} ") if selected else (plain, "  ")
    fill = width - _LABEL_COLUMN - get_cwidth(clipped) - right_cells
    return [
        cursor,
        (f"{pulse_style}{highlight}", pulse),
        (plain, " "),
        (f"class:panel.row.label{highlight}" + (" class:panel.row.focus" if selected else ""), clipped),
        (plain, " " * max(1, fill)),
        (f"{right_style}{highlight}", right),
        (plain, " "),
    ]


def _action_row(width: int, action: str, *, selected: bool) -> StyleAndTextTuples:
    highlight = _SELECTED if selected else ""
    text = truncate(f"{GLYPHS['sub_item']} {format_subagent_action(action)}", max(1, width - _LABEL_COLUMN))
    return [
        (highlight.strip(), " " * _LABEL_COLUMN),
        (f"class:panel.row.action{highlight}", text),
        (highlight.strip(), " " * max(0, width - _LABEL_COLUMN - get_cwidth(text))),
    ]


def _shell_blocks(rows: Sequence[ShellTaskRow], selected: int, armed: str | None, width: int) -> list[PanelBlock]:
    """One row per running command: why it was started (the command when no
    explanation was given) and how long it has been up. The command itself and
    the task id belong to the detail page."""
    return [
        PanelBlock(
            (
                _row(
                    width,
                    selected=index == selected,
                    elapsed=row.elapsed_seconds,
                    label=row.explanation or row.command,
                    meta=format_turn_duration(row.elapsed_seconds),
                    armed=armed == row.task_id,
                ),
            )
        )
        for index, row in enumerate(rows)
    ]


def _subagent_blocks(
    rows: Sequence[SubagentPanelRow], selected: int, armed: str | None, width: int
) -> list[PanelBlock]:
    """A head row (brief, `N tools · elapsed`) plus the latest action under a
    `⎿`. The tool count is the calls the subagent has STARTED so far; the
    completion block counts the calls its model emitted, so a run cut off
    mid-batch can end above the number that stops here."""
    blocks = []
    for index, row in enumerate(rows):
        is_selected = index == selected
        meta = LABEL_SEP.join([*_tool_count_segments(row.tool_calls), format_turn_duration(row.elapsed_seconds)])
        block = [
            _row(
                width,
                selected=is_selected,
                elapsed=row.elapsed_seconds,
                label=row.task_brief,
                meta=meta,
                armed=armed == row.task_id,
            )
        ]
        if row.latest_action:
            block.append(_action_row(width, row.latest_action, selected=is_selected))
        blocks.append(PanelBlock(tuple(block)))
    return blocks


def background_panel_view(view: LiveRegionView) -> PanelView | None:
    """The open group as a framed panel; `None` when no group is open.

    The panel is opt-in: chips are the always-on summary, and pinning minutes
    of background work unprompted is what made the old always-on subagent
    panel crowd the prompt.
    """
    key = view.panel.expanded_chip
    armed = view.panel.kill_confirm_task_id
    selected = view.panel.selected_index
    if key == "shell" and view.shell_rows:
        shells = view.shell_rows
        return PanelView(
            title=_panel_title(key, len(shells)),
            legend=_panel_legend(view),
            blocks=lambda width: _shell_blocks(shells, selected, armed, width),
            selected=selected,
        )
    if key == "subagent" and view.subagent_rows:
        subagents = view.subagent_rows
        return PanelView(
            title=_panel_title(key, len(subagents)),
            legend=_panel_legend(view),
            blocks=lambda width: _subagent_blocks(subagents, selected, armed, width),
            selected=selected,
        )
    return None


# ── detail page ─────────────────────────────────────────────────────────────

# Lines of a long command shown on the detail page before it is clipped.
_DETAIL_COMMAND_LINES = 3


def _wrap_cells(text: str, width: int, max_lines: int) -> list[str]:
    """Hard-wrap `text` at `width` cells (commands and briefs have no
    natural break points worth honoring), clipping the last line."""
    text = " ".join(text.split())
    lines: list[str] = []
    current = ""
    for char in text:
        if get_cwidth(current + char) > width:
            lines.append(current)
            current = char
        else:
            current += char
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = [*lines[: max_lines - 1], truncate("".join(lines[max_lines - 1 :]), width)]
    return lines or [""]


def _detail_header(width: int, fields: Sequence[tuple[str, str]]) -> list[StyleAndTextTuples]:
    """`label  value` rows under the frame title, labels right-aligned in a
    quiet column. The first value (the command or the brief) may take a few
    lines, the rest are one line each. Ends with one blank separator row."""
    labels = [messages.text(f"live.panel.detail.{name}") for name, _value in fields]
    column = max(get_cwidth(label) for label in labels)
    room = max(1, width - column - 2)
    rows: list[StyleAndTextTuples] = []
    for index, (label, (_name, value)) in enumerate(zip(labels, fields, strict=True)):
        lines = _wrap_cells(value, room, _DETAIL_COMMAND_LINES) if index == 0 else [truncate(value, room)]
        for line_index, line in enumerate(lines):
            gutter = label if line_index == 0 else ""
            pad = " " * (column - get_cwidth(gutter))
            rows.append([("class:panel.detail.label", pad + gutter + "  "), ("class:panel.detail.value", line)])
    rows.append([])
    return rows


def _output_blocks(lines: Sequence[str], width: int) -> list[PanelBlock]:
    """The log tail, one block per line, through the same ANSI decoder and
    clipping the live tool tail uses, rendered in one pass."""
    if not lines:
        return [PanelBlock(([("class:panel.row.meta", "  " + messages.text("live.panel.detail.no_output"))],))]
    inner = max(1, width - 2)
    # One object, newline-joined: separate objects would be printed side by
    # side, space-separated, like positional arguments to print().
    clipped = Text("\n").join(clip_output_line(line, inner) for line in output_lines(lines))
    rendered = render_block(TranscriptBlock(0, 0, (clipped,), {}), inner)
    return [
        PanelBlock(([("", "  "), *((f"class:panel.output {style}".strip(), text) for style, text in row)],))
        for row in rendered
    ]


def _detail_title(label: str, parts: Sequence[str], *, armed: bool) -> StyleAndTextTuples:
    """`label · state…`; an armed kill's confirmation goes first among the
    details, so a narrow frame clips the state rather than the warning that
    the next x kills (the frame shrinks the label before any detail)."""
    if armed:
        parts = [messages.hint("live.panel.kill_hint"), *parts]
    return [
        ("class:frame.title", " ".join(label.split())),
        ("class:frame.title.detail", "".join(LABEL_SEP + part for part in parts)),
    ]


def _detail_legend(*, running: bool) -> tuple[LegendItem, ...]:
    names = ["kill", "back"] if running else ["back"]
    return tuple(messages.hint_item(f"live.panel.keys.{name}") for name in names)


def shell_detail_view(detail: ShellTaskDetail, *, gone: bool, armed: bool) -> PanelView:
    """One background command: why and what was run, and the end of its log.

    `gone` means the registry no longer has the task (killed, or drained by
    the agent): the page keeps its last snapshot and says the task ended.
    """
    running = detail.exit_code is None and not gone
    if running:
        state = [messages.text("live.panel.title.state.running"), format_turn_duration(detail.elapsed_seconds)]
    elif detail.exit_code is not None:
        state = [messages.text("tools.result.exit_code", code=detail.exit_code)]
    else:
        state = [messages.text("live.panel.title.state.ended")]
    fields = [("command", detail.command), ("task", detail.task_id)]
    lines = detail.lines
    return PanelView(
        title=_detail_title(detail.explanation or detail.command, state, armed=armed),
        legend=_detail_legend(running=running),
        header=lambda width: _detail_header(width, fields),
        blocks=lambda width: _output_blocks(lines, width),
        # The newest output is what the user came for: keep the bottom in view.
        selected=max(0, len(lines) - 1),
        tall=True,
    )


def subagent_detail_view(row: SubagentPanelRow, *, gone: bool, armed: bool) -> PanelView:
    """One background subagent: its full brief and its last few actions."""
    if row.status in ("completed", "killed"):
        word = row.status
    else:
        word = "ended" if gone else "running"
    running = word == "running"
    state = [messages.text(f"live.panel.title.state.{word}")]
    state += [*_tool_count_segments(row.tool_calls), format_turn_duration(row.elapsed_seconds)]
    fields = [("brief", row.task_brief), ("task", row.task_id)]
    actions = row.recent_actions or ((row.latest_action,) if row.latest_action else ())

    def blocks(width: int) -> list[PanelBlock]:
        return [
            PanelBlock(
                (
                    [
                        ("", "  "),
                        (
                            "class:panel.row.action",
                            truncate(f"{GLYPHS['sub_item']} {format_subagent_action(action)}", max(1, width - 2)),
                        ),
                    ],
                )
            )
            for action in actions
        ]

    return PanelView(
        title=_detail_title(row.task_brief, state, armed=armed),
        legend=_detail_legend(running=running),
        header=lambda width: _detail_header(width, fields),
        blocks=blocks,
        selected=max(0, len(actions) - 1),
        tall=True,
    )


_TASK_PANEL_MAX_ROWS = TASK_PANEL_MAX_ROWS
_TASK_PANEL_INDENT = "  "
# 任务面板与 transcript 共用 turn-marker 词汇（D4 已裁决 live region 全
# Unicode：同一多行区域早已在跑 ●/⎿/›/盲文 spinner，原 ASCII-only 规则事实
# 已死）——✓ 完成、◐ 进行中、○ 未开始，字形一律取自 GLYPHS。
_TASK_PANEL_GLYPHS = {
    "completed": ("class:toolbar.done", GLYPHS["done"]),
    "in_progress": ("class:toolbar.running", GLYPHS["running"]),
    "pending": ("class:toolbar.status", GLYPHS["pending"]),
}
# 三个状态字形同宽（1 cell）才能让主体列对齐；取 max 让换 token 时对不齐
# 立刻可见（宽度不一时最宽者决定主体列）。
_TASK_PANEL_GLYPH_CELLS = max(cell_len(glyph) for _, glyph in _TASK_PANEL_GLYPHS.values())


def task_panel_rows(panel: tuple[TaskPanelRow, ...]) -> list[list[tuple[str, str]]]:
    """Pinned task list rendered above the input; empty when there are none.

    Carries the same left margin as committed transcript blocks so the panel
    aligns with the rest of the output instead of hugging the left edge.
    """
    if not panel:
        return []
    margin = " " * OUTPUT_MARGIN_COLUMNS
    # Preserve the task list's natural order. Only when the roster overflows
    # the row cap do completed tasks get folded away — dropping the
    # earliest-completed ones first so the remaining tasks keep their
    # relative order and unfinished work stays visible.
    visible = visible_task_rows(panel)
    # margin + indent + "✓ " — where a subject starts, so it clips against
    # what is actually left of the line (the subject is model-authored and
    # uncapped, and this region does not wrap).
    subject_indent = OUTPUT_MARGIN_COLUMNS + len(_TASK_PANEL_INDENT) + _TASK_PANEL_GLYPH_CELLS + 1
    subject_room = max(1, get_console().width - subject_indent)
    rows: list[list[tuple[str, str]]] = []
    for row in visible:
        style, glyph = _TASK_PANEL_GLYPHS.get(row.status, ("class:toolbar.status", GLYPHS["pending"]))
        if row.status == "in_progress":
            subject_style = "class:toolbar.value"
        elif row.status == "completed":
            subject_style = "class:toolbar.status strike"
        else:
            subject_style = "class:toolbar.status"
        rows.append(
            [
                ("", margin + _TASK_PANEL_INDENT),
                (style, f"{glyph} "),
                (subject_style, truncate(row.subject, subject_room)),
            ]
        )
    remaining = len(panel) - len(visible)
    if remaining > 0:
        more = messages.text("live.more", count=remaining)
        rows.append([("", margin + _TASK_PANEL_INDENT), ("class:toolbar.status", more)])
    return rows
