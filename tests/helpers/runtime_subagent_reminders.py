from __future__ import annotations

from austere.core.runtime.event import EventKind
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult


def _install_subagent_completions(runtime, *entries):
    """Seed a per-runtime registry with already-completed tasks.

    entries: (task_id, task_brief, SubagentOutcome) triples; the canonical
    answer text is persisted the way the registry's completion path would.
    """
    from austere.core.tools.implementations.subagent import SubagentOutcome, outcome_to_text  # noqa: F401
    from austere.core.tools.implementations.subagent.background import (
        SubagentTaskRegistry,
        _SubagentTask,
    )

    async def _never_spawned(request, *, on_event=None):  # pragma: no cover
        raise AssertionError("these tests never spawn")

    registry = SubagentTaskRegistry(
        executor=_never_spawned,
        output_store=runtime.subagent_output_store,
        max_concurrent=4,
    )
    for task_id, brief, outcome in entries:
        record = _SubagentTask(task_id=task_id, task_brief=brief, owner_run_id=runtime.run.id)
        record.status = "completed"
        record.outcome = outcome
        registry.tasks[task_id] = record
        runtime.subagent_output_store.write_text(runtime.run.id, task_id, outcome_to_text(outcome))
    runtime.resources.subagent_registry = registry
    return registry


def _sub_outcome(answer: str = "paths.py:88 resolves", status: str = "completed", failure_reason: str = ""):
    from austere.core.tools.implementations.subagent import SubagentOutcome

    return SubagentOutcome(
        status=status,
        answer=answer,
        failure_reason=failure_reason,
        model="mini",
        steps=9,
        tool_call_count=3,
    )


def _subagent_notified_events(run):
    return [event for event in run.events if event.kind is EventKind.SUBAGENT_TASK_NOTIFIED]


def _append_user_text(runtime, text: str) -> None:
    from austere.core.llm.messages import LLMMessage, TextBlock

    runtime.history.append_message(LLMMessage(role="user", content=[TextBlock(text)]))


def _append_spawn_result(runtime, task_id: str) -> None:
    """生产形态的后台 spawn 结果:正文标记 + 结构化 data。扫描只认 data
    (正文行可被同步答案原样引用伪造,data 字段伪造不了)。"""
    runtime.history.append_tool_observation(
        ToolObservation(
            tool_call_id="c1",
            tool_name="explore",
            arguments={},
            result=ToolResult(
                status="ok",
                text=f"[subagent task {task_id} started in background]",
                data={"subagent_background": {"task_id": task_id, "uri": f"austere://subagent/{task_id}.md"}},
            ),
        )
    )
