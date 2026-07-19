from __future__ import annotations

from collections.abc import Callable

from austere.core.context.builders.base import ContextBuilder
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow


class PlanModeSwitchBuilder(ContextBuilder):
    """Delegate context assembly on the live plan-mode flag.

    Registered as the single builder instance for both ``gate`` and ``llm`` so
    the gate's token accounting always matches the window the LLM node
    actually sends. The predicate reads run state at build() time, so a
    mid-run enter/exit transition takes effect at the next gate pass (the
    tools node routes back through gate before the next LLM call).
    """

    def __init__(
        self,
        is_plan_active: Callable[[], bool],
        *,
        plan: ContextBuilder,
        react: ContextBuilder,
    ):
        self.is_plan_active = is_plan_active
        self.plan = plan
        self.react = react

    async def build(
        self,
        history: HistoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        builder = self.plan if self.is_plan_active() else self.react
        return await builder.build(history, node_id=node_id, run_id=run_id)
