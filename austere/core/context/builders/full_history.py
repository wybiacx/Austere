from __future__ import annotations

from austere.core.context.builders.base import ContextBuilder
from austere.core.context.memory_store import ItemKind, MemoryStore
from austere.core.context.token_counter import TokenCounter
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.messages import LLMMessage, normalize_message, tool_observation_to_llm_message


class FullHistoryBuilder(ContextBuilder):
    def __init__(self, token_counter: TokenCounter | None = None):
        self.token_counter = token_counter

    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        messages: list[LLMMessage] = []
        for item in store.items():
            if item.kind == ItemKind.MESSAGE:
                message = item.content if isinstance(item.content, LLMMessage) else normalize_message(item.content)
                messages.append(message)
            elif item.kind == ItemKind.TOOL_RESULT:
                messages.append(tool_observation_to_llm_message(item.content))
        tokens = self._count(messages, None)
        return ContextWindow(
            llm_messages=messages,
            estimated_tokens=tokens,
            truncation_report=TruncationReport(
                original_tokens=tokens,
                final_tokens=tokens,
                strategy="full_history",
            ),
        )

    def _count(self, messages: list[LLMMessage], tools=None) -> int:
        if self.token_counter is None:
            return 0
        return self.token_counter.count(messages, tools)
