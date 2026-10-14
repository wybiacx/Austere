from __future__ import annotations

import asyncio
import ssl

import httpx
import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.agents import build_react_graph
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.errors import LLMStreamInterrupted
from austere.core.llm.messages import (
    serialize_llm_message_to_openai_chat,
)
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.llm_node import LLMNode
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import (
    InterruptMessage,
    InterruptReason,
    InterruptStateKey,
)
from tests.helpers.llm_messages import llm_text
from tests.helpers.llm_node_fakes import DetailsOnlyReasoningLLM, ReasoningOnlyLLM
from tests.helpers.runtime import _make_runtime


class SlowStreamingLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="partial")
        self.started.set()
        await asyncio.sleep(30)


class SlowNoTextLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        self.started.set()
        await asyncio.sleep(30)
        if False:
            yield StreamChunk(delta_type="done")


class InterruptedStreamLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="partial")
        raise LLMStreamInterrupted("peer closed connection without sending complete message body")


class RawTransportInterruptedStreamLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="partial")
        raise ssl.SSLError("record layer failure")


class MidStreamFailThenSuccessLLM:
    def __init__(self, exc: Exception):
        self.exc = exc
        self.calls = 0

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            yield StreamChunk(delta_type="text", text="partial")
            raise self.exc
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class MidStreamNonRetryableLLM:
    def __init__(self):
        self.calls = 0

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        yield StreamChunk(delta_type="text", text="partial")
        raise StatusCodeError(400)


class ConnectFailingLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        raise RuntimeError("connect failed")
        if False:
            yield StreamChunk(delta_type="done")


class RetryThenSuccessLLM:
    def __init__(self, *failures: Exception):
        self.failures = list(failures)
        self.calls = 0

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class AlwaysFailingLLM:
    def __init__(self, exc: Exception):
        self.exc = exc
        self.calls = 0

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        raise self.exc
        if False:
            yield StreamChunk(delta_type="done")


class StatusCodeError(RuntimeError):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}")


async def _llm_node_context(runtime: AgentRuntimeV2, events: list[tuple[EventKind, dict]] | None = None) -> NodeContext:
    def emit(kind: EventKind, payload: dict) -> None:
        if events is not None:
            events.append((kind, payload))

    return NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=emit,
    )


@pytest.mark.asyncio
async def test_llm_node_user_stop_suppresses_partial_message():
    runtime = _make_runtime()
    llm = SlowStreamingLLM()
    node = LLMNode("llm", SingleModelRouter(llm))
    events = []
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    task = asyncio.create_task(node.run(ctx))
    await llm.started.wait()
    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    task.cancel()

    result = await task

    assert result.stop is True
    assert len(result.llm_messages) == 1
    message = result.llm_messages[0]
    assert message.role == "assistant"
    assert llm_text(message) == f"partial\n\n{InterruptMessage.USER_STOP.value}"
    assert result.message_metadata == {
        0: HistoryMetadata(
            interrupted=True,
            partial=True,
            reason=InterruptReason.USER_STOP.value,
            canceled_by="user",
            model_source=ctx.window.model_source,
        )
    }
    assert result.output_text == "partial"


@pytest.mark.asyncio
async def test_llm_node_user_stop_without_text_records_interruption_message():
    runtime = _make_runtime()
    llm = SlowNoTextLLM()
    node = LLMNode("llm", SingleModelRouter(llm))
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    task = asyncio.create_task(node.run(ctx))
    await llm.started.wait()
    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    task.cancel()

    result = await task

    assert result.stop is True
    assert len(result.llm_messages) == 1
    assert result.llm_messages[0].role == "assistant"
    assert llm_text(result.llm_messages[0]) == InterruptMessage.USER_STOP.value
    assert result.message_metadata == {
        0: HistoryMetadata(
            interrupted=True,
            partial=False,
            reason=InterruptReason.USER_STOP.value,
            canceled_by="user",
            model_source=ctx.window.model_source,
        )
    }
    assert result.output_text == ""


