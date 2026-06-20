from __future__ import annotations

from typing import Protocol

from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow


class ContextBuilder(Protocol):
    async def build(
        self,
        history: HistoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow: ...
