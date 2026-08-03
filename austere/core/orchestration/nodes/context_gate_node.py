from __future__ import annotations

from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.event import EventKind

# Set by the engine when a summary actually lands in history; popped by the
# next gate pass. INVARIANT: the flag is only meaningful within one
# uninterrupted graph pass. Recording completion (not the gate's routing
# intent) keeps it truthful when the compact never runs (max_auto_steps, a
# user stop, a failed summarize call leave no flag), and begin_turn clears it
# on new user input — fresh input adds compactable material, so "the last
# compaction could not shrink the context" no longer follows (a manual
# /compact graph has no gate to consume it, so it would otherwise always
# leak into the next turn). The flag persists in RunState.data, so a crash
# between the summary and the gate resumes with the correct meaning.
COMPACT_COMPLETED_KEY = "compact_completed"


class ContextGateNode:
    def __init__(self, id: str):
        self.id = id

    async def run(self, ctx: NodeContext) -> NodeResult:
        report = ctx.window.truncation_report
        overflow_tokens = report.overflow_tokens if report else 0
        force_compact = bool(ctx.state.data.get("force_compact"))
        just_compacted = bool(ctx.state.data.pop(COMPACT_COMPLETED_KEY, None))
        # 第一级淘汰建议:overflow_tokens 已按试算淘汰后计,所以建议存在时
        # 必须落地(engine 在路由前落 EVICTION 标记),否则 overflow==0 的
        # 放行是基于一次从未生效的淘汰,下个 build 会永远重新试算。
        # force_compact 保持全量压缩语义,不落标记。
        eviction = None
        if not force_compact and report is not None:
            eviction = report.eviction_suggestion

        def payload(target: str, reason: str) -> dict:
            data = {"target": target, "reason": reason, "overflow_tokens": overflow_tokens}
            if eviction is not None:
                data["eviction_count"] = eviction.evicted_count
                data["eviction_tokens_saved"] = eviction.tokens_saved
            return data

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
                return NodeResult(outcome="llm", output_text="compact_no_progress", eviction=eviction)
            ctx.state.data["force_compact"] = False
            reason = "force_compact" if force_compact else "overflow"
            ctx.emit(EventKind.PHASE_TRANSITION, payload("compact", reason))
            return NodeResult(outcome="compact", output_text=reason, eviction=eviction)

        ctx.emit(EventKind.PHASE_TRANSITION, payload("llm", "within_budget"))
        return NodeResult(outcome="llm", output_text="within_budget", eviction=eviction)
