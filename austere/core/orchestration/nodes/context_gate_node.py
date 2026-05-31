from __future__ import annotations

from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.event import EventKind


class ContextGateNode:
    def __init__(self, id: str):
        self.id = id

    async def run(self, ctx: NodeContext) -> NodeResult:
        report = ctx.window.truncation_report
        overflow_tokens = report.overflow_tokens if report else 0
        force_compact = bool(ctx.state.data.get("force_compact"))

        if force_compact or overflow_tokens > 0:
            ctx.state.data["force_compact"] = False
            reason = "force_compact" if force_compact else "overflow"
            ctx.emit(
                EventKind.PHASE_TRANSITION,
                {
                    "target": "compact",
                    "reason": reason,
                    "overflow_tokens": overflow_tokens,
                },
            )
            return NodeResult(outcome="compact", output_text=reason)

        ctx.emit(
            EventKind.PHASE_TRANSITION,
            {
                "target": "llm",
                "reason": "within_budget",
                "overflow_tokens": overflow_tokens,
            },
        )
        return NodeResult(outcome="llm", output_text="within_budget")