@pytest.mark.asyncio
async def test_llm_node_reasoning_only_response_does_not_persist_empty_assistant_message():
    runtime = _make_runtime()
    node = LLMNode("llm", SingleModelRouter(ReasoningOnlyLLM()))
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.llm_messages == []
    assert result.reasoning == "hidden plan"
    assert result.output_text == ""


@pytest.mark.asyncio
async def test_llm_node_preserves_done_chunk_reasoning_metadata_for_details_only_stream():
    runtime = _make_runtime()
    node = LLMNode(
        "llm",
        SingleModelRouter(DetailsOnlyReasoningLLM(text="answer", wire_format="openai_responses")),
    )
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert len(result.llm_messages) == 1
    reasoning = result.llm_messages[0].reasoning
    assert reasoning is not None
    assert reasoning.details == [{"type": "reasoning_item", "text": "hidden detail"}]
    assert reasoning.metadata == {"wire_format": "openai_responses"}
    assert serialize_llm_message_to_openai_chat(result.llm_messages[0]) == {
        "role": "assistant",
        "content": "answer",
    }


@pytest.mark.asyncio
async def test_llm_node_stream_interrupt_records_partial_message_instead_of_failing():
    runtime = _make_runtime()
    node = LLMNode("llm", SingleModelRouter(InterruptedStreamLLM()))
    events: list[tuple[EventKind, dict]] = []
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    result = await node.run(ctx)

    assert result.stop is True
    assert len(result.llm_messages) == 1
    assert result.llm_messages[0].role == "assistant"
    assert llm_text(result.llm_messages[0]) == f"partial\n\n{InterruptMessage.STREAM_INTERRUPTED.value}"
    assert result.message_metadata == {
        0: HistoryMetadata(
            interrupted=True,
            partial=True,
            reason="peer closed connection without sending complete message body",
            source="provider_stream",
            model_source=ctx.window.model_source,
        )
    }
    assert result.output_text == "partial"
    assert [payload for kind, payload in events if kind == EventKind.LLM_STREAM_INTERRUPTED] == [
        {
            "partial": True,
            "reason": "peer closed connection without sending complete message body",
            "message": InterruptMessage.STREAM_INTERRUPTED.value,
        }
    ]


