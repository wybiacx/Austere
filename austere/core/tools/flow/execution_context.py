from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, Protocol

_LOG = logging.getLogger(__name__)


class WorkspaceMutationRecorder(Protocol):
    def record_workspace_mutation(self, mutation: Any) -> None: ...


ToolOutputStream = Literal["stdout", "stderr", "combined"]
ToolOutputStreamSink = Callable[[dict[str, Any]], None]
ToolCommitSink = Callable[[Callable[[], None]], None]


@dataclass(frozen=True)
class ToolExecutionContext:
    run_id: str
    step_id: str
    node_id: str
    invocation_id: str
    checkpoint_id: str
    # The model's tool_call id, so a provider can correlate its own
    # requests with the tool.started/completed events the frontend sees.
    tool_call_id: str = ""
    mutation_recorder: WorkspaceMutationRecorder | None = None
    stream_sink: ToolOutputStreamSink | None = None
    # Set when the awaiting caller of this invocation is gone (user stop /
    # shutdown). Synchronous tool bodies run in asyncio.to_thread, which cannot
    # be cancelled, so they outlive that caller; this is how they can find out.
    #
    # INVARIANT: set only where the invocation's CancelledError is handled and
    # re-raised, i.e. only when this call's return value is guaranteed to be
    # discarded. Bodies rely on that: they answer it by abandoning their work
    # and returning a placeholder. Setting it anywhere the call still delivers
    # its result (a timeout, a soft "wrap up" signal) would hand that
    # placeholder to the model instead of the real output.
    cancel_event: threading.Event | None = None
    # Applies work the tool body wants to land only if its result survives the
    # invocation's last cancellation point. See defer_tool_commit.
    commit_sink: ToolCommitSink | None = None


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


def tool_execution_canceled() -> bool:
    """Whether the awaiting caller of the current tool invocation is gone.

    A cancelled await does not stop the worker thread, so a long-running
    synchronous body keeps going with nowhere to return its result. Bodies that
    mutate durable state poll this so they can stop early and leave no trace of
    work nobody will observe.

    True means the result will be discarded (see the cancel_event invariant), so
    answering it by returning a placeholder is safe.
    """
    context = get_tool_execution_context()
    if context is None or context.cancel_event is None:
        return False
    return context.cancel_event.is_set()


def defer_tool_commit(commit: Callable[[], None]) -> bool:
    """Hand durable state changes to the invoker instead of applying them now.

    A tool body that consumes state (advancing a read pointer, marking
    something as seen) cannot apply it safely on its own: the awaiting caller
    can be cancelled after the body returned but before the result is accepted,
    and the result is then discarded with the consumption already done.
    Deferred work runs only past the invocation's last cancellation point,
    after which the executor and the tool node are synchronous all the way to
    the observation — so "committed" implies "the model got the result".

    Returns False when no invoker is present (direct embedding, tests); the
    caller then applies the change itself, as before.
    """
    context = get_tool_execution_context()
    if context is None or context.commit_sink is None:
        return False
    context.commit_sink(commit)
    return True


# One live delta carries at most this many characters. Producers read whatever
# accumulated since their last poll (a fast writer, or a background task's
# unread backlog), so a single chunk is otherwise unbounded; the live stream is
# a progress view, and the model's result is collected separately.
LIVE_OUTPUT_DELTA_MAX_CHARS = 256 * 1024


def bound_live_output(text: str, limit: int | None = None) -> tuple[str, int, int]:
    """Keep the tail of ``text`` within ``limit`` characters (default: the live cap).

    Returns ``(kept, omitted_chars, omitted_lines)``. The kept tail starts at a
    line boundary when one exists inside it, so the viewer never shows a line
    with its head cut off; ``omitted_lines`` counts the newlines dropped.
    """
    if limit is None:
        limit = LIVE_OUTPUT_DELTA_MAX_CHARS
    if len(text) <= limit:
        return text, 0, 0
    cut = len(text) - limit
    newline = text.find("\n", cut - 1)
    if newline != -1 and newline + 1 < len(text):
        cut = newline + 1
    return text[cut:], cut, text.count("\n", 0, cut)


def emit_tool_output_delta(stream: ToolOutputStream, text: str) -> None:
    if not text:
        return
    context = get_tool_execution_context()
    if context is None or context.stream_sink is None:
        return
    text, omitted_chars, omitted_lines = bound_live_output(text)
    payload: dict[str, Any] = {"stream": stream, "text": text}
    if omitted_chars:
        payload["omitted_chars"] = omitted_chars
        payload["omitted_lines"] = omitted_lines
    try:
        context.stream_sink(payload)
    except Exception:
        _LOG.debug("tool output stream sink failed", exc_info=True)
