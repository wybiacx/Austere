from __future__ import annotations

import asyncio

import httpx2
import openai
import pytest

from austere.core.agents.react import build_manual_compact_graph
from austere.core.context import HistoryStore, TiktokenCounter
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.errors import LLMProviderStreamError, LLMRequestRejected
from austere.core.llm.messages import LLMMessage, TextBlock, llm_message_text
from austere.core.orchestration.engine import GraphEngine
from austere.core.prompts.catalog import COMPACT_TASK_MESSAGE
from austere.core.runtime.run import Run


class SummaryLLM:
    def __init__(self, *, window=200_000, reject=False, derail=False, fail_correction=False, cancel_correction=False):
        self.capabilities = ModelCapabilities(context_window=window)
        self.reject = reject
        self.derail = derail
        self.fail_correction = fail_correction
        self.cancel_correction = cancel_correction
        self.waiting = asyncio.Event()
        self.calls = []

    async def generate_stream(self, messages, tools=None):
        self.calls.append(messages)
        if self.reject:
            raise LLMProviderStreamError("context length exceeded", error_type="context_length_exceeded")
        if len(self.calls) == 2:
            if self.fail_correction:
                raise RuntimeError("correction failed")
            if self.cancel_correction:
                self.waiting.set()
                await asyncio.Future()
        content = (
            "invalid reply " * 1000 if self.derail and len(self.calls) == 1 else "<summary>retained facts</summary>"
        )
        yield StreamChunk(delta_type="text", text=content)
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _graph(model):
    return build_manual_compact_graph(
        SingleModelRouter(model),
        compact_context=AdaptiveHistoryBuilder(token_budget=0, token_counter=TiktokenCounter()),
    )


def _run(text="source facts"):
    history = HistoryStore()
    history.append_summary("previous facts")
    history.append_message(LLMMessage(role="user", content=[TextBlock(text)]))
    return Run(id="summary-capacity", history=history)


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [None, 200_000, 1_000_000, 4096])
async def test_summary_has_no_independent_input_budget(window):
    model = SummaryLLM(window=window)
    run = _run("evidence " * 165_000)
    source = [item.content for item in run.history.items()]
    await GraphEngine().run(_graph(model), run)
    assert len(model.calls) == 1
    assert TiktokenCounter().count(model.calls[0]) > 160_000
    assert llm_message_text(model.calls[0][-1]) == COMPACT_TASK_MESSAGE
    assert llm_message_text(model.calls[0][-2]) == source[-1].content[0].text
    assert run.history.latest_summary().content == "retained facts"
    assert [item.content for item in run.history.items()][: len(source)] == source


@pytest.mark.asyncio
@pytest.mark.parametrize("wire_error", ["stream", "sdk_capacity", "sdk_config"])
async def test_rejected_input_is_not_split_or_retried_and_history_is_unchanged(wire_error):
    model = SummaryLLM(reject=True)
    if wire_error != "stream":
        body = {"message": "context length exceeded" if wire_error == "sdk_capacity" else "unsupported parameter"}
        response = httpx2.Response(400, request=httpx2.Request("POST", "https://test.invalid"))
        error = openai.BadRequestError(body["message"], response=response, body=body)

        async def rejected(messages, tools=None):
            model.calls.append(messages)
            raise error
            yield  # This is an async stream, even when rejected before its first chunk.

        model.generate_stream = rejected
    run = _run("source " * 3000)
    original = list(run.history.items())
    with pytest.raises(LLMProviderStreamError if wire_error == "stream" else LLMRequestRejected) as caught:
        await GraphEngine().run(_graph(model), run)
    if wire_error != "stream":
        assert caught.value.request_rejection.status_code == 400
        assert caught.value.request_rejection.parameter == ""
        assert not caught.value.request_rejection.partial
    assert len(model.calls) == 1
    assert list(run.history.items()) == original
    assert run.state.current_node == "compact"
    assert "compact_completed" not in run.state.data


@pytest.mark.asyncio
async def test_correction_retains_source_not_bad_reply_and_accounts_for_usage():
    model = SummaryLLM(derail=True)
    run = _run()
    await GraphEngine().run(_graph(model), run)
    assert len(model.calls) == 2
    assert model.calls[1][:-1] == model.calls[0]
    assert not any("invalid reply" in llm_message_text(message) for message in model.calls[1])
    assert run.state.steps[0].usage.total_tokens == 30
    assert len(list(run.history.items(kind=HistoryItemKind.SUMMARY))) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_failed_or_cancelled_correction_preserves_history_and_completed_usage(cancel):
    model = SummaryLLM(derail=True, fail_correction=not cancel, cancel_correction=cancel)
    run = _run()
    original = list(run.history.items())
    if cancel:
        task = asyncio.create_task(GraphEngine().run(_graph(model), run))
        await asyncio.wait_for(model.waiting.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(RuntimeError, match="correction failed"):
            await GraphEngine().run(_graph(model), run)
    assert list(run.history.items()) == original
    assert run.state.current_node == "compact"
    assert "compact_completed" not in run.state.data
    assert run.state.steps[-1].usage.total_tokens == 15