@pytest.mark.asyncio
async def test_llm_node_mid_stream_retryable_error_discards_partial_and_restreams(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    llm = MidStreamFailThenSuccessLLM(ssl.SSLError("record layer failure"))
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    result = await node.run(ctx)

    assert llm.calls == 2
    # The discarded partial must not concatenate into the restarted stream.
    assert result.output_text == "ok"
    assert result.stop is False
    retry_events = [payload for kind, payload in events if kind == EventKind.LLM_RETRYING]
    assert [payload["phase"] for payload in retry_events] == ["mid_stream_after_delta"]
    assert [kind for kind, _payload in events].count(EventKind.LLM_STREAM_INTERRUPTED) == 0


@pytest.mark.asyncio
async def test_llm_node_mid_stream_retry_exhaustion_pauses_with_last_partial(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    node = LLMNode("llm", SingleModelRouter(RawTransportInterruptedStreamLLM()))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    result = await node.run(ctx)

    assert result.stop is True
    assert llm_text(result.llm_messages[0]) == f"partial\n\n{InterruptMessage.STREAM_INTERRUPTED.value}"
    assert result.message_metadata[0].source == "provider_stream"
    assert "record layer failure" in result.message_metadata[0].reason
    retry_events = [payload for kind, payload in events if kind == EventKind.LLM_RETRYING]
    assert [payload["phase"] for payload in retry_events] == ["mid_stream_after_delta"] * 9
    assert [kind for kind, _payload in events].count(EventKind.LLM_STREAM_INTERRUPTED) == 1


@pytest.mark.asyncio
async def test_llm_node_mid_stream_non_retryable_error_pauses_without_retry():
    runtime = _make_runtime()
    llm = MidStreamNonRetryableLLM()
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    result = await node.run(ctx)

    assert llm.calls == 1
    assert result.stop is True
    assert llm_text(result.llm_messages[0]) == f"partial\n\n{InterruptMessage.STREAM_INTERRUPTED.value}"
    assert result.message_metadata[0].reason == "model request parameters were rejected"
    interrupted = next(payload for kind, payload in events if kind == EventKind.LLM_STREAM_INTERRUPTED)
    assert interrupted["request_rejection"] == {"status_code": 400, "parameter": "", "partial": True}
    assert [kind for kind, _payload in events if kind == EventKind.LLM_RETRYING] == []


@pytest.mark.asyncio
async def test_llm_node_retries_retryable_setup_failure_before_delta(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    llm = RetryThenSuccessLLM(ssl.SSLError("record layer failure"))
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    result = await node.run(ctx)

    assert llm.calls == 2
    assert result.output_text == "ok"
    retry_events = [payload for kind, payload in events if kind == EventKind.LLM_RETRYING]
    assert retry_events == [
        {
            "attempt": 1,
            "max_retries": 9,
            "next_attempt": 2,
            "delay_seconds": 1.0,
            "error_type": "SSLError",
            "phase": "stream_setup_or_pre_delta",
        }
    ]


@pytest.mark.asyncio
async def test_llm_node_retries_pre_delta_transport_failure(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    llm = RetryThenSuccessLLM(httpx.RemoteProtocolError("server disconnected before model output"))
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    result = await node.run(ctx)

    assert llm.calls == 2
    assert result.output_text == "ok"
    assert [kind for kind, _payload in events].count(EventKind.LLM_RETRYING) == 1


@pytest.mark.asyncio
async def test_llm_node_retry_exhausted_reports_attempts(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    llm = AlwaysFailingLLM(ssl.SSLError("record layer failure"))
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    with pytest.raises(RuntimeError, match="failed after 10 attempts"):
        await node.run(ctx)

    assert llm.calls == 10
    assert [payload["attempt"] for kind, payload in events if kind == EventKind.LLM_RETRYING] == list(range(1, 10))


@pytest.mark.asyncio
async def test_llm_node_retry_delays_override_sets_budget():
    runtime = _make_runtime()
    llm = AlwaysFailingLLM(ssl.SSLError("record layer failure"))
    node = LLMNode("llm", SingleModelRouter(llm), retry_delays=(0.0,))
    ctx = await _llm_node_context(runtime)

    with pytest.raises(RuntimeError, match="failed after 2 attempts"):
        await node.run(ctx)

    assert llm.calls == 2


@pytest.mark.asyncio
async def test_llm_node_does_not_retry_non_retryable_status(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    llm = AlwaysFailingLLM(StatusCodeError(401))
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    with pytest.raises(StatusCodeError):
        await node.run(ctx)

    assert llm.calls == 1
    assert [kind for kind, _payload in events if kind == EventKind.LLM_RETRYING] == []


@pytest.mark.asyncio
async def test_llm_node_preserves_stream_setup_failures_as_node_errors():
    runtime = _make_runtime()
    node = LLMNode("llm", SingleModelRouter(ConnectFailingLLM()))
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    with pytest.raises(RuntimeError, match="connect failed"):
        await node.run(ctx)


@pytest.mark.asyncio
async def test_interrupted_message_metadata_is_persisted():
    runtime = _make_runtime()
    llm = SlowStreamingLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.begin_turn("start")
    graph = build_react_graph(runtime.model_router, runtime.executor)
    engine = GraphEngine(max_auto_steps=runtime.max_auto_steps)

    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "frontend stop signal"
    task = asyncio.create_task(engine.run(graph, runtime.run))
    await llm.started.wait()
    task.cancel()
    await task

    messages = [item for item in runtime.history.items(kind=HistoryItemKind.MESSAGE)]
    interrupted = messages[-1]

    assert interrupted.content.role == "assistant"
    assert interrupted.metadata.interrupted is True
    assert interrupted.metadata.partial is True
    assert interrupted.metadata.reason == "frontend stop signal"
    assert interrupted.metadata.canceled_by == "user"
