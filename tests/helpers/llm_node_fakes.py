from __future__ import annotations

from austere.core.llm import StreamChunk


class ReasoningOnlyLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(
            delta_type="reasoning",
            text="hidden plan",
            reasoning_metadata={
                "wire_format": "chat_completions",
                "wire_reasoning_field": "reasoning_content",
            },
        )
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class DetailsOnlyReasoningLLM:
    def __init__(self, *, text: str, wire_format: str):
        self.text = text
        self.wire_format = wire_format

    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text=self.text)
        yield StreamChunk(
            delta_type="done",
            reasoning_metadata={"wire_format": self.wire_format},
            reasoning_details=[{"type": "reasoning_item", "text": "hidden detail"}],
            usage={"total_tokens": 3},
        )
