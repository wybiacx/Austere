from __future__ import annotations

from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.human import clear_human_state, is_human_input_ready, mark_awaiting_human


class HumanNode:
    def __init__(self, id: str):
        self.id = id

    async def run(self, ctx: NodeContext) -> NodeResult:
        if is_human_input_ready(ctx.state):
            clear_human_state(ctx.state)
            return NodeResult(outcome="human_received", output_text="human_received")

        mark_awaiting_human(ctx.state)
        return NodeResult(pause=True, outcome="await_human", output_text="awaiting_human")
