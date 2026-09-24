from __future__ import annotations

import asyncio
import re

import httpx
import openai
import pytest

from austere.core.agents.react import build_manual_compact_graph
from austere.core.context import HistoryStore, TiktokenCounter
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.compaction import (
    SummaryBudget,
    SummaryCapacityError,
    batch_messages,
    is_context_capacity_error,
    split_compaction_input,
)
from austere.core.context.history_store import HistoryItemKind
from austere.core.context.window import ContextWindow
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.errors import LLMProviderStreamError
from austere.core.llm.messages import LLMMessage, TextBlock, llm_message_text
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.summarize_node import SummarizeNode
from austere.core.prompts.catalog import COMPACT_SHORTEN_MESSAGE
from austere.core.prompts.profiles import compact_profile
from austere.core.runtime.run import Run, RunState
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult


class BoundedSummaryLLM:
    def __init__(self, *, declared=4096, actual=4096, scale=1, fail_at=None, cancel_at=None, derail=False):
        self.capabilities = ModelCapabilities(context_window=declared)
        self.actual, self.scale = actual, scale
        self.fail_at, self.cancel_at, self.derail = fail_at, cancel_at, derail
        self.calls = []
        self.accepted = []
        self.waiting = asyncio.Event()
        self.counter = TiktokenCounter()

    async def generate_stream(self, messages, tools=None):
        tokens = self.counter.count(messages, include_image_payload=False)
        output = 512  # The service reserves output independently of the caller.
        self.calls.append((messages, tokens, output))
        if tokens * self.scale + output > self.actual:
            raise LLMProviderStreamError("too much input", error_type="context_length_exceeded")
        self.accepted.append(messages)
        if len(self.accepted) == self.fail_at:
            raise RuntimeError("second batch failed")
        if len(self.accepted) == self.cancel_at:
            self.waiting.set()
            await asyncio.Future()
        text = (
            "bad reply " * 250
            if self.derail and len(self.accepted) == 1
            else f"<summary>stage-{len(self.accepted)}</summary>"
        )
        yield StreamChunk(delta_type="text", text=text)
        yield StreamChunk(
            delta_type="done",
            usage={
                "prompt_tokens": tokens * self.scale,
                "completion_tokens": 10,
                "total_tokens": tokens * self.scale + 10,
            },
        )


def _history():
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="large",
            tool_name="read_file",
            arguments={"file_path": "long.txt"},
            result=ToolResult(status="ok", text="中文🙂 evidence\n" * 3000),
        )
    )
    return history


def _builder():
    return AdaptiveHistoryBuilder(token_budget=0, token_counter=TiktokenCounter(), prompt_profile=compact_profile())


