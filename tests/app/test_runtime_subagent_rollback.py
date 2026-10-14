from __future__ import annotations

import asyncio

import pytest

from tests.helpers.llm_messages import llm_text
from tests.helpers.runtime_background_reminders import (
    _install_background_exits,
)
from tests.helpers.runtime_reminders import _runtime
from tests.helpers.runtime_subagent_reminders import (
    _append_spawn_result,
    _append_user_text,
    _install_subagent_completions,
    _sub_outcome,
)


def test_rollback_past_notification_stashes_lost_notice(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _append_spawn_result(runtime, "aaaabbbbcccc")
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    registry = _install_subagent_completions(runtime, ("aaaabbbbcccc", "recon", _sub_outcome()))

    runtime.begin_turn("hello")  # delivers the completion reminder, marks notified
    assert registry.tasks["aaaabbbbcccc"].notified is True

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)
    assert result.applied is True

    # 已投递的通知被回滚掉,registry 不会重投(正文已弃):历史里只剩 spawn
    # 承诺,lost 扫描必须把模型指向磁盘上的答案,而不是让它空等。
    runtime.begin_turn("after rollback")
    notice = "\n".join(llm_text(item.content) for item in runtime.history.items() if item.metadata.runtime_reminder)
    assert "already settled when the conversation was rolled back" in notice
    assert "subagent task 'aaaabbbbcccc' was lost by the rollback, but its completed" in notice
    assert "read it at austere://subagent/aaaabbbbcccc.md" in notice


@pytest.mark.asyncio
async def test_rollback_before_spawn_cancels_task_and_stays_silent(tmp_path, monkeypatch):
    from austere.core.tools.implementations.subagent import SubagentRequest
    from austere.core.tools.implementations.subagent.background import SubagentTaskRegistry

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    runtime.begin_turn("start")
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")

    async def _never_done(request, *, on_event=None):
        await asyncio.Event().wait()

    registry = SubagentTaskRegistry(
        executor=_never_done,
        output_store=runtime.subagent_output_store,
        max_concurrent=4,
    )
    task_id = registry.spawn(
        SubagentRequest(task="map", expected_output="anchors"),
        owner_run_id=runtime.run.id,
        task_brief="live",
    )
    runtime.resources.subagent_registry = registry
    _append_spawn_result(runtime, task_id)

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)
    assert result.applied is True

    # spawn 被回滚出历史:恢复后的时间线里任务从未存在——取消运行、无待投递
    # 通知,lost 扫描也不得为一个历史里没有的任务发通知。
    assert runtime.notices.lost_subagent is None
    with pytest.raises(asyncio.CancelledError):
        await registry.tasks[task_id].handle
    await asyncio.sleep(0)  # pre-start cancels settle via the done callback
    assert registry.tasks[task_id].status == "killed"
    assert registry.pending_completion_notifications(runtime.run.id) == ()


def test_rollback_before_spawn_sheds_undrained_completion(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    runtime.begin_turn("start")
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    registry = _install_subagent_completions(runtime, ("aaaabbbbcccc", "recon", _sub_outcome("x" * 10_000)))
    _append_spawn_result(runtime, "aaaabbbbcccc")

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)
    assert result.applied is True

    # spawn 与完成都发生在被回滚掉的未来:通知绝不能送进从未见过该任务的
    # 历史,正文出内存;磁盘上的答案文件刻意保留(无人引用,留着无害)。
    record = registry.tasks["aaaabbbbcccc"]
    assert record.notified is True
    assert record.outcome is None
    assert registry.pending_completion_notifications(runtime.run.id) == ()
    assert runtime.notices.lost_subagent is None
    assert runtime.subagent_output_store.exists(runtime.run.id, "aaaabbbbcccc.md")


def test_rollback_keeps_deliverable_tasks_spawned_before_checkpoint(tmp_path, monkeypatch):
    from austere.core.tools.implementations.subagent.background import _SubagentTask

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _append_spawn_result(runtime, "aaaabbbbcccc")
    _append_spawn_result(runtime, "ddddeeeeffff")
    registry = _install_subagent_completions(runtime, ("aaaabbbbcccc", "recon", _sub_outcome()))
    running = _SubagentTask(task_id="ddddeeeeffff", task_brief="live", owner_run_id=runtime.run.id)
    registry.tasks[running.task_id] = running
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    _append_user_text(runtime, "a later turn that gets rolled back")

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)
    assert result.applied is True

    # spawn 在 checkpoint 前的活任务(运行中/完成未 drain)不受回滚影响:
    # 不被结算、不被扫成 lost,通知照常送达。
    assert runtime.notices.lost_subagent is None
    assert registry.tasks["ddddeeeeffff"].status == "running"
    assert registry.tasks["aaaabbbbcccc"].notified is False

    runtime.begin_turn("after rollback")
    reminder_text = llm_text(list(runtime.history.items())[-1].content)
    assert "subagent task 'aaaabbbbcccc' (recon) finished: status=completed" in reminder_text


def test_rollback_before_spawn_drops_ghost_even_when_persistence_fails(tmp_path, monkeypatch):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore
    from austere.core.tools.implementations.subagent.background import SubagentTaskRegistry, _SubagentTask

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    runtime.begin_turn("start")
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")

    class _AlwaysFailingStore(SubagentOutputStore):
        def write_text(self, run_id, name, text):
            raise OSError("disk full")

    async def _never(request, *, on_event=None):  # pragma: no cover
        raise AssertionError("these tests never spawn")

    registry = SubagentTaskRegistry(
        executor=_never, output_store=_AlwaysFailingStore(tmp_path / "runs"), max_concurrent=4
    )
    # 完成路径落盘失败后的状态:completed、未 drain、outcome 是唯一副本。
    record = _SubagentTask(task_id="aaaabbbbcccc", task_brief="ghost", owner_run_id=runtime.run.id)
    record.status = "completed"
    record.outcome = _sub_outcome("only copy")
    registry.tasks[record.task_id] = record
    runtime.resources.subagent_registry = registry
    _append_spawn_result(runtime, "aaaabbbbcccc")  # spawn 在 checkpoint 之后

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)
    assert result.applied is True

    # 落盘持续失败也不得幽灵投递:恢复后的时间线从未 spawn 过该任务,而且
    # not-persisted 分支会全文内联,连预览的字符预算都拦不住它。孤本丢弃。
    assert runtime.notices.lost_subagent is None
    assert registry.tasks["aaaabbbbcccc"].notified is True
    assert registry.tasks["aaaabbbbcccc"].outcome is None
    runtime.begin_turn("after rollback")
    reminder_text = "\n".join(
        llm_text(item.content) for item in runtime.history.items() if item.metadata.runtime_reminder
    )
    assert "subagent task 'aaaabbbbcccc'" not in reminder_text
