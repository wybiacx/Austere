"""Pure input preparation for capacity-bounded summary requests."""

from __future__ import annotations

from dataclasses import dataclass, field

from austere.core.context.token_counter import TiktokenCounter
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.capability_policy import resolve_output_token_limit
from austere.core.llm.messages import LLMMessage, TextBlock, llm_message_text
from austere.core.prompts.catalog import COMPACT_BATCH_MESSAGE, SUMMARY_HEADER

COMPACTION_DATA_KEY = "compaction_data"
TRANSCRIPT_OPEN = "<transcript>"
TRANSCRIPT_CLOSE = "</transcript>"


class SummaryCapacityError(RuntimeError):
    pass


def fence_transcript(text: str) -> str:
    # A closing tag in untrusted history must not escape the data boundary.
    body = text.replace(TRANSCRIPT_CLOSE, "[/transcript]")
    return f"{TRANSCRIPT_OPEN}\n{body}\n{TRANSCRIPT_CLOSE}"


def split_compaction_input(messages: list[LLMMessage]) -> tuple[list[LLMMessage], str] | None:
    prefix = []
    data = []
    for message in messages:
        kind = message.metadata.get(COMPACTION_DATA_KEY)
        text = llm_message_text(message)
        if kind == "transcript":
            opening, closing = f"{TRANSCRIPT_OPEN}\n", f"\n{TRANSCRIPT_CLOSE}"
            if not text.startswith(opening) or not text.endswith(closing):
                raise SummaryCapacityError("invalid compaction transcript boundary")
            data.append(text[len(opening) : -len(closing)])
        elif kind == "summary":
            if not text.startswith(SUMMARY_HEADER):
                raise SummaryCapacityError("invalid previous summary boundary")
            data.append("[previous summary] " + text[len(SUMMARY_HEADER) :])
        else:
            prefix.append(message)
    return (prefix, "\n".join(data)) if data else None


@dataclass
class SummaryBudget:
    output_tokens: int
    input_tokens: int
    ratio: float = 1.0
    counter: TiktokenCounter = field(default_factory=TiktokenCounter)

    @classmethod
    def for_model(cls, llm) -> SummaryBudget:
        caps = getattr(llm, "capabilities", None) or ModelCapabilities()
        capacity = caps.context_window if caps.context_window and caps.context_window > 0 else 32000
        requested = max(1, min(8192, capacity // 4))
        resolver = getattr(llm, "resolve_output_token_limit", None)
        output = resolver(requested) if resolver else resolve_output_token_limit(requested, caps)
        available = int(0.8 * (capacity - output))
        if available <= 0:
            raise SummaryCapacityError("summary output/thinking budget leaves no input capacity")
        return cls(output_tokens=output, input_tokens=available)

    def count(self, messages: list[LLMMessage]) -> int:
        return self.counter.count(messages, include_image_payload=False)

    def fits(self, messages: list[LLMMessage]) -> bool:
        return self.count(messages) * self.ratio <= self.input_tokens

    def observe(self, messages: list[LLMMessage], prompt_tokens: int) -> None:
        local = self.count(messages)
        if local > 0 and prompt_tokens > 0:
            self.ratio = max(self.ratio, prompt_tokens / local)


def batch_messages(prefix: list[LLMMessage], summary: str, fragment: str, *, offset: int) -> list[LLMMessage]:
    data = []
    if summary:
        data.append("[previous stage summary]\n" + summary)
    data.append(f"[transcript fragment at characters {offset}:{offset + len(fragment)}]\n" + fragment)
    return [
        *prefix,
        LLMMessage(role="user", content=[TextBlock(COMPACT_BATCH_MESSAGE)]),
        LLMMessage(role="user", content=[TextBlock(fence_transcript("\n\n".join(data)))]),
    ]


def batch_end(text: str, start: int, maximum: int, make_messages, budget: SummaryBudget) -> int:
    """Choose a fitting Unicode prefix; verify the final request, not just its body."""
    low, high = start, min(len(text), maximum)
    while low < high:
        middle = (low + high + 1) // 2
        if budget.fits(make_messages(text[start:middle])):
            low = middle
        else:
            high = middle - 1
    if low < len(text):
        boundary = text.rfind("\n", start + (low - start) // 2, low)
        if boundary >= start:
            low = boundary + 1
    # Token counts need not be monotone at a BPE boundary. Never trust the
    # binary search (or preferred newline) without checking what will be sent.
    while low > start and not budget.fits(make_messages(text[start:low])):
        low = start + (low - start) // 2
    return low