async def _context(history, window=None):
    return NodeContext(
        window=window or await _builder().build(history, node_id="compact"),
        history=history,
        state=RunState(),
        run_id="run",
        step_id="step",
        node_id="compact",
        emit=lambda *_: None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("declared", [None, 200_000, 1_000_000])
async def test_large_model_does_not_split_at_the_old_32k_fallback(declared):
    history = HistoryStore()
    history.append_message(LLMMessage(role="user", content=[TextBlock("evidence " * 50_000)]))
    model = BoundedSummaryLLM(declared=declared, actual=declared or 200_000)
    ctx = await _context(history)

    result = await SummarizeNode("compact", SingleModelRouter(model)).run(ctx)

    assert result.summary == "stage-1"
    assert len(model.calls) == len(model.accepted) == 1
    assert 32_000 < model.calls[0][1] < 160_000
    assert model.accepted[0] == ctx.window.llm_messages


@pytest.mark.asyncio
async def test_rollup_covers_single_large_result_and_old_summary_atomically():
    history = _history()
    history.append_summary("older facts " * 2000)
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="new",
            tool_name="read_file",
            arguments={},
            result=ToolResult(status="ok", text="new 中文🙂\n" * 3000),
        )
    )
    original = list(history.items())
    ctx = await _context(history)
    _, source = split_compaction_input(ctx.window.llm_messages)
    model = BoundedSummaryLLM()

    result = await SummarizeNode("compact", SingleModelRouter(model)).run(ctx)

    assert len(model.accepted) > 1
    fragments = []
    cursor = 0
    for index, messages in enumerate(model.accepted):
        text = llm_message_text(messages[-1])
        match = re.search(r"\[transcript fragment at characters (\d+):(\d+)\]\n(.*)\n</transcript>$", text, re.S)
        assert match
        start, end = map(int, match.group(1, 2))
        assert start == cursor and end > start
        assert match.group(3) == source[start:end]
        if index:
            assert f"stage-{index}" in text
        fragments.append(match.group(3))
        cursor = end
    assert "".join(fragments) == source
    assert list(history.items()) == original
    assert result.summary == f"stage-{len(model.accepted)}"
    assert result.usage.total_tokens == sum(tokens + 10 for _, tokens, _ in model.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("declared, actual, scale", [(None, 16000, 1), (32000, 32000, 2)])
async def test_explicit_capacity_rejection_shrinks_requests_without_skipping_source(declared, actual, scale):
    model = BoundedSummaryLLM(declared=declared, actual=actual, scale=scale)
    ctx = await _context(_history())
    _, source = split_compaction_input(ctx.window.llm_messages)
    result = await SummarizeNode("compact", SingleModelRouter(model)).run(ctx)
    assert result.summary
    assert len(model.calls) > len(model.accepted)
    for index, (_, tokens, output) in enumerate(model.calls[:-1]):
        if tokens * scale + output > actual:
            assert model.calls[index + 1][1] < tokens
    for messages in model.accepted:
        assert model.counter.count(messages, include_image_payload=False) * scale + model.calls[0][2] <= actual
    fragments = []
    cursor = 0
    for messages in model.accepted:
        match = re.search(
            r"\[transcript fragment at characters (\d+):(\d+)\]\n(.*)\n</transcript>$",
            llm_message_text(messages[-1]),
            re.S,
        )
        assert match
        start, end = map(int, match.group(1, 2))
        assert start == cursor and end > start
        fragments.append(match.group(3))
        cursor = end
    assert "".join(fragments) == source


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message, capacity_error",
    [("context length exceeded", True), ("unsupported parameter: temperature", False)],
)
async def test_sdk_400_only_recovers_explicit_capacity_errors(message, capacity_error):
    history = HistoryStore()
    history.append_message(LLMMessage(role="user", content=[TextBlock("evidence " * 40_000)]))
    original = list(history.items())
    errors = []

    class SDKErrorSummaryLLM(BoundedSummaryLLM):
        async def generate_stream(self, messages, tools=None):
            assert list(history.items()) == original
            try:
                async for chunk in super().generate_stream(messages, tools):
                    yield chunk
            except LLMProviderStreamError:
                body = {"message": message, "type": "invalid_request_error", "code": None}
                response = httpx.Response(
                    400,
                    request=httpx.Request("POST", "https://test.invalid/v1/chat/completions"),
                    json={"error": body},
                )
                error = openai.BadRequestError(message, response=response, body=body)
                errors.append(error)
                raise error from None

    model = SDKErrorSummaryLLM(declared=None, actual=32_000)
    ctx = await _context(history)
    _, source = split_compaction_input(ctx.window.llm_messages)
    assert 32_000 < model.counter.count(ctx.window.llm_messages, include_image_payload=False) < 160_000
    run = Run(id="sdk-capacity", history=history)
    graph = build_manual_compact_graph(SingleModelRouter(model), compact_context=_builder())
    if not capacity_error:
        with pytest.raises(openai.BadRequestError) as caught:
            await GraphEngine().run(graph, run)
        assert caught.value is errors[0]
        assert len(model.calls) == 1
        assert model.accepted == []
        assert list(history.items()) == original
        assert run.state.current_node == "compact"
        assert "compact_completed" not in run.state.data
        return

    await GraphEngine().run(graph, run)

    assert errors and len(model.accepted) > 1
    for index, (_, tokens, output) in enumerate(model.calls[:-1]):
        if tokens + output > model.actual:
            assert model.calls[index + 1][1] < tokens
    fragments = []
    cursor = 0
    for index, messages in enumerate(model.accepted):
        assert model.counter.count(messages, include_image_payload=False) + 512 <= model.actual
        text = llm_message_text(messages[-1])
        match = re.search(r"\[transcript fragment at characters (\d+):(\d+)\]\n(.*)\n</transcript>$", text, re.S)
        assert match
        start, end = map(int, match.group(1, 2))
        assert start == cursor and end > start
        assert match.group(3) == source[start:end]
        if index:
            assert f"stage-{index}" in text
        fragments.append(match.group(3))
        cursor = end
    assert "".join(fragments) == source
    assert list(history.items())[: len(original)] == original
    summaries = list(history.items(kind=HistoryItemKind.SUMMARY))
    assert len(summaries) == 1
    assert summaries[0].content == f"stage-{len(model.accepted)}"
    compact_step = next(step for step in run.state.steps if step.node_id == "compact")
    assert compact_step.usage.total_tokens == sum(
        model.counter.count(messages, include_image_payload=False) + 10 for messages in model.accepted
    )


