from __future__ import annotations

import asyncio
import threading
import time

import pytest

from austere.core.llm.messages import llm_message_text
from austere.core.llm.openai_responses import (
    OpenAIResponsesStreamParseState,
    finish_openai_responses_stream,
    parse_openai_responses_stream_event,
)
from austere.core.persistence.web_pages import WebPage
from austere.core.prompts.web_reader import WEB_READER_PROMPT
from austere.core.tools.implementations.web import reader as reader_module
from austere.core.tools.implementations.web.query import WebFetchService
from austere.core.tools.implementations.web.reader import WebReader
from austere.core.tools.implementations.web.reading_budget import ENCODING_CHUNK_CHARS, ReadingBudget
from tests.helpers.web_fetch import FakeWebReader


def _page(text="Source facts."):
    return WebPage("a" * 64, "https://example.com/", "https://example.com/", "now", "text/plain", text)


class _BlockingEncoder:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.data_calls = 0
        self.threads = []

    def encode_ordinary(self, text):
        self.threads.append(threading.get_ident())
        if text != WEB_READER_PROMPT:
            self.data_calls += 1
            self.entered.set()
            self.release.wait(3)
            self.finished.set()
        return [0] * len(text)


@pytest.fixture
def blocked_encoder(monkeypatch):
    import tiktoken

    encoder = _BlockingEncoder()
    monkeypatch.setattr(tiktoken, "get_encoding", lambda _: encoder)
    try:
        yield encoder
    finally:
        encoder.release.set()


@pytest.mark.asyncio
async def test_counting_timeout_does_not_wait_for_blocked_worker(blocked_encoder):
    llm = FakeWebReader()
    started = time.monotonic()
    task = asyncio.create_task(WebReader(llm).read("Read", _page("a" * 80_000), deadline=started + 0.2))
    try:
        assert await asyncio.to_thread(blocked_encoder.entered.wait, 1)
        result = await asyncio.wait_for(task, 0.5)
        assert result.timed_out
        assert not result.complete
        assert not llm.requests
        assert not blocked_encoder.finished.is_set()
        assert time.monotonic() - started < 1
        assert threading.get_ident() not in blocked_encoder.threads
    finally:
        blocked_encoder.release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert await asyncio.to_thread(blocked_encoder.finished.wait, 1)
    assert blocked_encoder.data_calls == 1


@pytest.mark.asyncio
async def test_user_cancel_interrupts_counting_without_a_late_model_call(blocked_encoder):
    llm = FakeWebReader()
    task = asyncio.create_task(WebReader(llm).read("Read", _page("a" * 80_000), deadline=time.monotonic() + 10))
    try:
        assert await asyncio.to_thread(blocked_encoder.entered.wait, 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 0.5)
        assert not blocked_encoder.finished.is_set()
        assert not llm.requests
    finally:
        blocked_encoder.release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert await asyncio.to_thread(blocked_encoder.finished.wait, 1)
    assert blocked_encoder.data_calls == 1


@pytest.mark.asyncio
async def test_encoding_calls_are_bounded_and_stop_between_chunks(monkeypatch):
    import tiktoken

    seen = []
    budget = ReadingBudget(time.monotonic() + 5)

    class Encoder:
        def encode_ordinary(self, text):
            seen.append(text)
            if text != WEB_READER_PROMPT:
                budget.stop()
            return [0] * len(text)

    monkeypatch.setattr(tiktoken, "get_encoding", lambda _: Encoder())
    with pytest.raises(TimeoutError):
        await budget.count("a" * 80_000)
    assert max(map(len, seen)) <= ENCODING_CHUNK_CHARS
    assert len(seen) == 2  # System prompt and one chunk, then cooperative stop.


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["_prepare", "_segment_end", "_overlap_start", "_summary"])
async def test_cpu_phases_are_covered_by_the_same_timeout(monkeypatch, phase):
    entered, release = threading.Event(), threading.Event()

    # Initialization is outside this test's phase-specific deadline, so cold
    # tokenizer caches cannot cause it to expire before reaching the phase.
    await ReadingBudget(time.monotonic() + 5).count("warm-up")
    monkeypatch.setattr(reader_module, "MAX_INPUT_TOKENS", 600)

    def prepare(*args):
        entered.set()
        release.wait(3)
        raise AssertionError("Late worker result must never reach the reader")

    monkeypatch.setattr(WebReader, phase, staticmethod(prepare))
    llm = FakeWebReader()
    material = _page("\n".join("Source facts. " * 10 for _ in range(200)))
    task = asyncio.create_task(WebReader(llm).read("Read", material, deadline=time.monotonic() + 0.2))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        result = await asyncio.wait_for(task, 0.5)
        assert result.timed_out
        assert len(llm.requests) == (1 if phase in {"_overlap_start", "_summary"} else 0)
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_expired_deadline_skips_preparation_and_tokenizer(monkeypatch):
    def forbidden(*args):
        raise AssertionError("Expired work must not start")

    monkeypatch.setattr(WebReader, "_prepare", staticmethod(forbidden))
    result = await WebReader(FakeWebReader()).read("Read", _page(), deadline=time.monotonic() - 1)
    assert result.timed_out
    assert not result.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("literal", ["<|endoftext|>", "<|fim_prefix|>", "<|fim_middle|>", "<|fim_suffix|>"])
async def test_special_token_spellings_remain_normal_source_text(literal):
    source = f"This documentation explains the literal {literal}."
    llm = FakeWebReader(answer=source)
    result = await WebReader(llm).read(f"Explain {literal}.", _page(source), deadline=time.monotonic() + 5)
    assert result.complete
    assert result.answer == source
    assert not result.limitation
    assert llm_message_text(llm.requests[0][0][-1]).endswith(source)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["incomplete", "completed"])
async def test_responses_finish_status_reaches_tool_partial_flag(status):
    class ResponsesReader(FakeWebReader):
        async def generate_stream(self, *args, **kwargs):
            state = OpenAIResponsesStreamParseState()
            for event in [
                {"type": "response.output_text.delta", "delta": "Available answer text"},
                {
                    "type": f"response.{status}",
                    "response": {
                        "status": status,
                        "incomplete_details": {"reason": "max_output_tokens"},
                    },
                },
            ]:
                for chunk in parse_openai_responses_stream_event(event, state):
                    yield chunk
            yield finish_openai_responses_stream(state)

    class CachedService(WebFetchService):
        def _acquire(self, *args):
            return _page(), True

    result = await CachedService(llm_factory=ResponsesReader).web_fetch("Read", "https://example.com/")
    assert result.status == "ok"
    assert "Available answer text" in result.text
    assert result.display_metadata["web_fetch"]["partial"] is (status == "incomplete")
    assert ("did not finish generating" in result.text) is (status == "incomplete")
    # All source text was provided; only the output was incomplete.
    assert "Only part of the source was read" not in result.text


@pytest.mark.asyncio
async def test_incomplete_segment_is_not_hidden_by_successful_summary(monkeypatch):
    monkeypatch.setattr(reader_module, "MAX_INPUT_TOKENS", 800)

    class Reader(FakeWebReader):
        async def generate_stream(self, *args, **kwargs):
            async for chunk in super().generate_stream(*args, **kwargs):
                if chunk.delta_type == "done" and len(self.requests) == 1:
                    chunk.finish_reason = "incomplete"
                yield chunk

    llm = Reader()
    result = await WebReader(llm).read(
        "Read",
        _page("\n".join("Source facts. " * 10 for _ in range(80))),
        deadline=time.monotonic() + 5,
    )
    assert result.complete
    assert len(llm.requests) > 2
    assert "did not finish generating" in result.limitation
