from __future__ import annotations

import asyncio

import pytest

import austere
from austere.core.llm import LLMFactory, StreamChunk
from austere.core.llm.errors import LLMProviderStreamError
from tests.helpers.sdk_api import _FinalOnlyLLM


def config(tmp_path, **kwargs):
    return austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory", **kwargs)


@pytest.mark.asyncio
async def test_stream_and_ask_share_result_contract(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: _FinalOnlyLLM()))
    async with austere.Client(config(tmp_path)) as client:
        normal = await client.ask("first")
        async with client.stream("second") as turn:
            events = [event async for event in turn]
            result = await turn.result()
        assert [e.type for e in events] == ["turn_started", "text_delta", "message_completed", "turn_finished"]
        assert [e.sequence for e in events] == list(range(1, len(events) + 1))
        assert events[-1].result is result
        assert events[1].message_id == events[2].message.id
        assert all(e.turn_id == result.turn_id and e.run_id == result.run_id for e in events)
        assert result.answer == normal.answer
        assert result.usage == normal.usage
        assert [m.content for m in result.messages] == ["second", "ok"]


@pytest.mark.asyncio
async def test_retry_resets_only_current_message_and_hides_reasoning(monkeypatch, tmp_path):
    class RetryingLLM:
        count = 0

        async def generate_stream(self, messages, tools=None):
            self.count += 1
            yield StreamChunk(delta_type="reasoning", text="private reasoning")
            if self.count == 1:
                yield StreamChunk(delta_type="text", text="A")
                raise LLMProviderStreamError("busy", error_type="overloaded_error")
            yield StreamChunk(delta_type="text", text="B")
            yield StreamChunk(delta_type="done")

    llm = RetryingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    async with austere.Client(config(tmp_path, retry_delays=[0.001])) as client:
        async with client.stream("hello") as turn:
            events = [e async for e in turn]
            result = await turn.result()
    text = ""
    for event in events:
        if event.type == "text_reset":
            text = ""
        elif event.type == "text_delta":
            text += event.text
    assert text == result.answer == "B"
    assert sum(e.type == "text_reset" for e in events) == 1
    assert "private reasoning" not in repr(events)


@pytest.mark.asyncio
async def test_stream_error_delivers_terminal_partial_before_raising(monkeypatch, tmp_path):
    class BrokenLLM:
        async def generate_stream(self, messages, tools=None):
            yield StreamChunk(delta_type="text", text="partial")
            raise LLMProviderStreamError("bad request", error_type="invalid_request_error")

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: BrokenLLM()))
    events = []
    async with austere.Client(config(tmp_path)) as client:
        async with client.stream("hello") as turn:
            with pytest.raises(austere.AustereExecutionError) as caught:
                async for event in turn:
                    events.append(event)
            assert caught.value.code == "stream_interrupted"
            assert str(caught.value) == "model request parameters were rejected"
            assert "bad request" not in repr(events)
            assert "bad request" not in caught.value.partial_result.error.message
            assert caught.value.partial_result.error.message == str(caught.value)
            assert events[-1].type == "turn_finished"
            assert events[-1].result is caught.value.partial_result
            with pytest.raises(austere.AustereExecutionError) as repeated:
                await turn.result()
            assert repeated.value is caught.value


@pytest.mark.asyncio
async def test_early_exit_and_stop_before_first_schedule(monkeypatch, tmp_path):
    calls = []

    class NeverCalled:
        async def generate_stream(self, messages, tools=None):
            calls.append(True)
            yield StreamChunk(delta_type="text", text="unexpected")

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: NeverCalled()))
    async with austere.Client(config(tmp_path)) as client:
        async with client.stream("hello") as turn:
            async for event in turn:
                assert event.type == "turn_started"
                break
        result = await turn.result()
        assert result.finish_reason == "consumer_closed"
        assert calls == []
        assert not client.request_stop()
        async with client.stream("again") as second:
            assert second.request_stop()
            events = [e async for e in second]
        assert events[-1].result.finish_reason == "user_stop"


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["MAX_BUFFER_EVENTS", "MAX_BUFFER_BYTES"])
async def test_buffer_overflow_is_explicit_and_cannot_block_terminal(monkeypatch, tmp_path, limit):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: _FinalOnlyLLM()))
    monkeypatch.setattr("austere.api.stream." + limit, 1)
    async with austere.Client(config(tmp_path)) as client:
        async with client.stream("hello") as turn:
            with pytest.raises(austere.AustereExecutionError) as caught:
                await turn.result()
            assert caught.value.code == "event_buffer_overflow"
            events = [e async for e in turn]
            assert events[-1].type == "turn_finished"
            assert events[-1].result is caught.value.partial_result
            assert not client.request_stop()


@pytest.mark.asyncio
async def test_tool_lifecycle_has_matching_call_ids(monkeypatch, tmp_path):
    from tests.helpers.sdk_api import ToolThenAnswer

    llm = ToolThenAnswer("read_file", {"file_path": "notes.txt"})
    (tmp_path / "notes.txt").write_text("hello")
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    async with austere.Client(config(tmp_path)) as client:
        async with client.stream("read notes") as turn:
            events = [e async for e in turn]
            result = await turn.result()
    starts = [e for e in events if e.type == "tool_started"]
    ends = [e for e in events if e.type == "tool_completed"]
    assert len(starts) == len(ends) == 1
    assert starts[0].tool_call_id == ends[0].tool_call.id == result.tool_calls[0].id
    assert ends[0].tool_call.status == "ok"


@pytest.mark.asyncio
async def test_stream_consumer_cancellation_cleans_up(monkeypatch, tmp_path):
    from tests.helpers.sdk_api import BlockingLLM

    llm = BlockingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    async with austere.Client(config(tmp_path)) as client:

        async def consume():
            async with client.stream("hello") as turn:
                async for _ in turn:
                    pass

        task = asyncio.create_task(consume())
        await llm.entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert llm.exited.is_set()
        assert not client.request_stop()
