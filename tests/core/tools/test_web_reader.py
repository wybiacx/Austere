from __future__ import annotations

import asyncio
import time
from copy import deepcopy

import pytest

from austere.core.llm.base import StreamChunk
from austere.core.llm.errors import LLMProviderStreamError
from austere.core.llm.messages import llm_message_text
from austere.core.persistence.web_pages import WebPage
from austere.core.tools.implementations.web import reader as reader_module
from austere.core.tools.implementations.web.reader import WebReader
from austere.core.tools.implementations.web.reading_budget import ReadingBudget
from tests.helpers.web_fetch import FakeWebReader


def _page(text):
    return WebPage("a" * 64, "https://example.com", "https://example.com", "2026-09-20", "text/plain", text)


@pytest.mark.asyncio
async def test_single_read_returns_freeform_answer_without_numbering_the_source():
    page = _page("The condition is Tuesday.\nMonday is excluded.")
    answer = "## Conditions\n\n| Day | Allowed |\n| --- | --- |\n| Tuesday | Yes |\n| Monday | No |"
    llm = FakeWebReader(answer)
    result = await WebReader(llm).read("Which day?", page, deadline=time.monotonic() + 5)
    assert result.answer == answer
    assert result.complete
    assert result.usage.total_tokens == 25
    assert len(llm.requests) == 1
    messages, _ = llm.requests[0]
    assert llm_message_text(messages[-1]).endswith(page.text)
    assert "L1:" not in llm_message_text(messages[-1])
    assert "citation" not in llm_message_text(messages[0]).lower()


@pytest.mark.asyncio
async def test_segment_reading_reaches_late_facts_and_synthesizes_conditions(monkeypatch):
    monkeypatch.setattr(reader_module, "MAX_INPUT_TOKENS", 900)
    lines = [f"Paragraph {i}: ordinary background material." for i in range(150)]
    lines[0] = "Feature allowed on Tuesday."
    lines[-1] = "Exception: Tuesday access requires a paid account."

    def answer(prompt, call):
        if "collected segment notes" in prompt:
            assert "paid account" in prompt
            assert "allowed on Tuesday" in prompt
            return "Allowed on Tuesday, but requires a paid account."
        findings = []
        for line in prompt.splitlines():
            if "Feature allowed" in line or "Exception:" in line:
                findings.append(line)
        return " ".join(findings) or "No additional relevant findings."

    llm = FakeWebReader(answer)
    result = await WebReader(llm).read(
        "When is access allowed?", _page("\n".join(lines)), deadline=time.monotonic() + 5
    )
    assert result.complete
    assert "requires a paid account" in result.answer
    assert len(llm.requests) > 2
    assert len(llm.requests) <= 9
    budget = ReadingBudget(time.monotonic() + 5)
    for messages, _ in llm.requests:
        assert await budget.count(llm_message_text(messages[-1])) <= 900


@pytest.mark.asyncio
async def test_segment_cap_returns_honest_partial_coverage(monkeypatch):
    monkeypatch.setattr(reader_module, "MAX_INPUT_TOKENS", 600)
    monkeypatch.setattr(reader_module, "MAX_SEGMENTS", 2)
    llm = FakeWebReader("Some findings.")
    result = await WebReader(llm).read(
        "Find facts", _page("\n".join(f"row {i} " + "fact " * 5 for i in range(600))), deadline=time.monotonic() + 5
    )
    assert not result.complete
    assert result.answer
    assert "maximum of 2" in result.limitation
    assert len(llm.requests) == 3


@pytest.mark.asyncio
async def test_summary_failure_returns_finished_notes(monkeypatch):
    monkeypatch.setattr(reader_module, "MAX_INPUT_TOKENS", 800)

    def answer(prompt, call):
        if "collected segment notes" in prompt:
            raise ValueError("summary unavailable")
        return "Fact."

    result = await WebReader(FakeWebReader(answer)).read(
        "Read", _page("\n".join("many words " * 5 for _ in range(100))), deadline=time.monotonic() + 5
    )
    assert result.answer
    assert "without a final synthesis" in result.limitation
    assert "summary unavailable" in result.limitation


@pytest.mark.asyncio
async def test_timeout_retains_completed_segments(monkeypatch):
    monkeypatch.setattr(reader_module, "MAX_INPUT_TOKENS", 600)
    await ReadingBudget(time.monotonic() + 5).count("warm-up")

    class SlowReader(FakeWebReader):
        async def generate_stream(self, *args, **kwargs):
            if self.requests:
                await asyncio.sleep(1)
            async for chunk in super().generate_stream(*args, **kwargs):
                yield chunk

    result = await WebReader(SlowReader()).read(
        "Read", _page("\n".join("many words " * 8 for _ in range(200))), deadline=time.monotonic() + 0.1
    )
    assert result.timed_out
    assert result.answer
    assert not result.complete
    assert result.answer


@pytest.mark.asyncio
async def test_retry_reset_discards_abandoned_output():
    class RetryingReader(FakeWebReader):
        attempts = 0

        async def generate_stream(self, *args, **kwargs):
            self.attempts += 1
            if self.attempts == 1:
                yield StreamChunk(delta_type="text", text="Discard me")
                raise LLMProviderStreamError("temporary", error_type="overloaded_error")
            yield StreamChunk(delta_type="text", text="Final fact.")
            yield StreamChunk(delta_type="done", finish_reason="stop")

    llm = RetryingReader()
    result = await WebReader(llm, retry_delays=(0,)).read("Read", _page("Fact"), deadline=time.monotonic() + 5)
    assert result.answer == "Final fact."
    assert result.calls == 2


@pytest.mark.asyncio
async def test_empty_and_oversized_question_fail_without_model_call():
    llm = FakeWebReader()
    empty = await WebReader(llm).read("Read", _page(""), deadline=time.monotonic() + 5)
    assert not empty.answer
    assert "No readable text" in empty.limitation
    huge = await WebReader(llm).read("question " * 30_000, _page("Fact"), deadline=time.monotonic() + 5)
    assert not huge.answer
    assert not llm.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("parameter", ["max_tokens", "max_completion_tokens", "max_output_tokens"])
async def test_reader_preserves_model_configuration_without_call_overrides(parameter):
    llm = FakeWebReader()
    llm.kwargs = {
        parameter: 50_000,
        "extra_body": {"max_tokens": 50_000},
        "thinking": {"type": "enabled", "budget_tokens": 10_000},
    }
    original = deepcopy(llm.kwargs)
    result = await WebReader(llm).read("Read", _page("fact"), deadline=time.monotonic() + 5)
    assert result.answer
    assert llm.requests[0][1] == {}
    assert llm.kwargs == original


@pytest.mark.asyncio
async def test_large_segment_answer_is_preserved_when_synthesis_cannot_fit(monkeypatch):
    monkeypatch.setattr(reader_module, "MAX_INPUT_TOKENS", 600)
    answer = "A detailed finding. " * 800
    llm = FakeWebReader(answer)
    page = _page("\n".join("Source fact. " * 10 for _ in range(100)))
    result = await WebReader(llm).read("Read", page, deadline=time.monotonic() + 5)
    assert result.answer == answer.strip()
    assert not result.complete
    assert result.answer
    assert "summary input budget" in result.limitation
    assert "without a final synthesis" in result.limitation
    assert len(llm.requests) == 1
    assert llm.requests[0][1] == {}
