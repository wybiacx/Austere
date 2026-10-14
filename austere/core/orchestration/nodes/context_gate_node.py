from __future__ import annotations

from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.compaction_state import (
    clear_force_compact,
    is_force_compact_requested,
    take_compact_completed,
)
from austere.core.runtime.event import EventKind


class ContextGateNode:
    def __init__(self, id: str):
        self.id = id

    async def run(self, ctx: NodeContext) -> NodeResult:
        report = ctx.window.truncation_report
        overflow_tokens = report.overflow_tokens if report else 0
        force_compact = is_force_compact_requested(ctx.state)
        just_compacted = take_compact_completed(ctx.state)

        def payload(target: str, reason: str) -> dict:
            return {"target": target, "reason": reason, "overflow_tokens": overflow_tokens}

        if force_compact or overflow_tokens > 0:
            if just_compacted and not force_compact:
                # The compaction that just ran could not shrink the context
                # below the threshold — the floor (prompt + tool schemas +
                # summary tail) is above it. Compacting again cannot make
                # progress; each retry is a real LLM call and the loop would
                # only die at max_auto_steps. Hand the context to the LLM
                # instead: the budget threshold is not the provider's hard
                # limit, so the call may succeed — and if not, it fails with
                # an honest provider error.
                ctx.emit(EventKind.PHASE_TRANSITION, payload("llm", "compact_no_progress"))
                return NodeResult(outcome="llm", output_text="compact_no_progress")
            clear_force_compact(ctx.state)
            reason = "force_compact" if force_compact else "overflow"
            ctx.emit(EventKind.PHASE_TRANSITION, payload("compact", reason))
            return NodeResult(outcome="compact", output_text=reason)

        ctx.emit(EventKind.PHASE_TRANSITION, payload("llm", "within_budget"))
        return NodeResult(outcome="llm", output_text="within_budget")
