from __future__ import annotations

import json
from collections.abc import Sequence

from austere.app.runtime import AgentRuntimeV2
from austere.core.context import RuntimeReminder, inject_reminders
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.llm import StreamChunk
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.plan_mode import (
    EXIT_PLAN_MODE_TOOL,
)


def _observation(
    name: str = EXIT_PLAN_MODE_TOOL,
    status: str = "ok",
    data: dict | None = None,
) -> ToolObservation:
    return ToolObservation(
        tool_call_id="call_1",
        tool_name=name,
        arguments={},
        result=ToolResult(status=status, text="done", data=data),
    )


def inject_tool_batch(runtime: AgentRuntimeV2, observations: Sequence[ToolObservation]) -> tuple[RuntimeReminder, ...]:
    """Close a tool batch the way GraphEngine does: collect, then inject.

    The collector only peeks; marks run inside the injection, after the
    append. Returns the injected reminders.
    """
    pending = runtime.collect_tool_reminders(observations)
    inject_reminders(
        runtime.history,
        pending,
        run_id=runtime.run.id,
        batch_open=False,
        extra=HistoryMetadata(node_id="tools"),
    )
    return pending.reminders


def _tool_call_chunks(tool_id: str, name: str, arguments: dict, *, index: int = 0) -> list[StreamChunk]:
    return [
        StreamChunk(delta_type="tool_call", tool_index=index, tool_id=tool_id),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_name=name),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_args=json.dumps(arguments)),
    ]


def _set_tasks(runtime: AgentRuntimeV2, tasks: list[dict]) -> None:
    runtime.run.state.data["tasks"] = {
        "seq": len(tasks),
        "items": {task["id"]: task for task in tasks},
    }


def _task(
    task_id: str,
    status: str,
    subject: str = "do thing",
    blocked_by: list[str] | None = None,
    owner: str = "",
) -> dict:
    return {"id": task_id, "subject": subject, "status": status, "blockedBy": blocked_by or [], "owner": owner}
