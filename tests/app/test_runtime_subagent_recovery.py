from __future__ import annotations

import asyncio

import pytest

from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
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


def _append_tool_result_text(runtime, tool_name: str, text: str) -> None:
    """生产路径落库:kill 标记只存在于 ToolResult.text,history 条目
    是 TOOL_RESULT(content 为 ToolObservation)——扫描必须能从这里取材,
    伪造成 user 消息的测试锁不住这条(曾经就是这么漏的)。"""
    runtime.history.append_tool_observation(
        ToolObservation(
            tool_call_id="c1",
            tool_name=tool_name,
            arguments={},
            result=ToolResult(status="ok", text=text),
        )
    )


def test_lost_subagent_notice_lists_orphans_and_survivors(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _append_spawn_result(runtime, "aaaabbbbcccc")
    _append_spawn_result(runtime, "ddddeeeeffff")
    # The first orphan's answer reached disk before the restart.
    runtime.subagent_output_store.write_text(runtime.run.id, "aaaabbbbcccc", "saved answer")

    runtime._stash_lost_subagent_notice()
    runtime.begin_turn("hello")

    notice = "\n".join(llm_text(item.content) for item in runtime.history.items() if item.metadata.runtime_reminder)
    assert "did not survive the session restart" in notice
    assert "subagent task 'aaaabbbbcccc' was lost by a restart, but its completed" in notice
    assert "austere://subagent/aaaabbbbcccc.md" in notice
    assert "subagent task 'ddddeeeeffff' was lost by a restart before completing" in notice

    # One-shot: drained.
    runtime.begin_turn("again")
    assert "did not survive" not in llm_text(list(runtime.history.items())[-1].content)


def test_lost_subagent_scan_treats_all_markers_as_resolution(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    # spawn 走结构化 data、kill 标记走 TOOL_RESULT 正文(生产形态);
    # finished/lost 标记是 reminder 注入的真 MESSAGE。
    _append_spawn_result(runtime, "aaaabbbbcccc")
    _append_user_text(runtime, "- subagent task 'aaaabbbbcccc' (recon) finished: status=completed")
    _append_spawn_result(runtime, "ddddeeeeffff")
    _append_tool_result_text(runtime, "subagent_kill", "[killed subagent task 'ddddeeeeffff']")
    _append_spawn_result(runtime, "111122223333")
    _append_user_text(runtime, "- subagent task '111122223333' was lost by a restart before completing")

    runtime._stash_lost_subagent_notice()

    # finished / killed / prior lost-notice all count as resolved: no orphans.
    assert runtime._lost_subagent_notice is None


def test_lost_subagent_scan_ignores_markers_from_foreign_sources(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    # 来源隔离:read_file/rg 读到含标记的文件(本仓库测试源码就是现成反例)、
    # 用户粘贴标记文本、同步 explore 答案正文引用标记行(审查本特性的子代理
    # 就会这么写)——都不是真实 spawn,绝不能触发 lost 通知。真实 spawn 由
    # 结构化 data 识别,正文伪造不了。
    _append_tool_result_text(
        runtime,
        "read_file",
        'assert text == "[subagent task aaaabbbbcccc started in background]"',
    )
    _append_user_text(runtime, "[subagent task ddddeeeeffff started in background] 这是什么意思?")
    _append_tool_result_text(
        runtime,
        "explore",
        "review finding: the spawn result begins with\n"
        "[subagent task 999988887777 started in background]\n"
        "and promises a notification.",
    )

    runtime._stash_lost_subagent_notice()

    assert runtime._lost_subagent_notice is None


def test_user_kill_reminder_resolves_the_lost_scan(tmp_path, monkeypatch):
    from austere.app.runtime.task_control import UserKillNotice

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _append_spawn_result(runtime, "aaaabbbbcccc")
    # Production shape: the user-kill notice is drained into a reminder
    # MESSAGE at the next begin_turn; its `[killed subagent task '<id>']`
    # marker must resolve the restart scan, or the killed task would be
    # re-reported as lost.
    runtime._user_kill_notices[("subagent", "aaaabbbbcccc")] = UserKillNotice(
        kind="subagent", task_id="aaaabbbbcccc", label="recon"
    )
    runtime.begin_turn("hello")
    runtime.subagent_registry = None  # simulate the post-restart registry

    runtime._stash_lost_subagent_notice()

    assert runtime._lost_subagent_notice is None


def test_late_user_kill_suppresses_only_its_own_lost_notice(tmp_path, monkeypatch):
    from austere.app.runtime.task_control import UserKillNotice

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _append_spawn_result(runtime, "aaaabbbbcccc")
    _append_spawn_result(runtime, "ddddeeeeffff")
    runtime._stash_lost_subagent_notice(cause="rollback")
    runtime._user_kill_notices[("subagent", "aaaabbbbcccc")] = UserKillNotice(
        kind="subagent", task_id="aaaabbbbcccc", label="recon"
    )

    runtime.begin_turn("after rollback")

    reminders = "\n".join(llm_text(item.content) for item in runtime.history.items() if item.metadata.runtime_reminder)
    assert "[killed subagent task 'aaaabbbbcccc']" in reminders
    assert "subagent task 'aaaabbbbcccc' was lost" not in reminders
    assert "subagent task 'ddddeeeeffff' was lost by the rollback" in reminders
    assert runtime._lost_subagent_notice is None


def test_load_run_keeps_live_tasks_out_of_lost_notice(tmp_path, monkeypatch):
    from austere.core.tools.implementations.subagent.background import SubagentTaskRegistry, _SubagentTask

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _append_spawn_result(runtime, "aaaabbbbcccc")
    _append_spawn_result(runtime, "ddddeeeeffff")
    runtime.save_run()

    async def _never_done(request, *, on_event=None):  # pragma: no cover
        await asyncio.Event().wait()

    registry = SubagentTaskRegistry(
        executor=_never_done,
        output_store=runtime.subagent_output_store,
        max_concurrent=4,
    )
    running = _SubagentTask(task_id="aaaabbbbcccc", task_brief="live", owner_run_id=runtime.run.id)
    registry.tasks[running.task_id] = running
    undrained = _SubagentTask(task_id="ddddeeeeffff", task_brief="done", owner_run_id=runtime.run.id)
    undrained.status = "completed"
    undrained.outcome = _sub_outcome()
    registry.tasks[undrained.task_id] = undrained
    runtime.subagent_registry = registry

    # 同 run 进程内重载:两个任务都会正常通知(运行中/已完成未 drain),
    # 绝不能被宣告为"重启丢失"——否则模型同轮收到丢失+完成的矛盾指令。
    runtime.load_run(runtime.run.id)

    assert runtime._lost_subagent_notice is None
    assert registry.tasks["aaaabbbbcccc"].status == "running"
    assert registry.pending_completion_notifications(runtime.run.id)


@pytest.mark.asyncio
async def test_load_run_finalizes_other_runs_tasks(tmp_path, monkeypatch):
    from austere.core.tools.implementations.subagent import SubagentRequest
    from austere.core.tools.implementations.subagent.background import SubagentTaskRegistry, _SubagentTask

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    saved = runtime.save_run()
    runtime.clear_history()  # now on a different run

    release = asyncio.Event()

    async def _gated(request, *, on_event=None):
        await release.wait()

    registry = SubagentTaskRegistry(
        executor=_gated,
        output_store=runtime.subagent_output_store,
        max_concurrent=4,
    )
    running = registry.spawn(
        SubagentRequest(task="map", expected_output="anchors"),
        owner_run_id=runtime.run.id,
        task_brief="live",
    )
    undrained = _SubagentTask(task_id="feedfeedfeed", task_brief="done", owner_run_id=runtime.run.id)
    undrained.status = "completed"
    undrained.outcome = _sub_outcome("x" * 10_000)
    registry.tasks[undrained.task_id] = undrained
    runtime.subagent_registry = registry

    # 切到其他 run:旧 run 的任务无法向新 run 投递——运行中的取消止损,
    # 已完成未 drain 的收敛为骨架(答案在盘上),不再烧 token、不再泄漏。
    runtime.load_run(saved.run_id)

    assert registry.pending_completion_notifications(runtime.run.id) == ()
    assert registry.tasks["feedfeedfeed"].notified is True
    assert registry.tasks["feedfeedfeed"].outcome is None
    with pytest.raises(asyncio.CancelledError):
        await registry.tasks[running].handle
    await asyncio.sleep(0)  # pre-start cancels settle via the done callback
    assert registry.tasks[running].status == "killed"


def test_clear_history_sheds_undrained_completions(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    registry = _install_subagent_completions(runtime, ("aaaabbbbcccc", "recon", _sub_outcome("x" * 10_000)))

    runtime.clear_history()

    # /clear 后旧 run 的 completed-未 drain 记录必须收敛:答案全文出内存、
    # 记录进入可剪枝终态,新 run 也看不到任何待投递通知。
    record = registry.tasks["aaaabbbbcccc"]
    assert record.notified is True
    assert record.outcome is None
    assert registry.pending_completion_notifications(runtime.run.id) == ()
