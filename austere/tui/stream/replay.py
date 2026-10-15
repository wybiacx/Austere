"""回放的编排：把录制或合成的事件喂回 live 事件流，非事件条目交给 screens 的打印器。

层级上它在 `events` / `display` / `screens` 之上——三者都是它的依赖。回放不是
一块屏，而是一次编排：事件条目走的是 live 那条完全相同的分发路径（同一批
handler、同一套持有块与批次），所以「一块内容长什么样」由 screens 决定，
「什么时候把哪一条喂进去、谁先封口」由这里决定。

放在这里而不是 `screens/replay.py`，是因为反过来就成环：事件流要打通知气泡
（`print_wake_notice` / `print_info`），屏又要驱动事件流，两边曾各用一处函数内
import 把这条环藏起来。驱动上移后依赖恢复单向：replay → dispatch → screens。
本文件由 `tui/replay.py` 并入（它是「事件 → 块」的编排，与本包同族）。
"""

from __future__ import annotations

from austere.app.replay import ReplayApprovedPlan, ReplayEvent, ReplaySummary, ReplayUserPrompt, ReplayView
from austere.tui.display import get_display
from austere.tui.screens import (
    print_replayed_approved_plan,
    print_replayed_summary,
    print_replayed_user_prompt,
)
from austere.tui.stream.dispatch import (
    commit_pending_tool_blocks,
    flush_event_stream_v2,
    on_event_v2,
    reset_event_stream_v2,
)
from austere.tui.stream.state import get_event_stream_state


def print_run_replay(view: ReplayView) -> None:
    """Redraw a run through the live event stream (D51): one rendering path,
    so a resumed or rolled-back conversation reads the way it did live."""
    _print_event_replay(view)


def _print_event_replay(view: ReplayView) -> None:
    reset_event_stream_v2()
    # A replay redraws the run from its first turn: the word the last marker
    # on screen happened to use says nothing about the run's own first turn.
    get_event_stream_state().last_done_word = None

    for entry in view.entries:
        if not isinstance(entry, ReplayEvent):
            # 这些块直接打印、不过事件流,而事件流可能正攥着一个未封口的块
            # (held call / spawn 折叠 / 读批次)。先封口,否则它会落到这条
            # 直接打印的下面——跨 turn 时就是落到下一轮的用户提示下面。
            commit_pending_tool_blocks()
        if isinstance(entry, ReplayUserPrompt):
            get_display().hide()
            print_replayed_user_prompt(entry.text, steer=entry.steer)
        elif isinstance(entry, ReplayApprovedPlan):
            get_display().hide()
            print_replayed_approved_plan(entry.text)
        elif isinstance(entry, ReplayEvent):
            on_event_v2(entry.event)
        elif isinstance(entry, ReplaySummary):
            get_display().hide()
            print_replayed_summary(entry.text)

    flush_event_stream_v2()
    get_display().hide()
