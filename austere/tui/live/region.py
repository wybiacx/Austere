"""live region 的行序装配与惰性空行协议。

区域自上而下：瞬态执行块（工具尾巴 / 只读浮层 / web 浮层，然后 spinner 行）浮在
最上面；展开的后台分组与常驻任务面板贴着输入框坐在最下面。哪些行存在由
`LiveRegionView` 决定，块与块之间的空行由这里决定。

「惰性空行协议」的这一端：区域是 scrollback 之后的**下一个渲染方**，所以当
scrollback 以非空行结尾（工具行 / 正文 / 用户回显）时，它自己补上那个前导空行。
"""

from __future__ import annotations

from austere.tui.display import get_display
from austere.tui.live.animation import _execution_row
from austere.tui.live.overlays import _read_batch_rows, _web_activity_rows
from austere.tui.live.panels import chip_panel_rows, task_panel_rows
from austere.tui.live.tool_tail import _tool_tail_rows
from austere.tui.live.view import LiveRegionView


def exec_region(view: LiveRegionView, *, retained: bool = False) -> list[tuple[str, str]]:
    """Retained sessions keep only the explicitly opened background panel here.

    Standalone controls retain the legacy tool-tail/spinner/task presentation.

    The volatile execution block (tool-output tail then spinner) floats at
    the top; the pinned task panel (when there are tasks) sits at the bottom
    hugging the input box across the whole session. The spinner/tail rows
    exist only while a turn is executing; the done marker is printed to
    scrollback by TerminalAdapter._end_turn().
    """
    if retained:
        rows = chip_panel_rows(view)
        return [fragment for index, row in enumerate(rows) for fragment in ([("", "\n")] if index else []) + row]
    rows: list[list[tuple[str, str]]] = []
    if view.turn_active:
        status = get_display().status_line()
        label = status.label if status is not None else "working"
        kind = status.kind if status is not None else None
        elapsed = view.turn_elapsed
        tail = get_display().tool_tail()
        if tail is not None:
            # The tail runs on the TOOL's clock (DisplayManager times each
            # entry into tool_output mode); the spinner below keeps the
            # turn's. Two clocks answering two different questions — how
            # long this command has run, and how long the turn has. A tail
            # exists only in tool_output mode, which is exactly when
            # status_line() reports that mode's elapsed.
            rows.extend(_tool_tail_rows(tail, status.elapsed if status is not None else elapsed))
            rows.append([])  # blank line between the tool output and the spinner row
        read_batch = get_display().read_batch_view()
        if read_batch is not None:
            rows.extend(_read_batch_rows(read_batch, elapsed))
            rows.append([])  # blank line between the read overlay and the spinner row
        web_activity = get_display().web_activity_view()
        if web_activity is not None:
            rows.extend(_web_activity_rows(web_activity, elapsed))
            rows.append([])  # blank line between the web overlay and the spinner row
        rows.append(_execution_row(label, elapsed))
        # The live region is "the next renderer" in the lazy-gap protocol:
        # it supplies its own leading blank exactly when scrollback ends
        # blank-less (tool line / text / user echo). thinking/streaming keep
        # an unconditional blank — their transcript state can lag a beat
        # behind the deferred markdown flush — but ONLY when the spinner is
        # the top live row. With an overlay (tool tail / read batch / web)
        # above it, the overlay is what abuts the transcript and commits via
        # the lazy-gap protocol, so its leading gap follows owes() alone;
        # forcing a blank there stacks a second one on the real blank a
        # streaming hide() already left in scrollback.
        has_overlay = tail is not None or read_batch is not None or web_activity is not None
        force_spinner_blank = not has_overlay and kind in ("thinking", "streaming")
        if force_spinner_blank or get_display().owes_transcript_gap():
            rows.insert(0, [])
    chip_rows = chip_panel_rows(view)
    if chip_rows:
        if rows or get_display().owes_transcript_gap():
            # The panel is its own block, like the overlays above the
            # spinner. With no rows above it, it is "the next renderer" in
            # the lazy-gap protocol: the turn marker ends blank-less right
            # above it, and gluing the panel onto it would read as part of
            # the marker.
            rows.append([])
        rows.extend(chip_rows)
    task_rows = task_panel_rows(view.task_panel)
    if task_rows:
        if chip_rows:
            rows.append([])
        rows.extend(task_rows)
    if not rows:
        # Nothing to show, but the input box below is still "the next
        # renderer" in the lazy-gap protocol: when scrollback ends
        # blank-less (a screen just printed, a tool line just landed), an
        # empty region would glue the prompt onto it. One blank row is the
        # region's whole contribution then.
        return [] if not get_display().owes_transcript_gap() else [("", "")]
    fragments: list[tuple[str, str]] = []
    for index, row in enumerate(rows):
        if index:
            fragments.append(("", "\n"))
        fragments.extend(row)
    return fragments
