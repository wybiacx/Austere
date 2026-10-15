"""后台派生任务注册表:spawn 即返,完成经 runtime-reminder 通知主 agent。

对标 shell/background.py 的单一 drain 源纪律(peek 无副作用 + mark 置位),
但作为 per-runtime 实例由 AgentRuntimeV2 直接持有而非进程级全局:runtime
需要句柄做 peek/mark/close,SDK 场景下多个 runtime 也互不污染。

生命周期语义:用户 stop 只取消主 turn 的 task,这里 create_task 出的顶层
任务不在那棵取消树上,天然存活;取消只由 subagent_kill / clear_history /
runtime.close() 驱动。任务与答案文件都不跨进程存活(resume 由 runtime 的
lost-subagent notice 兜底)。
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
import uuid
from collections import deque
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from austere.core.runtime.event import Event, EventKind
from austere.core.tools.implementations.subagent.contracts import (
    SubagentExecutor,
    SubagentOutcome,
    SubagentRequest,
)
from austere.core.tools.implementations.subagent.tool import outcome_to_text, progress_action

if TYPE_CHECKING:
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

logger = logging.getLogger(__name__)

SubagentTaskStatus = Literal["running", "completed", "killed"]

# kill 收尾等待上限:超过即让模型稍后重试(对标 bash kill 的重试语义)。
_KILL_SETTLE_SECONDS = 5.0

_RECENT_ACTIONS = 6

# 终态且已通知的骨架记录保留是为了 kill 的 already-completed/no-such-task 区分
# 与重复通知抑制,但长会话不能无界累积(rows_for_display 每帧全量遍历)。超过
# 上限按 spawn 顺序剪最旧;running 与 completed-未通知的记录绝不剪。
_MAX_TERMINAL_RECORDS = 64


@dataclass
class _SubagentTask:
    task_id: str
    task_brief: str
    # Run that spawned the task. Empty when spawned outside a tool execution
    # context (direct embedding/tests); such tasks stay unrestricted and skip
    # answer persistence (no run directory to land in).
    owner_run_id: str
    handle: asyncio.Task | None = None
    status: SubagentTaskStatus = "running"
    outcome: SubagentOutcome | None = None
    # Whether completion has reached the agent's context (reminder appended)
    # or become moot (killed). In-process only, like the registry itself.
    notified: bool = False
    latest_action: str = ""
    # The last few actions, newest last, for a frontend detail view; bounded so
    # a long-running subagent does not grow the registry.
    recent_actions: deque[str] = field(default_factory=lambda: deque(maxlen=_RECENT_ACTIONS))
    tool_calls: int = 0
    started_monotonic: float = field(default_factory=time.monotonic)
    # Set by the first kill that observes the task actually settled; it owns
    # the kill (and its notice). Concurrent or later kills (model vs. user)
    # report it as already killed. An unconfirmed (settling) kill claims
    # nothing, so a retry that sees the end can still report it.
    kill_reported: bool = False


@dataclass(frozen=True)
class SubagentTaskCompletion:
    """Snapshot of one completed-but-unnotified task (peek payload)."""

    task_id: str
    task_brief: str
    outcome: SubagentOutcome


@dataclass(frozen=True)
class SubagentKillResult:
    """Outcome of a kill request, classified for callers that must act on it.

    `message` is the model-facing text the subagent_kill tool returns
    verbatim; the user-kill path branches on `status` (killed/settling stash
    a notice, the rest do not) instead of parsing prose.
    """

    status: Literal["killed", "already_killed", "settling", "already_completed", "not_found", "not_owner"]
    message: str
    task_brief: str = ""


@dataclass(frozen=True)
class SubagentTaskRow:
    """Display snapshot of one task for frontend subagent displays."""

    task_id: str
    status: SubagentTaskStatus
    task_brief: str
    latest_action: str
    elapsed_seconds: float
    # 到目前为止已经开始的工具调用数(TOOL_CALL_STARTED,含被拒的)。0 = 子
    # agent 还在第一次 LLM 调用里,前端此时不显示这一段。
    tool_calls: int = 0
    # 最近几条动作(旧在前、新在后),供前端详情页;latest_action 即其最后一条。
    recent_actions: tuple[str, ...] = ()


class SubagentTaskRegistry:
    """Background subagent tasks: spawn-and-return with completion draining."""

    def __init__(
        self,
        *,
        executor: SubagentExecutor,
        output_store: SubagentOutputStore,
        max_concurrent: int,
    ) -> None:
        self._executor = executor
        self._output_store = output_store
        self._max_concurrent = max_concurrent
        self.tasks: dict[str, _SubagentTask] = {}
        self._completion_listener: Callable[[SubagentTaskCompletion], None] | None = None
        self._progress_listener: Callable[[Event], None] | None = None

    @property
    def max_concurrent(self) -> int:
        return self._max_concurrent

    # -- spawn / run ---------------------------------------------------------

    def spawn(self, request: SubagentRequest, *, owner_run_id: str, task_brief: str) -> str | None:
        """Start a background task; returns its id, or None at the concurrency cap.

        Runs on the event loop with no awaits between the capacity check and
        create_task, so check-and-claim is atomic even for a batch of spawns.
        """
        self._prune_terminal_records()
        running = sum(1 for task in self.tasks.values() if task.status == "running")
        if running >= self._max_concurrent:
            return None
        record = _SubagentTask(
            task_id=uuid.uuid4().hex[:12],
            task_brief=task_brief,
            owner_run_id=owner_run_id,
        )
        # 全新 contextvars.Context:后台任务绝不继承 spawn 那次调用的
        # ToolExecutionContext,否则子 run 的流式发射会写进 spawn 返回后
        # 已失效的父 stream_sink(emit_tool_output_delta 读到 None 即 no-op)。
        record.handle = asyncio.get_running_loop().create_task(
            self._run(record, request),
            name=f"austere-subagent-{record.task_id}",
            context=contextvars.Context(),
        )
        # _run 的 CancelledError 分支只覆盖已开始执行的任务;还没轮到首次
        # 调度就被取消的任务(spawn 后立即 close/clear)由这个兜底对账。
        record.handle.add_done_callback(lambda _handle, record=record: self._mark_killed_if_unfinished(record))
        self.tasks[record.task_id] = record
        self._emit_progress(record, "spawned", f"spawned: {task_brief}")
        return record.task_id

    async def _run(self, record: _SubagentTask, request: SubagentRequest) -> None:
        try:
            outcome = await self._executor(request, on_event=self._forward_progress(record))
        except asyncio.CancelledError:
            # kill/close 路径:executor 的 finally 已关闭子 runtime。
            record.status = "killed"
            record.notified = True
            self._emit_progress(record, "killed", "killed")
            raise
        except Exception as exc:
            # 后台任务没有 await 链可以冒泡,任何执行器缺陷都必须折叠成
            # error 结局,否则任务无声消失、模型永远等不到通知。
            logger.warning("background subagent task %s crashed", record.task_id, exc_info=True)
            outcome = SubagentOutcome(
                status="error",
                answer="",
                failure_reason=f"{type(exc).__name__}: {exc}",
            )
        self._finish(record, outcome)

    def _finish(self, record: _SubagentTask, outcome: SubagentOutcome) -> None:
        # 顺序契约:先落盘 → 再置态 → 最后响铃。通知(经 peek 可见)一旦
        # 发出,里面引用的 austere://subagent/ URI 必须已经可解析。
        if record.owner_run_id:
            try:
                self._output_store.write_text(record.owner_run_id, record.task_id, outcome_to_text(outcome))
            except Exception:
                # reminder builder 会因文件缺失退化为内联更多正文,通知照发。
                logger.warning("failed to persist subagent answer for task %s", record.task_id, exc_info=True)
        record.outcome = outcome
        record.status = "completed"
        if record.notified:
            # Marked moot before settling (kill timeout, run switch, close
            # abandonment — the cancel was swallowed): this completion can
            # never be drained. The answer file (if any) landed above for a
            # later resume of the owner run; the body must not linger in
            # memory and the doorbell must not ring for it.
            record.outcome = None
            self._emit_progress(record, "finished", f"finished: {outcome.status}")
            return
        self._emit_progress(record, "finished", f"finished: {outcome.status}")
        listener = self._completion_listener
        if listener is not None:
            try:
                listener(
                    SubagentTaskCompletion(
                        task_id=record.task_id,
                        task_brief=record.task_brief,
                        outcome=outcome,
                    )
                )
            except Exception:
                logger.debug("subagent completion listener failed", exc_info=True)

    # -- notification drain (peek + mark) ------------------------------------

    def pending_completion_notifications(self, run_id: str) -> tuple[SubagentTaskCompletion, ...]:
        """Completed-but-unnotified tasks visible to ``run_id`` (pure peek).

        Ownership mirrors the bash registry: tasks with an empty owner stay
        unrestricted.
        """
        pending: list[SubagentTaskCompletion] = []
        for record in list(self.tasks.values()):
            if record.notified or record.status != "completed" or record.outcome is None:
                continue
            if record.owner_run_id and record.owner_run_id != run_id:
                continue
            pending.append(
                SubagentTaskCompletion(
                    task_id=record.task_id,
                    task_brief=record.task_brief,
                    outcome=record.outcome,
                )
            )
        return tuple(pending)

    def mark_notified(self, task_ids: Iterable[str]) -> None:
        wanted = set(task_ids)
        for record in self.tasks.values():
            if record.task_id in wanted:
                record.notified = True
                # The outcome held the full answer text; once notified it is
                # both on disk (output store) and in the agent's context, so
                # only the record skeleton stays — long sessions must not
                # accumulate answer bodies in memory.
                record.outcome = None
        self._prune_terminal_records()

    # -- kill / shutdown -----------------------------------------------------

    async def kill(self, task_id: str, *, caller_run_id: str) -> SubagentKillResult:
        record = self.tasks.get(task_id)
        if record is None:
            return SubagentKillResult("not_found", f"no such subagent task: '{task_id}'")
        # Fail-closed like the bash registry's _check_task_owner: an owned
        # task requires the caller to PROVE ownership — an empty caller (no
        # tool execution context) cannot, and is refused. This is what makes
        # the tool's zero-approval registration honest.
        if record.owner_run_id and record.owner_run_id != caller_run_id:
            return SubagentKillResult(
                "not_owner",
                f"subagent task '{task_id}' belongs to another run; refusing to kill it",
                task_brief=record.task_brief,
            )
        if record.status == "completed":
            suffix = "" if record.notified else "; its completion notification is on the way"
            return SubagentKillResult(
                "already_completed",
                f"subagent task '{task_id}' already completed{suffix}",
                task_brief=record.task_brief,
            )
        if record.status == "killed" or record.handle is None:
            return SubagentKillResult(
                "already_killed",
                f"[killed subagent task '{task_id}'] (already terminated)",
                task_brief=record.task_brief,
            )
        record.handle.cancel()
        # asyncio.wait 不取消、不冒泡任务结果,按 done 集合判定收尾——不能用
        # wait_for:它靠 CancelledError 冒泡转 TimeoutError,任何吞取消的等待
        # 内层都会让超时分支静默变成误报成功。
        done, _ = await asyncio.wait({record.handle}, timeout=_KILL_SETTLE_SECONDS)
        if not done:
            # Not confirmed settled: keep the record so the kill can be
            # retried. The exit WAS explicitly requested, though — if the
            # executor later converts the cancel into a completion, it must
            # not come back as a completion notification (bash kill_task's
            # discipline for unconfirmed terminations). The action line keeps
            # subagent displays honest while the task hangs in teardown.
            record.notified = True
            self._emit_progress(record, "killing", "kill requested; still terminating")
            return SubagentKillResult(
                "settling",
                f"subagent task '{task_id}' is still terminating; retry subagent_kill shortly",
                task_brief=record.task_brief,
            )
        if record.status == "completed":
            # A contract-violating executor swallowed the cancel and finished
            # within the settle window: the sub-run genuinely completed, so
            # keep the completion (and its owed notification) instead of
            # rewriting it as a kill.
            return SubagentKillResult(
                "already_completed",
                f"subagent task '{task_id}' already completed; its completion notification is on the way",
                task_brief=record.task_brief,
            )
        if record.kill_reported:
            # Another caller's kill observed this ending first and owns it.
            return SubagentKillResult(
                "already_killed",
                f"[killed subagent task '{task_id}'] (already terminated)",
                task_brief=record.task_brief,
            )
        record.kill_reported = True
        record.status = "killed"
        record.notified = True
        return SubagentKillResult("killed", f"[killed subagent task '{task_id}']", task_brief=record.task_brief)

    def reconcile_for_run(self, active_run_id: str) -> None:
        """Synchronous run-switch settlement (clear_history / in-process load_run).

        Tasks that can still notify ``active_run_id`` (owner matches, or
        unrestricted empty owner) survive untouched; everything else is
        finalized (see ``_finalize_record`` for the settlement discipline).
        """
        for record in list(self.tasks.values()):
            if not record.owner_run_id or record.owner_run_id == active_run_id:
                continue
            self._finalize_record(record, cancel_action="canceled by run switch")
        self._prune_terminal_records()

    def settle_tasks_not_in(self, run_id: str, live_task_ids: Collection[str]) -> None:
        """Rollback settlement: finalize ``run_id``'s tasks whose spawn was
        rolled out of history.

        The selection is the mirror image of ``reconcile_for_run``: that one
        settles tasks owned by OTHER runs on a run switch, this one settles
        tasks owned by ``run_id`` itself whose task_id no longer appears in
        the restored history (``live_task_ids``) — in the rolled-back
        timeline they were never spawned, so nothing may deliver for them.
        Unrestricted (empty-owner) records stay untouched, and answer files
        already on disk are deliberately kept.

        Unlike reconcile this settles unconditionally (drop_unpersisted):
        reconcile's fail-open keeps an unpersisted only-copy drainable
        because cross-run owner filtering makes that safe, but here the
        owner IS the active run — "drainable" would deliver a ghost
        completion next turn into a timeline that never spawned the task.
        """
        for record in list(self.tasks.values()):
            if not record.owner_run_id or record.owner_run_id != run_id:
                continue
            if record.task_id in live_task_ids:
                continue
            self._finalize_record(record, cancel_action="canceled by rollback", drop_unpersisted=True)
        self._prune_terminal_records()

    def _finalize_record(self, record: _SubagentTask, *, cancel_action: str, drop_unpersisted: bool = False) -> None:
        """Settle one record so no future delivery can happen for it.

        Running tasks are cancelled best-effort and marked moot up front
        (their completions could never be claimed; an executor that swallows
        the cancel must not linger later as an undrained body), and
        completed-but-undrained records shed their answer body once it is
        confirmed on disk. When even the persist retry fails the in-memory
        outcome is the ONLY copy; the default keeps it drainable so the
        answer is never silently dropped (run-switch settlement: owner
        filtering already prevents wrong-run delivery, and switching back to
        the owner run delivers legitimately). ``drop_unpersisted`` discards
        it instead (rollback settlement: the user explicitly discarded the
        task's timeline, delivery would be a ghost notification, and the
        healthy persisted path delivers nothing — the degraded path must
        never deliver more than the healthy one).
        """
        if record.status == "running":
            # Moot BEFORE the cancel settles: _finish sheds the body and
            # skips the doorbell for notified records, so a swallowed
            # cancel cannot resurrect the task as a retained completion.
            record.notified = True
            if record.handle is not None:
                record.handle.cancel()
            self._emit_progress(record, "killing", cancel_action)
        elif record.status == "completed" and not record.notified:
            if not self._ensure_answer_persisted(record):
                if not drop_unpersisted:
                    return
                logger.warning(
                    "dropping the unpersisted answer of subagent task %s: persistence "
                    "keeps failing and the rolled-back timeline never spawned it",
                    record.task_id,
                )
            record.notified = True
            record.outcome = None

    def _ensure_answer_persisted(self, record: _SubagentTask) -> bool:
        """Answer on disk, or a successful retry writing it there.

        False means the in-memory outcome is the only surviving copy."""
        if record.outcome is None or not record.owner_run_id:
            return True
        if self._output_store.exists(record.owner_run_id, f"{record.task_id}.md"):
            return True
        try:
            self._output_store.write_text(record.owner_run_id, record.task_id, outcome_to_text(record.outcome))
        except Exception:
            logger.warning(
                "failed to persist subagent answer for task %s at run switch",
                record.task_id,
                exc_info=True,
            )
            return False
        return True

    def deliverable_task_ids(self, run_id: str) -> frozenset[str]:
        """Tasks that will still notify ``run_id``: running, or completed but
        not yet drained. The resume-time lost scan must never declare these
        lost — their notification arrives through the normal drain."""
        ids: set[str] = set()
        for record in self.tasks.values():
            if record.owner_run_id and record.owner_run_id != run_id:
                continue
            if record.status == "running" or (record.status == "completed" and not record.notified):
                ids.add(record.task_id)
        return frozenset(ids)

    async def aclose(self) -> None:
        records = [record for record in self.tasks.values() if record.status == "running"]
        for record in records:
            if record.handle is not None:
                record.handle.cancel()
        handles = [record.handle for record in records if record.handle is not None]
        if handles:
            # Bounded like kill(): a sub-run whose teardown hangs (or an
            # executor that swallows the cancel) must not wedge runtime.close()
            # forever — reviewer/LLM/provider shutdown still has to run. The
            # abandoned task dies with the event loop.
            _, pending = await asyncio.wait(handles, timeout=_KILL_SETTLE_SECONDS)
            if pending:
                logger.warning(
                    "%d subagent task(s) did not settle within %.0fs at close; abandoning them",
                    len(pending),
                    _KILL_SETTLE_SECONDS,
                )
        # Done callbacks run a loop tick later; settle the bookkeeping now so
        # callers observe a fully-terminated registry on return.
        for record in records:
            self._mark_killed_if_unfinished(record)

    # -- frontend surfaces ---------------------------------------------------

    def set_completion_listener(self, listener: Callable[[SubagentTaskCompletion], None] | None) -> None:
        self._completion_listener = listener

    def set_progress_listener(self, listener: Callable[[Event], None] | None) -> None:
        self._progress_listener = listener

    def rows_for_display(self, *, run_id: str | None = None) -> tuple[SubagentTaskRow, ...]:
        """Snapshot rows; with ``run_id``, only records that run can see.

        A run switch cancels other runs' tasks but they stay "running" until
        the cancel settles, so ownership — the rule kill() enforces — is what
        scopes a per-run listing.
        """
        now = time.monotonic()
        return tuple(
            SubagentTaskRow(
                task_id=record.task_id,
                status=record.status,
                task_brief=record.task_brief,
                latest_action=record.latest_action,
                elapsed_seconds=max(0.0, now - record.started_monotonic),
                tool_calls=record.tool_calls,
                recent_actions=tuple(record.recent_actions),
            )
            for record in self.tasks.values()
            if run_id is None or not record.owner_run_id or record.owner_run_id == run_id
        )

    # -- internals -----------------------------------------------------------

    def _prune_terminal_records(self) -> None:
        terminal = [task_id for task_id, record in self.tasks.items() if record.status != "running" and record.notified]
        for task_id in terminal[: max(0, len(terminal) - _MAX_TERMINAL_RECORDS)]:
            del self.tasks[task_id]

    def _mark_killed_if_unfinished(self, record: _SubagentTask) -> None:
        if record.status != "running":
            return
        record.status = "killed"
        record.notified = True
        self._emit_progress(record, "killed", "killed")

    def _forward_progress(self, record: _SubagentTask) -> Callable[[Event], None]:
        def forward(event: Event) -> None:
            # 直接判事件类型,不依赖 progress_action 是否为它产出了一行文案:
            # 计数与展示文案是两件事,前者不该随后者的措辞分支漂移。
            if event.kind == EventKind.TOOL_CALL_STARTED:
                record.tool_calls += 1
            line = progress_action(event)
            if line is not None:
                self._emit_progress(record, line[0], line[1])

        return forward

    def _emit_progress(self, record: _SubagentTask, phase: str, action: str) -> None:
        if action:
            record.latest_action = action
            record.recent_actions.append(action)
        listener = self._progress_listener
        if listener is None:
            return
        event = Event(
            run_id=record.owner_run_id,
            step_id="",
            node_id="",
            kind=EventKind.SUBAGENT_PROGRESS,
            payload={"task_id": record.task_id, "phase": phase, "action": action},
        )
        try:
            listener(event)
        except Exception:
            # 前端缺陷绝不能打断子 run 的 on_event 链。
            logger.debug("subagent progress listener failed", exc_info=True)
