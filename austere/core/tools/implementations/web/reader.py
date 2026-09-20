"""Bounded, tool-free reading of one immutable web material."""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass, field

from austere.core.llm.base import BaseLLM
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.llm.retry import generate_stream_with_retries
from austere.core.persistence.web_pages import WebPage
from austere.core.prompts.web_reader import WEB_READER_PROMPT, WEB_SEGMENT_INSTRUCTION, WEB_SUMMARY_INSTRUCTION
from austere.core.runtime.step import Usage
from austere.core.tools.implementations.web.reading_budget import ReadingBudget

MAX_INPUT_TOKENS = 24_000
MAX_SEGMENTS = 8
OVERLAP_TOKENS = 200


@dataclass
class Reading:
    answer: str = ""
    complete: bool = False
    limitation: str = ""
    timed_out: bool = False
    calls: int = 0
    usage: Usage = field(default_factory=Usage)


def messages(text: str) -> list[LLMMessage]:
    return [
        LLMMessage(role="system", content=[TextBlock(WEB_READER_PROMPT)]),
        LLMMessage(role="user", content=[TextBlock(text)]),
    ]


class WebReader:
    def __init__(self, llm: BaseLLM, *, retry_delays: tuple[float, ...] | None = None):
        self.llm = llm
        self.retry_delays = retry_delays
        self.window = llm.capabilities.context_window or 32_000

    def input_limit(self) -> int:
        return min(MAX_INPUT_TOKENS, int(self.window * 0.8))

    async def _call(self, text: str, reading: Reading, budget: ReadingBudget) -> str:
        if await budget.count(text) > self.input_limit():
            raise ValueError("reading input exceeds the model budget")
        chunks: list[str] = []
        finish_reason = ""

        def stream():
            reading.calls += 1
            return self.llm.generate_stream(messages(text), None)

        async for chunk in generate_stream_with_retries(stream, delays=self.retry_delays):
            budget.check()
            if chunk.delta_type == "retry_reset":
                chunks.clear()
                finish_reason = ""
            elif chunk.delta_type == "text":
                chunks.append(chunk.text)
            elif chunk.delta_type == "done":
                if chunk.usage:
                    usage = Usage.from_dict(chunk.usage)
                    for key, value in asdict(usage).items():
                        setattr(reading.usage, key, getattr(reading.usage, key) + value)
                finish_reason = chunk.finish_reason
        if finish_reason in {"length", "max_tokens", "incomplete"}:
            notice = (
                "Reading model did not finish generating the answer."
                if finish_reason == "incomplete"
                else "Reader output reached its token limit."
            )
            if notice not in reading.limitation:
                reading.limitation = f"{reading.limitation} {notice}".strip()
        answer = "".join(chunks).strip()
        if not answer:
            raise ValueError("reading model returned no answer")
        return answer

    async def read(self, query: str, page: WebPage, *, deadline: float) -> Reading:
        reading = Reading()
        notes: list[str] = []
        budget = ReadingBudget(deadline)
        try:
            # Includes preparation, token counting, segmentation, retries and LLM
            # calls. CPU work checks the same deadline off the event loop.
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                await self._read(query, page, reading, notes, budget)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            reading.timed_out = True
            reading.limitation = "Web reading reached the total time limit; these findings are incomplete."
        except Exception as exc:
            reading.limitation = f"Web reading did not finish: {type(exc).__name__}: {exc}"
        finally:
            # Cancelling to_thread does not terminate the worker. Its next
            # bounded-work checkpoint stops it without publishing late results.
            budget.stop()
        if not reading.answer and notes:
            reading.answer = "\n\n".join(notes)
            reading.limitation += " Returning completed segment findings without a final synthesis."
        return reading

    @staticmethod
    def _prepare(query: str, page: WebPage, budget: ReadingBudget) -> tuple[list[str], str, str]:
        lines: list[str] = []
        for line in page.text.splitlines():
            budget.check()
            if not line:
                lines.append("")
            for offset in range(0, len(line), 800):
                budget.check()
                lines.append(line[offset : offset + 800])
        header = f"Question: {query}\nSource: {page.final_url}\n"
        if page.notice:
            header += f"Extraction note: {page.notice}\n"
        return lines, header, header + "\nSource material:\n" + page.text

    async def _read(self, query: str, page: WebPage, reading: Reading, notes: list[str], budget: ReadingBudget) -> None:
        lines, header, full = await budget.run(self._prepare, query, page, budget)
        if not lines:
            reading.limitation = "No readable text was extracted; the page may require a browser."
            return
        if await budget.count(full) <= self.input_limit():
            reading.answer = await self._call(full, reading, budget)
            reading.complete = True
            return
        base = header + WEB_SEGMENT_INSTRUCTION + "\nSource segment:\n"
        input_limit = self.input_limit()
        start = covered = 0
        for _ in range(MAX_SEGMENTS):
            end, text = await budget.run(self._segment_end, lines, start, base, input_limit, budget)
            if end <= covered:
                reading.limitation = "No further source segment fits the reading input budget."
                break
            note = await self._call(text, reading, budget)
            notes.append(note)
            covered = end
            reading.complete = end == len(lines)
            summary = await budget.run(self._summary, header, notes, reading)
            if await budget.count(summary) > self.input_limit():
                reading.limitation = "Collected findings exceed the summary input budget."
                break
            if reading.complete:
                break
            start = await budget.run(self._overlap_start, lines, start, end, budget)
        if not reading.complete and not reading.limitation:
            reading.limitation = f"Stopped after the maximum of {MAX_SEGMENTS} source segments."
        if notes:
            summary = await budget.run(self._summary, header, notes, reading)
            if await budget.count(summary) <= self.input_limit():
                reading.answer = await self._call(summary, reading, budget)

    @staticmethod
    def _overlap_start(lines: list[str], previous_start: int, end: int, budget: ReadingBudget) -> int:
        start = end
        prompt_tokens = budget.count_text("")
        while start > 0 and start > end - 100:
            budget.check()
            overlap = "\n".join(lines[start - 1 : end])
            if budget.count_text(overlap) - prompt_tokens > OVERLAP_TOKENS:
                break
            start -= 1
        return max(start, previous_start + max(1, (end - previous_start) // 2))

    def _segment_end(
        self,
        lines: list[str],
        start: int,
        base: str,
        limit: int,
        budget: ReadingBudget,
    ) -> tuple[int, str]:
        lo, hi = start, len(lines)
        while lo < hi:
            budget.check()
            mid = (lo + hi + 1) // 2
            if budget.count_text(base + "\n".join(lines[start:mid])) <= limit:
                lo = mid
            else:
                hi = mid - 1
        if lo == start:
            raise ValueError("question or a source line exceeds the reading input budget")
        if lo < len(lines):
            # Prefer a paragraph/heading boundary in the final fifth.
            for end in range(lo, start + (lo - start) * 4 // 5, -1):
                if not lines[end - 1] or lines[end].startswith("#"):
                    lo = end
                    break
        return lo, base + "\n".join(lines[start:lo])

    @staticmethod
    def _summary(header: str, notes: list[str], reading: Reading) -> str:
        limitation = reading.limitation
        if not reading.complete:
            limitation = f"Only part of the source was read. {limitation}".strip()
        return header + WEB_SUMMARY_INSTRUCTION + "\n" + limitation + "\n\n" + "\n\n".join(notes)
