from __future__ import annotations

import pytest

from austere.api.results import ResultCursor, result_from_run
from austere.api.types import SDKError
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage


def add_interruption(run, step_id, event_reason, metadata_reason):
    run.state.steps.append(
        Step(
            id=step_id,
            node_id="llm",
            inputs=ContextWindow(),
            output=StepOutput(),
            usage=Usage(),
            events=[
                Event(
                    run_id=run.id,
                    step_id=step_id,
                    node_id="llm",
                    kind=EventKind.LLM_STREAM_INTERRUPTED,
                    payload={"reason": event_reason},
                )
            ],
        )
    )
    run.history.append_message(
        LLMMessage(role="assistant", content=[TextBlock("partial")]),
        metadata=HistoryMetadata(step_id=step_id, interrupted=True, source="provider_stream", reason=metadata_reason),
    )


@pytest.mark.parametrize(
    "event_reason,metadata_reason,expected",
    [
        ("provider disconnected", "metadata reason", "provider disconnected"),
        (None, "metadata reason", "metadata reason"),
        (42, "metadata reason", "metadata reason"),
        ("", "", "stream_interrupted"),
    ],
)
def test_stream_reason_uses_only_current_turn(event_reason, metadata_reason, expected):
    run = Run(id="errors", history=HistoryStore())
    add_interruption(run, "old", "old event reason", "old metadata reason")
    cursor = ResultCursor.capture(run)
    add_interruption(run, "new", event_reason, metadata_reason)
    result = result_from_run(run, cursor=cursor)
    assert result.error == SDKError(code="stream_interrupted", message=expected)


def test_explicit_error_is_not_overwritten():
    run = Run(id="errors", history=HistoryStore())
    add_interruption(run, "new", "provider disconnected", "metadata reason")
    supplied = SDKError("execution_error", "explicit failure")
    result = result_from_run(run, cursor=ResultCursor(), error=supplied)
    assert result.error is supplied
