from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol


class WorkspaceMutationRecorder(Protocol):
    def record_workspace_mutation(self, mutation: Any) -> None: ...


@dataclass(frozen=True)
class ToolExecutionContext:
    run_id: str
    step_id: str
    node_id: str
    invocation_id: str
    checkpoint_id: str
    mutation_recorder: WorkspaceMutationRecorder | None = None


_TOOL_EXECUTION_CONTEXT: ContextVar[ToolExecutionContext | None] = ContextVar(
    "austere_tool_execution_context",
    default=None,
)


def get_tool_execution_context() -> ToolExecutionContext | None:
    return _TOOL_EXECUTION_CONTEXT.get()


def set_tool_execution_context(context: ToolExecutionContext | None):
    return _TOOL_EXECUTION_CONTEXT.set(context)


def reset_tool_execution_context(token) -> None:
    _TOOL_EXECUTION_CONTEXT.reset(token)
