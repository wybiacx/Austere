"""SubagentTaskRegistry:后台派生任务的生命周期、drain 纪律与隔离契约。"""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from austere.core.persistence.subagent_outputs import SubagentOutputStore
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.flow.execution_context import (
    ToolExecutionContext,
    get_tool_execution_context,
    reset_tool_execution_context,
    set_tool_execution_context,
)
from austere.core.tools.implementations.subagent.background import (
    _RECENT_ACTIONS,
    SubagentTaskRegistry,
    _SubagentTask,
)
from austere.core.tools.implementations.subagent.contracts import SubagentOutcome, SubagentRequest

RUN_ID = "run-1"


def _request(task: str = "map the code") -> SubagentRequest:
    return SubagentRequest(task=task, expected_output="anchors")


def _outcome(answer: str = "paths.py:88 resolves") -> SubagentOutcome:
    return SubagentOutcome(status="completed", answer=answer)


class _GatedExecutor:
    """Fake executor whose completion the test controls via an event."""

    def __init__(self, outcome: SubagentOutcome | None = None):
        self.release = asyncio.Event()
        self.outcome = outcome or _outcome()
        self.observed_tool_context: list[object] = []
        self.on_events: list[Event] = []

    async def __call__(self, request, *, on_event=None):
        self.observed_tool_context.append(get_tool_execution_context())
        if on_event is not None:
            on_event(
                Event(
                    run_id="sub",
                    step_id="",
                    node_id="tools",
                    kind=EventKind.TOOL_CALL_STARTED,
                    payload={"name": "read_file", "arguments": {"path": "a.py"}},
                )
            )
        await self.release.wait()
        return self.outcome


def _registry(tmp_path, executor, *, max_concurrent: int = 4) -> SubagentTaskRegistry:
    return SubagentTaskRegistry(
        executor=executor,
        output_store=SubagentOutputStore(tmp_path / "runs"),
        max_concurrent=max_concurrent,
    )


@pytest.mark.asyncio
async def test_spawn_complete_peek_mark_lifecycle(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)

    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map the code")
    assert task_id is not None
    assert registry.pending_completion_notifications(RUN_ID) == ()

    executor.release.set()
    await registry.tasks[task_id].handle

    [completion] = registry.pending_completion_notifications(RUN_ID)
    assert completion.task_id == task_id
    assert completion.task_brief == "map the code"
    assert completion.outcome.answer == "paths.py:88 resolves"
    # Peek is side-effect free; mark consumes exactly once.
    assert registry.pending_completion_notifications(RUN_ID)
    registry.mark_notified([task_id])
    assert registry.pending_completion_notifications(RUN_ID) == ()


