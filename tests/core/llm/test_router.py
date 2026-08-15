from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm import BaseLLM, LLMCallResult, ModelCapabilities, SingleModelRouter, StreamChunk
from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes import LLMNode
from austere.core.runtime.interrupts import InterruptMessage, InterruptReason, InterruptStateKey
from austere.core.runtime.run import RunState
from tests.helpers.llm_messages import llm_from_dict, llm_text


class DummyLLM(BaseLLM):
    def __init__(self, *, capabilities: ModelCapabilities | None = None):
        super().__init__(
            model_name="dummy",
            api_key="not-needed",
            base_url="http://127.0.0.1/v1",
            capabilities=capabilities,
        )

    async def generate(self, messages: list[dict], tools: list[dict] | None = None, **kwargs) -> LLMCallResult:
        return LLMCallResult(usage={}, message_raw={"role": "assistant", "content": "ok"})

    async def generate_stream(
        self, messages: list[dict], tools: list[dict] | None = None, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class RecordingRouter:
    def __init__(self, llm: DummyLLM):
        self.llm = llm
        self.calls: list[tuple[str, str]] = []

    async def acquire(self, node_id: str, purpose: str) -> DummyLLM:
        self.calls.append((node_id, purpose))
        return self.llm


class SlowAcquireRouter:
    def __init__(self):
        self.started = asyncio.Event()

    async def acquire(self, node_id: str, purpose: str) -> DummyLLM:
        self.started.set()
        await asyncio.sleep(30)
        return DummyLLM()


@pytest.mark.asyncio
async def test_single_model_router_returns_same_model_for_any_node_or_purpose():
    llm = DummyLLM()
    router = SingleModelRouter(llm)

    assert await router.acquire("llm", "react") is llm
    assert await router.acquire("compact", "compact") is llm


@pytest.mark.asyncio
async def test_llm_node_acquires_model_at_run_time():
    llm = DummyLLM()
    router = RecordingRouter(llm)
    node = LLMNode("llm", router, purpose="react")

    assert router.calls == []

    result = await node.run(
        NodeContext(
            window=ContextWindow(
                llm_messages=[llm_from_dict(message) for message in [{"role": "user", "content": "hello"}]]
            ),
            history=HistoryStore(),
            state=RunState(),
            run_id="run-1",
            step_id="step-1",
            node_id="llm",
            emit=lambda _kind, _payload: None,
        )
    )

    assert result.output_text == "ok"
    assert router.calls == [("llm", "react")]


@pytest.mark.asyncio
async def test_llm_node_user_stop_during_model_acquire_records_interruption_message():
    router = SlowAcquireRouter()
    node = LLMNode("llm", router, purpose="react")
    state = RunState()
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "user", "content": "hello"}]]
        ),
        history=HistoryStore(),
        state=state,
        run_id="run-1",
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    task = asyncio.create_task(node.run(ctx))
    await router.started.wait()
    state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    task.cancel()

    result = await task

    assert result.stop is True
    assert [message.role for message in result.llm_messages] == ["assistant"]
    assert [llm_text(message) for message in result.llm_messages] == [InterruptMessage.USER_STOP.value]
    assert result.message_metadata == {
        0: HistoryMetadata(
            interrupted=True,
            partial=False,
            reason=InterruptReason.USER_STOP.value,
            canceled_by="user",
        )
    }


def test_base_llm_capabilities_default_to_unknown():
    capabilities = DummyLLM().capabilities

    assert capabilities == ModelCapabilities()


def test_chat_completions_capabilities_are_not_request_kwargs():
    capabilities = ModelCapabilities(tool_calling=True, json_mode=True, context_window=128000)

    llm = ChatCompletionsCompatibleLLM(
        model_name="test-model",
        api_key="not-needed",
        base_url="http://127.0.0.1/v1",
        capabilities=capabilities,
        temperature=0.2,
    )

    # Partial capabilities override only the fields they set; unset fields inherit
    # the class defaults (None == inherit), so explicit fields win and the rest
    # fall back to ChatCompletionsCompatibleLLM defaults.
    assert llm.capabilities.tool_calling is True
    assert llm.capabilities.json_mode is True
    assert llm.capabilities.context_window == 128000
    assert llm.capabilities.stream_usage is True  # inherited from class default
    assert llm.capabilities.parallel_tool_calls is True  # inherited from class default
    # The key invariant: capabilities never leak into the request kwargs.
    assert llm.kwargs == {"temperature": 0.2}
