"""三块面板行：展开的 shell 分组、展开的 subagent 分组、常驻任务列表。

前两块是**模态**的（同一时刻最多展开一个分组，输入框把行让给它），第三块是
常驻的任务清单。三者都由 `LiveRegionView` 一帧的快照喂入，渲染是纯函数。
"""

from __future__ import annotations

from rich.cells import cell_len

from austere.app.views import ShellTaskRow, SubagentPanelRow, TaskPanelRow
from austere.tui import messages
from austere.tui.console import OUTPUT_MARGIN_COLUMNS, get_console
from austere.tui.layout import LABEL_SEP, display_tool_name, format_turn_duration, truncate
from austere.tui.live.animation import _pulse_bullet_fragment
from austere.tui.live.head import _live_head, _tool_count_segments
from austere.tui.live.view import LiveRegionView
from austere.tui.stream import format_subagent_action
from austere.tui.theme import GLYPHS

# Modal task panel affordances: the armed-kill hint rides the selected row,
# the key legend takes the status row's tail while the panel replaces the
# input box.
_PANEL_KEY_HINT_KEYS = ("select", "kill", "switch", "close")


def _kill_confirm_hint() -> str:
    return f"{LABEL_SEP}{messages.hint('live.panel.kill_hint')}"


def _panel_keys_hint() -> str:
    """状态栏尾部的面板键位图例。不做模块级常量：那会把 locale 固化在 import
    期，D12 的来源接线一落地就失效。

    只列方向键与 `x`——图例挤在 context 量表旁边，列的是最短路径而不是全部
    绑定。共享导航约定的 hjkl 与 1-9 在 `/help` 的键位节里（D23）。
    """
    return LABEL_SEP.join(messages.hint(f"live.panel.keys.{name}") for name in _PANEL_KEY_HINT_KEYS)


_TASK_PANEL_MAX_ROWS = 4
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


def chip_panel_rows(view: LiveRegionView) -> list[list[tuple[str, str]]]:
    """The one expanded background group; nothing when none is open.

    The panel is MODAL: at most one group is expanded, and while it is
    the input box yields its rows to it (the layout filter in controls/input_app
    reads the same state). The chips themselves are the always-on
    summary; expansion is deliberately opt-in, since a session can hold
    background work for minutes and pinning it unprompted is what made
    the old always-on subagent panel crowd the prompt.
    """
    expanded = view.panel.expanded_chip
    if expanded is None:
        return []
    if expanded == "shell":
        return _shell_panel_rows(view.shell_rows, view.panel.selected_index, view.panel.kill_confirm_task_id)
    if expanded == "subagent":
        return _subagent_panel_rows(view.subagent_rows, view.panel.selected_index, view.panel.kill_confirm_task_id)
    return []


def _shell_panel_rows(
    panel: tuple[ShellTaskRow, ...],
    selected_index: int = -1,
    confirm_task_id: str | None = None,
) -> list[list[tuple[str, str]]]:
    """Expanded `shell` group: one pulsing row per running background command.

    Deliberately one row (not the subagent panel's two): a background command
    has no action stream to hang under a ⎿ — why it was started and how long
    it has been up is the whole of what the user can know without reading its
    output, and reading output is the model's channel (`bash_output`), not a
    side effect of glancing at a status panel. The row shows the call's
    explanation (the command as fallback): the command itself is already in
    the call block, and a row is one line wide. The › marker carries the
    panel's row selection; the selected row grows the kill-confirm hint
    while one is armed. The task id rides the trailing segments so a row
    can be matched against the model's own messages about the task.
    """
    if not panel:
        return []
    name = display_tool_name("bash")
    avail = max(1, get_console().width - OUTPUT_MARGIN_COLUMNS)
    rows: list[list[tuple[str, str]]] = []
    for index, row in enumerate(panel):
        selected = index == selected_index
        hint = _kill_confirm_hint() if selected and confirm_task_id == row.task_id else ""
        head_avail = max(1, avail - 2 - len(hint))
        head = _live_head(
            name,
            row.explanation or row.command,
            [row.task_id, format_turn_duration(row.elapsed_seconds)],
            head_avail,
        )
        fragments: list[tuple[str, str]] = [
            ("class:toolbar.cursor", f"{GLYPHS['menu_cursor']} ") if selected else ("", "  "),
            # Each command breathes on its own clock, like the subagent
            # blocks below and the live tool tail.
            _pulse_bullet_fragment(row.elapsed_seconds),
            ("", " "),
            ("class:toolbar.tool.line", head),
        ]
        if hint:
            fragments.append(("class:toolbar.hint", hint))
        rows.append(fragments)
    return rows


def _subagent_panel_rows(
    panel: tuple[SubagentPanelRow, ...],
    selected_index: int = -1,
    confirm_task_id: str | None = None,
) -> list[list[tuple[str, str]]]:
    """Expanded `subagent` group: one block per running background subagent,
    shaped exactly like the live tool tail — a pulsing ● head carrying the
    elapsed and the task brief, the latest action hung under a ⎿. Lives
    across turns — the tasks outlive the turn that spawned them — so it
    renders whether or not a turn is active; blocks leave when the registry
    snapshot no longer lists them as running (finished/killed). Rendering
    is pure and unconditional; whether it is on screen at all is the
    expanded-chip decision in `chip_panel_rows`.

    Each block self-labels, so there is no group header; the 12-hex task id
    stays off the row too — the panel's row selection (and the kill it
    arms) addresses a task positionally, the completion notice carries the
    id alongside the austere:// URI, and on the row it was crowding out
    the label, which is what tells two of them apart. Selection marks the
    ● head row; the ⎿ action line belongs to it visually and needs no
    marker of its own.

    The tool count is the calls the subagent has STARTED so far. The
    completion block's cost line counts the calls its model emitted, so a
    run cut off mid-batch (timeout, kill) can end above the number that
    stops here — the two are the same measure of progress, not an identity.
    """
    if not panel:
        return []
    name = display_tool_name("explore")
    width = get_console().width
    avail = max(1, width - OUTPUT_MARGIN_COLUMNS)
    rows: list[list[tuple[str, str]]] = []
    for index, row in enumerate(panel):
        if index:
            rows.append([])  # concurrent subagents read as separate blocks
        selected = index == selected_index
        hint = _kill_confirm_hint() if selected and confirm_task_id == row.task_id else ""
        trailing = [*_tool_count_segments(row.tool_calls), format_turn_duration(row.elapsed_seconds)]
        head = _live_head(name, row.task_brief, trailing, max(1, avail - 2 - len(hint)))
        fragments: list[tuple[str, str]] = [
            ("class:toolbar.cursor", f"{GLYPHS['menu_cursor']} ") if selected else ("", "  "),
            # Each subagent breathes on its own clock, so the pulse says
            # how long THIS one has been running, like the tool tail's.
            _pulse_bullet_fragment(row.elapsed_seconds),
            ("", " "),
            ("class:toolbar.tool.line", head),
        ]
        if hint:
            fragments.append(("class:toolbar.hint", hint))
        rows.append(fragments)
        if row.latest_action:
            action = f"{GLYPHS['sub_item']} {format_subagent_action(row.latest_action)}"
            rows.append([("", "      "), ("class:toolbar.tool.line", truncate(action, max(1, width - 6)))])
    return rows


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
    max_rows = _TASK_PANEL_MAX_ROWS
    if len(panel) <= max_rows:
        visible = list(panel)
    else:
        drop = len(panel) - max_rows
        visible = []
        for row in panel:
            if drop > 0 and row.status == "completed":
                drop -= 1
                continue
            visible.append(row)
        visible = visible[:max_rows]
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
