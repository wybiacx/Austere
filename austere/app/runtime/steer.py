"""进程内 steer：用户在回合运行中补充的指示。

steer 是真实的 user 消息，在当前回合的下一个安全边界写入 history，不开新回合、
不建 turn_start checkpoint、不重置计划状态。它不持久化：只在当前运行实例的进程
内待处理，回合结束（含 stop、出错、审批取消）时未写入的部分退回给前端。

所有调用都在事件循环线程上同步执行：前端接收（``accept``）与引擎边界检查
（``boundary``）之间不会并发，"检查待处理"与"关闭接收"在同一次同步调用里完成。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from austere.core.context import PendingReminders, ReminderDisplayEvent, inject_reminders, inject_user_message
from austere.core.llm import LLMMessage, TextBlock
from austere.core.orchestration import InputBoundary
from austere.core.runtime import Event, EventKind, Run, clear_compact_completed, is_user_stop_requested

if TYPE_CHECKING:
    from austere.app.runtime.reminders import ReminderService

# Steps that do not reflect how the turn's work ended: the pause bookkeeping
# node and the context gate.
_BOOKKEEPING_NODES = frozenset({"human", "gate"})


@dataclass(frozen=True)
class SteerTicket:
    id: str
    text: str


class SteerInbox:
    """Pending steer for the running turn; open only while a react turn runs."""

    def __init__(self) -> None:
        self._pending: list[SteerTicket] = []
        self._accepting = False

    @property
    def accepting(self) -> bool:
        return self._accepting

    def open(self) -> None:
        self._accepting = True

    def close(self) -> None:
        self._accepting = False

    def accept(self, text: str) -> SteerTicket | None:
        """Queue ``text`` for the running turn; None once acceptance closed."""
        if not self._accepting:
            return None
        ticket = SteerTicket(id=uuid.uuid4().hex, text=text)
        self._pending.append(ticket)
        return ticket

    def drain(self) -> tuple[SteerTicket, ...]:
        """Close acceptance and take every steer that never reached history."""
        self.close()
        tickets, self._pending = tuple(self._pending), []
        return tickets

    def boundary(
        self,
        reminders: ReminderService,
        run: Run,
        boundary: InputBoundary,
        *,
        on_event: Callable[[Event], None] | None = None,
    ) -> bool:
        """GraphEngine input boundary: inject pending steer, or close acceptance.

        Returns True only when steer landed at ``before_pause`` (the engine
        then continues the same turn). ``before_pause`` and ``closing`` that
        inject nothing close acceptance in the same synchronous call, so a
        later ``/steer`` is answered as "turn closed" instead of stranding.
        """
        closes = boundary in ("before_pause", "closing")
        if (
            boundary == "closing"
            or run.state.pending_tool_calls
            or is_user_stop_requested(run.state)
            or (boundary == "before_pause" and _approval_canceled(run))
            or not self._pending
        ):
            # An approval canceled back to the user ends the turn like a stop:
            # pending steer is returned to the input box, not injected.
            if closes:
                self.close()
            return False
        tickets, self._pending = self._pending, []
        # New input adds fresh compactable material, same rule as begin_turn:
        # a steer landing right behind a summary must not make the gate read
        # "the last compaction could not shrink the context" and skip a
        # compaction that now can make progress.
        clear_compact_completed(run.state)
        display = reminders.run_scope_display(on_event)
        for ticket in tickets:
            inject_user_message(
                run.history,
                LLMMessage(role="user", content=[TextBlock(ticket.text)]),
                run_id=run.id,
                steer=True,
                display_event=ReminderDisplayEvent(
                    kind=EventKind.USER_STEERED.value,
                    payload={"steer_id": ticket.id, "text": ticket.text},
                ),
                display=display,
            )
        # One time reminder behind the whole steer batch, written to the same
        # run as the steer; the guard above guarantees a closed tool batch.
        time_reminders = reminders.time_context_reminders()
        if time_reminders:
            inject_reminders(
                run.history,
                PendingReminders(time_reminders),
                run_id=run.id,
                batch_open=False,
                display=display,
            )
        return True


def _approval_canceled(run: Run) -> bool:
    last = next((step for step in reversed(run.state.steps) if step.node_id not in _BOOKKEEPING_NODES), None)
    return last is not None and last.output.outcome == "approval_canceled"
