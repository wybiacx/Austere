from __future__ import annotations

from typing import Protocol

from core_v2.context.memory_store import MemoryStore
from core_v2.context.window import ContextWindow


class ContextBuilder(Protocol):
    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow: ...
