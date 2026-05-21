from __future__ import annotations

from typing import Protocol

from core_v2.context.memory_store import MemoryStore
from core_v2.context.window import ContextWindow
from core_v2.runtime.run import RunState


class ContextBuilder(Protocol):
    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        state: RunState,
        run_id: str | None = None,
    ) -> ContextWindow: ...
