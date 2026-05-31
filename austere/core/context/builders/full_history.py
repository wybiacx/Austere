from __future__ import annotations

from austere.core.context.builders.base import ContextBuilder
from austere.core.context.memory_store import ItemKind, MemoryStore
from austere.core.context.token_counter import TokenCounter
from austere.core.context.window import ContextWindow, TruncationReport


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
        messages: list[dict] = []
        for item in store.items():
            if item.kind == ItemKind.MESSAGE:
                messages.append(item.content)
            elif item.kind == ItemKind.TOOL_RESULT:
                messages.append(item.content.to_message())
        tokens = self._count(messages, None)
        return ContextWindow(
            messages=messages,
            estimated_tokens=tokens,
            truncation_report=TruncationReport(
                original_tokens=tokens,
                final_tokens=tokens,
                strategy="full_history",
            ),
        )

    def _count(self, messages: list[dict], tools: list[dict] | None = None) -> int:
        if self.token_counter is None:
            return 0
        return self.token_counter.count(messages, tools)
