from __future__ import annotations

import logging
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, Protocol

_LOG = logging.getLogger(__name__)


class WorkspaceMutationRecorder(Protocol):
    def record_workspace_mutation(self, mutation: Any) -> None: ...


ToolOutputStream = Literal["stdout", "stderr", "combined"]
ToolOutputStreamSink = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class ToolExecutionContext:
    run_id: str
    step_id: str
    node_id: str
    invocation_id: str
    checkpoint_id: str
    mutation_recorder: WorkspaceMutationRecorder | None = None
    stream_sink: ToolOutputStreamSink | None = None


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


def emit_tool_output_delta(stream: ToolOutputStream, text: str) -> None:
    if not text:
        return
    context = get_tool_execution_context()
    if context is None or context.stream_sink is None:
        return
    try:
        context.stream_sink({"stream": stream, "text": text})
    except Exception:
        _LOG.debug("tool output stream sink failed", exc_info=True)
