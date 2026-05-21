from __future__ import annotations

from core_v2.context.builders.base import ContextBuilder
from core_v2.context.memory_store import ItemKind, MemoryStore
from core_v2.context.window import ContextWindow
from core_v2.runtime.run import RunState


class FullHistoryBuilder(ContextBuilder):
    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        state: RunState,
        run_id: str | None = None,
    ) -> ContextWindow:
        messages = []
        for item in store.items():
            if item.kind == ItemKind.MESSAGE:
                messages.append(item.content)
            elif item.kind == ItemKind.TOOL_RESULT:
                messages.append(item.content.to_message())
        return ContextWindow(messages=messages)