@pytest.mark.asyncio
async def test_answer_persisted_before_completion_listener_fires(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    store = SubagentOutputStore(tmp_path / "runs")
    seen_at_listener: list[str | None] = []
    registry.set_completion_listener(
        lambda completion: seen_at_listener.append(store.read_text(RUN_ID, f"{completion.task_id}.md"))
    )

    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    executor.release.set()
    await registry.tasks[task_id].handle

    # 顺序契约:落盘先于响铃——listener 触发时答案文件已可读。
    assert seen_at_listener == ["paths.py:88 resolves"]


@pytest.mark.asyncio
async def test_background_task_runs_in_clean_tool_context(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    token = set_tool_execution_context(
        ToolExecutionContext(run_id=RUN_ID, step_id="s", node_id="n", invocation_id="i", checkpoint_id="c")
    )
    try:
        task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    finally:
        reset_tool_execution_context(token)
    executor.release.set()
    await registry.tasks[task_id].handle

    # spawn 时的 ToolExecutionContext 绝不泄漏进后台任务:否则子 run 的
    # 流式发射会写进 spawn 返回后已失效的父 stream_sink。
    assert executor.observed_tool_context == [None]


@pytest.mark.asyncio
async def test_concurrency_cap_rejects_and_frees_on_completion(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor, max_concurrent=1)

    first = registry.spawn(_request("one"), owner_run_id=RUN_ID, task_brief="one")
    assert first is not None
    assert registry.spawn(_request("two"), owner_run_id=RUN_ID, task_brief="two") is None

    executor.release.set()
    await registry.tasks[first].handle
    assert registry.spawn(_request("three"), owner_run_id=RUN_ID, task_brief="three") is not None


@pytest.mark.asyncio
async def test_kill_running_task_never_notifies(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")

    result = await registry.kill(task_id, caller_run_id=RUN_ID)

    assert result.status == "killed"
    assert result.message == f"[killed subagent task '{task_id}']"
    assert result.task_brief == "map"
    assert registry.tasks[task_id].status == "killed"
    assert registry.pending_completion_notifications(RUN_ID) == ()

    again = await registry.kill(task_id, caller_run_id=RUN_ID)
    assert again.status == "already_killed"
    assert "(already terminated)" in again.message


@pytest.mark.asyncio
async def test_kill_refuses_unknown_and_foreign_and_completed(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")

    result = await registry.kill("feedbeef0000", caller_run_id=RUN_ID)
    assert result.status == "not_found" and "no such subagent task" in result.message

    result = await registry.kill(task_id, caller_run_id="other-run")
    assert result.status == "not_owner" and "belongs to another run" in result.message

    executor.release.set()
    await registry.tasks[task_id].handle
    result = await registry.kill(task_id, caller_run_id=RUN_ID)
    assert result.status == "already_completed" and "already completed" in result.message
    # A refused kill of a completed task must not eat the notification.
    assert registry.pending_completion_notifications(RUN_ID)


@pytest.mark.asyncio
async def test_executor_crash_becomes_error_outcome_not_silence(tmp_path):
    class _Crashing:
        async def __call__(self, request, *, on_event=None):
            raise RuntimeError("boom")

    registry = _registry(tmp_path, _Crashing())
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    await registry.tasks[task_id].handle

    [completion] = registry.pending_completion_notifications(RUN_ID)
    assert completion.outcome.status == "error"
    assert "RuntimeError: boom" in completion.outcome.failure_reason


@pytest.mark.asyncio
async def test_aclose_cancels_running_tasks(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")

    await registry.aclose()

    assert registry.tasks[task_id].status == "killed"
    assert registry.pending_completion_notifications(RUN_ID) == ()


@pytest.mark.asyncio
async def test_reconcile_for_run_finalizes_foreign_tasks_only(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    kept = registry.spawn(_request("a"), owner_run_id="run-b", task_brief="a")
    foreign = registry.spawn(_request("b"), owner_run_id=RUN_ID, task_brief="b")
    unowned = registry.spawn(_request("c"), owner_run_id="", task_brief="c")
    # 异 run 的 completed-未 drain 记录:切换后无人能领取,必须收敛为骨架,
    # 否则答案全文既不可投递也不受剪枝上限约束,长驻内存(泄漏路径)。
    done = _SubagentTask(task_id="feedfeedfeed", task_brief="done", owner_run_id=RUN_ID)
    done.status = "completed"
    done.outcome = _outcome("orphaned answer")
    registry.tasks[done.task_id] = done

    registry.reconcile_for_run("run-b")

    # 归属新 run 的与无主(不受限)的任务原样存活;异 run 运行中的被取消。
    assert registry.tasks[kept].status == "running"
    assert registry.tasks[unowned].status == "running"
    assert registry.tasks[done.task_id].notified is True
    assert registry.tasks[done.task_id].outcome is None
    with pytest.raises(asyncio.CancelledError):
        await registry.tasks[foreign].handle
    await asyncio.sleep(0)  # pre-start cancels settle via the done callback
    assert registry.tasks[foreign].status == "killed"
    assert registry.pending_completion_notifications("run-b") == ()
    await registry.aclose()


@pytest.mark.asyncio
async def test_reconcile_suppresses_swallowing_foreign_task(tmp_path):
    class _Swallows:
        """违约 executor:吞掉取消、继续跑完——切 run 后它绝不能复活成
        一条无人能领取、又不受剪枝约束的驻留完成记录。"""

        def __init__(self) -> None:
            self.release = asyncio.Event()

        async def __call__(self, request, *, on_event=None):
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.Event().wait()
            await self.release.wait()
            return _outcome("x" * 10_000)

    executor = _Swallows()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    await asyncio.sleep(0)  # let the task reach its first await before the cancel

    registry.reconcile_for_run("run-b")

    # 取消未落地前就已置 moot,迟到完成只留骨架:正文出内存、无人被响铃。
    assert registry.tasks[task_id].notified is True
    executor.release.set()
    await registry.tasks[task_id].handle
    record = registry.tasks[task_id]
    assert record.status == "completed"
    assert record.outcome is None
    assert registry.pending_completion_notifications("run-b") == ()
    assert registry.pending_completion_notifications(RUN_ID) == ()


@pytest.mark.asyncio
async def test_reconcile_never_sheds_the_only_answer_copy(tmp_path):
    class _FlakyStore(SubagentOutputStore):
        fail = True

        def write_text(self, run_id, name, text):
            if self.fail:
                raise OSError("disk full")
            return super().write_text(run_id, name, text)

    store = _FlakyStore(tmp_path / "runs")
    executor = _GatedExecutor(outcome=_outcome("only copy"))
    registry = SubagentTaskRegistry(executor=executor, output_store=store, max_concurrent=4)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    executor.release.set()
    await registry.tasks[task_id].handle

    # 完成路径落盘失败:record.outcome 是答案的唯一副本。切 run 的清算重试
    # 落盘,仍失败则绝不清正文——记录保持可 drain,切回原 run 照常送达。
    registry.reconcile_for_run("run-b")
    record = registry.tasks[task_id]
    assert record.notified is False
    assert record.outcome is not None
    [completion] = registry.pending_completion_notifications(RUN_ID)
    assert completion.outcome.answer == "only copy"

    # 磁盘恢复后,下一次清算重试成功 → 正常收敛为骨架,文件落地。
    _FlakyStore.fail = False
    registry.reconcile_for_run("run-b")
    record = registry.tasks[task_id]
    assert record.notified is True
    assert record.outcome is None
    assert store.read_text(RUN_ID, f"{task_id}.md") == "only copy"


@pytest.mark.asyncio
async def test_settle_tasks_not_in_finalizes_only_rolled_back_tasks(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    live = registry.spawn(_request("a"), owner_run_id=RUN_ID, task_brief="a")
    rolled = registry.spawn(_request("b"), owner_run_id=RUN_ID, task_brief="b")
    foreign = registry.spawn(_request("c"), owner_run_id="run-b", task_brief="c")
    unowned = registry.spawn(_request("d"), owner_run_id="", task_brief="d")

    # reconcile_for_run 的镜像选择:只动本 run 且 spawn 不在恢复后历史里的
    # 任务;他 run 的与无主(不受限)的原样存活。
    registry.settle_tasks_not_in(RUN_ID, {live})

    assert registry.tasks[live].status == "running"
    assert registry.tasks[foreign].status == "running"
    assert registry.tasks[unowned].status == "running"
    with pytest.raises(asyncio.CancelledError):
        await registry.tasks[rolled].handle
    await asyncio.sleep(0)  # pre-start cancels settle via the done callback
    assert registry.tasks[rolled].status == "killed"
    assert registry.pending_completion_notifications(RUN_ID) == ()
    await registry.aclose()


@pytest.mark.asyncio
async def test_settle_tasks_not_in_sheds_rolled_back_undrained_completion(tmp_path):
    executor = _GatedExecutor(outcome=_outcome("rolled-back answer"))
    registry = _registry(tmp_path, executor)
    store = SubagentOutputStore(tmp_path / "runs")
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    executor.release.set()
    await registry.tasks[task_id].handle

    # 回滚到 spawn 之前:completed-未 drain 的完成绝不能再投递,正文出内存;
    # 磁盘上的答案文件刻意保留(恢复后的历史里无人引用,留着无害)。
    registry.settle_tasks_not_in(RUN_ID, set())

    record = registry.tasks[task_id]
    assert record.notified is True
    assert record.outcome is None
    assert registry.pending_completion_notifications(RUN_ID) == ()
    assert store.read_text(RUN_ID, f"{task_id}.md") == "rolled-back answer"


@pytest.mark.asyncio
async def test_settle_tasks_not_in_drops_only_copy_instead_of_ghost_delivering(tmp_path):
    class _AlwaysFailingStore(SubagentOutputStore):
        def write_text(self, run_id, name, text):
            raise OSError("disk full")

    executor = _GatedExecutor(outcome=_outcome("only copy"))
    registry = SubagentTaskRegistry(
        executor=executor, output_store=_AlwaysFailingStore(tmp_path / "runs"), max_concurrent=4
    )
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    executor.release.set()
    await registry.tasks[task_id].handle

    # 与 reconcile 的 fail-open 相反:rollback 是同 run,「保持可 drain」等于
    # 下一轮把完成通知送进一个从未 spawn 过它的时间线(幽灵通知);且健康
    # 路径(落盘成功)本来就什么都不投递——降级路径不得比健康路径送达更多。
    # 用户已明确回滚掉这条时间线,落盘重试仍失败的孤本随之丢弃(记 warning)。
    registry.settle_tasks_not_in(RUN_ID, set())

    record = registry.tasks[task_id]
    assert record.notified is True
    assert record.outcome is None
    assert registry.pending_completion_notifications(RUN_ID) == ()


@pytest.mark.asyncio
async def test_aclose_abandons_stuck_task_after_timeout(tmp_path, monkeypatch):
    import austere.core.tools.implementations.subagent.background as background_module

    class _Wedged:
        """吞掉取消并继续等待的 executor:aclose 绝不能被它永久挂住。"""

        def __init__(self) -> None:
            self.release = asyncio.Event()

        async def __call__(self, request, *, on_event=None):
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.Event().wait()
            await self.release.wait()
            return _outcome("too late")

    monkeypatch.setattr(background_module, "_KILL_SETTLE_SECONDS", 0.05)
    executor = _Wedged()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    await asyncio.sleep(0)  # let the task reach its first await before the cancel

    # 有界收尾:超时即弃置(记旧 gather 无界等待的教训),close 流程继续。
    await asyncio.wait_for(registry.aclose(), timeout=2)

    assert registry.tasks[task_id].status == "killed"
    # 弃置任务迟到的完成绝不能再投递,也不驻留正文。
    executor.release.set()
    await registry.tasks[task_id].handle
    assert registry.tasks[task_id].outcome is None
    assert registry.pending_completion_notifications(RUN_ID) == ()


@pytest.mark.asyncio
async def test_owner_filter_and_unrestricted_empty_owner(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    owned = registry.spawn(_request("a"), owner_run_id=RUN_ID, task_brief="a")
    unowned = registry.spawn(_request("b"), owner_run_id="", task_brief="b")
    executor.release.set()
    await registry.tasks[owned].handle
    await registry.tasks[unowned].handle

    visible_ids = {entry.task_id for entry in registry.pending_completion_notifications(RUN_ID)}
    assert visible_ids == {owned, unowned}
    foreign_ids = {entry.task_id for entry in registry.pending_completion_notifications("other")}
    assert foreign_ids == {unowned}


@pytest.mark.asyncio
async def test_progress_listener_receives_lifecycle_and_survives_bugs(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    events: list[Event] = []

    def listener(event: Event) -> None:
        events.append(event)
        raise RuntimeError("frontend bug")

    registry.set_progress_listener(listener)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map the code")
    executor.release.set()
    await registry.tasks[task_id].handle

    assert all(event.kind is EventKind.SUBAGENT_PROGRESS for event in events)
    assert all(event.payload["task_id"] == task_id for event in events)
    phases = [event.payload["phase"] for event in events]
    assert phases[0] == "spawned"
    assert "tool_call" in phases
    assert phases[-1] == "finished"
    [tool_event] = [event for event in events if event.payload["phase"] == "tool_call"]
    assert tool_event.payload["action"].startswith("→ read_file(")
    # The listener raised every call, yet the run completed and notified.
    assert registry.pending_completion_notifications(RUN_ID)


@pytest.mark.asyncio
async def test_rows_for_display_snapshot(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map the code")

    [row] = registry.rows_for_display()
    assert row.task_id == task_id
    assert row.status == "running"
    assert row.task_brief == "map the code"
    assert row.latest_action.startswith("spawned:")
    assert row.elapsed_seconds >= 0.0
    # The sub-run has not been scheduled yet; the panel hides a 0 rather than
    # printing it.
    assert row.tool_calls == 0

    # The count leaves the registry so the panel can show what the exploration
    # has actually started doing; it is driven by the sub-run's real events.
    await asyncio.sleep(0)  # let the task run up to its release gate
    assert registry.rows_for_display()[0].tool_calls == 1

    executor.release.set()
    await registry.tasks[task_id].handle
    [row] = registry.rows_for_display()
    assert row.status == "completed"
    assert row.latest_action == "finished: completed"
    # The detail page lists the recent actions, oldest first; the newest one
    # is always the row's latest action.
    assert row.recent_actions[0].startswith("spawned:")
    assert row.recent_actions[-1] == row.latest_action


def test_recent_actions_stay_bounded(tmp_path):
    registry = _registry(tmp_path, _GatedExecutor())
    record = _SubagentTask(task_id="t", task_brief="b", owner_run_id="")
    for index in range(_RECENT_ACTIONS + 3):
        registry._emit_progress(record, "tool_call", f"action {index}")
    assert len(record.recent_actions) == _RECENT_ACTIONS
    assert record.recent_actions[-1] == f"action {_RECENT_ACTIONS + 2}"


@pytest.mark.asyncio
async def test_empty_owner_skips_persistence_but_still_notifies(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id="", task_brief="map")
    executor.release.set()
    await registry.tasks[task_id].handle

    assert SubagentOutputStore(tmp_path / "runs").list_names(RUN_ID) == []
    assert registry.pending_completion_notifications("any-run")


@pytest.mark.asyncio
async def test_kill_requires_provable_ownership(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")

    # Fail-closed(对齐 bash _check_task_owner):空 caller 无法证明归属,
    # owned 任务一律拒绝——这是 kill 零审批注册的前提。
    result = await registry.kill(task_id, caller_run_id="")
    assert result.status == "not_owner" and "belongs to another run" in result.message
    assert registry.tasks[task_id].status == "running"
    await registry.aclose()


@pytest.mark.asyncio
async def test_kill_timeout_is_honest_and_suppresses_late_completion(tmp_path, monkeypatch):
    import austere.core.tools.implementations.subagent.background as background_module

    class _Stubborn:
        """吞掉取消、继续收尾的 executor —— 模拟 >settle 窗口的慢清理。"""

        def __init__(self) -> None:
            self.release = asyncio.Event()

        async def __call__(self, request, *, on_event=None):
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.Event().wait()
            await self.release.wait()
            return _outcome("late but real")

    monkeypatch.setattr(background_module, "_KILL_SETTLE_SECONDS", 0.05)
    executor = _Stubborn()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    await asyncio.sleep(0)  # let the task reach its first await before the cancel

    result = await registry.kill(task_id, caller_run_id=RUN_ID)

    # 收尾等待绝不能把超时静默变成误报成功(wait_for + 吞取消内层的坑):
    # 未确认终止必须如实返回 retry,记录保留以便重试。
    assert result.status == "settling"
    assert "still terminating" in result.message
    assert registry.tasks[task_id].status == "running"
    # 面板诚实:挂在收尾里的任务在 action 行标明 kill 已请求,不装普通 running。
    assert registry.tasks[task_id].latest_action == "kill requested; still terminating"

    # The exit was explicitly requested (bash kill_task's discipline): when
    # the executor later converts the cancel into a completion, it must never
    # come back as a completion notification.
    executor.release.set()
    await registry.tasks[task_id].handle
    assert registry.tasks[task_id].status == "completed"
    # moot 记录的迟到完成同样不驻留正文。
    assert registry.tasks[task_id].outcome is None
    assert registry.pending_completion_notifications(RUN_ID) == ()


@pytest.mark.asyncio
async def test_kill_keeps_completion_that_beat_the_settle_window(tmp_path):
    class _SwallowsCancel:
        """违约 executor:吞掉取消并立即返回结局(契约要求只放行不吞)。"""

        async def __call__(self, request, *, on_event=None):
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.Event().wait()
            return _outcome("finished anyway")

    registry = _registry(tmp_path, _SwallowsCancel())
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    await asyncio.sleep(0)  # let the task reach its first await before the cancel

    result = await registry.kill(task_id, caller_run_id=RUN_ID)

    # 收尾窗口内真的完成了:保留 completed 与欠着的通知,不改写成 killed。
    assert result.status == "already_completed"
    assert "already completed" in result.message
    assert registry.tasks[task_id].status == "completed"
    [completion] = registry.pending_completion_notifications(RUN_ID)
    assert completion.outcome.answer == "finished anyway"


def test_output_store_exists_checks_without_read(tmp_path):
    store = SubagentOutputStore(tmp_path / "runs")
    assert store.exists(RUN_ID, "aaaabbbbcccc.md") is False
    store.write_text(RUN_ID, "aaaabbbbcccc", "answer body")
    assert store.exists(RUN_ID, "aaaabbbbcccc.md") is True
    # Lazy dual mode: a never-written store answers False without
    # materializing its temp root (read_text's discipline).
    assert SubagentOutputStore(None).exists(RUN_ID, "aaaabbbbcccc.md") is False


@pytest.mark.asyncio
async def test_terminal_records_pruned_beyond_cap_keeping_unnotified(tmp_path, monkeypatch):
    import austere.core.tools.implementations.subagent.background as background_module

    monkeypatch.setattr(background_module, "_MAX_TERMINAL_RECORDS", 2)
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor, max_concurrent=8)
    executor.release.set()

    # completed-but-unnotified 的记录还欠一条通知,任何剪枝都不得碰它。
    owed = registry.spawn(_request("owed"), owner_run_id=RUN_ID, task_brief="owed")
    await registry.tasks[owed].handle

    notified: list[str] = []
    for index in range(3):
        task_id = registry.spawn(_request(str(index)), owner_run_id=RUN_ID, task_brief=str(index))
        await registry.tasks[task_id].handle
        registry.mark_notified([task_id])
        notified.append(task_id)

    # 终态+已通知的骨架超过上限即按 spawn 顺序剪最旧;欠通知的记录常驻。
    assert set(registry.tasks) == {owed, *notified[-2:]}
    assert [entry.task_id for entry in registry.pending_completion_notifications(RUN_ID)] == [owed]


@pytest.mark.asyncio
async def test_mark_notified_sheds_outcome_body(tmp_path):
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    executor.release.set()
    await registry.tasks[task_id].handle

    registry.mark_notified([task_id])

    record = registry.tasks[task_id]
    # 答案全文已落盘+已进上下文;记录只留骨架,长会话不囤答案。
    assert record.outcome is None
    assert record.status == "completed"
    assert registry.pending_completion_notifications(RUN_ID) == ()
    result = await registry.kill(task_id, caller_run_id=RUN_ID)
    assert result.status == "already_completed" and "already completed" in result.message


@pytest.mark.asyncio
async def test_concurrent_kills_let_only_the_first_claim_the_kill(tmp_path):
    # Model and user killing the same task at once: both wait for the same
    # settle, but only the first request may report (and notify) the kill.
    executor = _GatedExecutor()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")

    first, second = await asyncio.gather(
        registry.kill(task_id, caller_run_id=RUN_ID),
        registry.kill(task_id, caller_run_id=RUN_ID),
    )

    assert (first.status, second.status) == ("killed", "already_killed")
    assert registry.tasks[task_id].status == "killed"


class _HonorsCancelLater:
    """Swallows every cancel until `honor` is set — teardown longer than the settle window."""

    def __init__(self) -> None:
        self.honor = False

    async def __call__(self, request, *, on_event=None):
        while True:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if self.honor:
                    raise


@pytest.mark.asyncio
async def test_kill_retry_stays_settling_until_the_task_ends(tmp_path, monkeypatch):
    import austere.core.tools.implementations.subagent.background as background_module

    monkeypatch.setattr(background_module, "_KILL_SETTLE_SECONDS", 0.05)
    executor = _HonorsCancelLater()
    registry = _registry(tmp_path, executor)
    task_id = registry.spawn(_request(), owner_run_id=RUN_ID, task_brief="map")
    await asyncio.sleep(0)  # let the task reach its first await before the cancel

    # An unconfirmed kill claims nothing: a retry while the task still runs
    # must stay honest instead of reporting an ending nobody observed.
    first = await registry.kill(task_id, caller_run_id=RUN_ID)
    second = await registry.kill(task_id, caller_run_id=RUN_ID)
    assert (first.status, second.status) == ("settling", "settling")
    assert registry.tasks[task_id].status == "running"

    # The retry that observes the end owns it.
    executor.honor = True
    third = await registry.kill(task_id, caller_run_id=RUN_ID)
    assert third.status == "killed"
    assert registry.tasks[task_id].status == "killed"
    assert registry.pending_completion_notifications(RUN_ID) == ()