@pytest.mark.asyncio
async def test_corrective_request_also_respects_capacity_and_accounts_for_all_calls():
    model = BoundedSummaryLLM(derail=True)
    result = await SummarizeNode("compact", SingleModelRouter(model)).run(await _context(_history()))
    assert result.summary
    assert len(model.calls) == len(model.accepted)
    assert all(tokens + output <= 4096 for _, tokens, output in model.calls)
    assert result.usage.total_tokens == sum(tokens + 10 for _, tokens, _ in model.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_later_batch_failure_or_cancel_does_not_commit_partial_summary(cancel):
    history = _history()
    original = list(history.items())
    model = BoundedSummaryLLM(cancel_at=2 if cancel else None, fail_at=None if cancel else 2)
    run = Run(id="atomic-summary", history=history)
    graph = build_manual_compact_graph(SingleModelRouter(model), compact_context=_builder())
    if cancel:
        task = asyncio.create_task(GraphEngine().run(graph, run))
        await model.waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(RuntimeError, match="second batch failed"):
            await GraphEngine().run(graph, run)
    assert list(history.items()) == original
    assert run.state.current_node == "compact"
    assert "compact_completed" not in run.state.data
    assert run.state.steps[-1].usage.total_tokens == model.calls[0][1] + 10


@pytest.mark.asyncio
@pytest.mark.parametrize("shrinks", [False, True])
async def test_accumulated_summary_gets_one_bounded_shortening_attempt(shrinks):
    class CharCounter:
        def count(self, messages, **kwargs):
            return sum(len(llm_message_text(message)) for message in messages)

    counter = CharCounter()
    budget = SummaryBudget(input_tokens=counter.count(batch_messages([], "", "", offset=0)) + 60, counter=counter)
    calls = []

    async def summarize(messages):
        assert budget.fits(messages)
        calls.append(messages)
        if any(llm_message_text(message) == COMPACT_SHORTEN_MESSAGE for message in messages):
            return "s" if shrinks else "r" * 100
        return "r" * 100 if len(calls) == 1 else "s"

    node = SummarizeNode("compact", SingleModelRouter(BoundedSummaryLLM()))
    if shrinks:
        assert await node._summarize_batches([], "abcdef" * 30, summarize, budget) == "s"
    else:
        with pytest.raises(SummaryCapacityError, match="did not shrink"):
            await node._summarize_batches([], "abcdef" * 30, summarize, budget)
    assert sum(any(llm_message_text(message) == COMPACT_SHORTEN_MESSAGE for message in call) for call in calls) == 1


@pytest.mark.asyncio
async def test_oversized_unmarked_custom_context_fails_without_sending():
    model = BoundedSummaryLLM()
    ctx = await _context(
        HistoryStore(), ContextWindow(llm_messages=[LLMMessage(role="user", content=[TextBlock("x " * 9000)])])
    )
    with pytest.raises(SummaryCapacityError, match="custom compact_context"):
        await SummarizeNode("compact", SingleModelRouter(model)).run(ctx)
    assert model.calls == []


@pytest.mark.parametrize("error_type", ["invalid_request_error", "rate_limit_error", "authentication_error"])
def test_non_capacity_errors_are_not_reclassified(error_type):
    assert not is_context_capacity_error(LLMProviderStreamError("invalid configuration", error_type=error_type))


def test_anthropic_too_long_prompt_message_is_recognized():
    assert is_context_capacity_error(
        LLMProviderStreamError("prompt is too long: 5000 > 4096", error_type="invalid_request_error")
    )
