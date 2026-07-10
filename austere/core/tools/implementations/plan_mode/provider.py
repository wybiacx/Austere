from __future__ import annotations

from collections.abc import Callable
from typing import Any

from austere.core.runtime.plan import (
    activate_plan_mode,
    deactivate_plan_mode,
    is_plan_active,
    mark_plan_entry_used,
    plan_entry_used,
)
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory, ToolPlanning
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.providers.local import LocalToolProvider

ENTER_PLAN_MODE_TOOL = "enter_plan_mode"
EXIT_PLAN_MODE_TOOL = "exit_plan_mode"

ENTER_PLAN_MODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "task": {
            "type": "string",
            "description": (
                "The task to plan, stated as a self-contained request: the goal, "
                "known constraints, and any decisions already made. The planner "
                "sees the conversation so far, but this text anchors the plan."
            ),
        },
    },
    "required": ["task"],
    "additionalProperties": False,
}

EXIT_PLAN_MODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "plan": {
            "type": "string",
            "description": (
                "The complete implementation plan, in Markdown, ready for user "
                "review. Self-contained: context, steps, files to change, and "
                "verification."
            ),
        },
    },
    "required": ["plan"],
    "additionalProperties": False,
}


class PlanModeToolset:
    """Agent-facing entry into and exit out of persistent plan mode.

    The state provider returns the live ``run.state.data`` dict. Both tools
    flip the plan-mode flag directly; the context layer and the tool executor
    observe the flag on the next node (planner profile + read-only surface
    while active). ``exit_plan_mode`` is the review gate: its approval flows
    through the normal tool approval pipeline, so a denied call (with user
    feedback) never clears the flag.
    """

    def __init__(self, state_provider: Callable[[], dict[str, Any]]):
        self._state_provider = state_provider

    def enter_plan_mode(self, task: str = "") -> ToolResult:
        state = _StateView(self._state_provider())
        task = (task or "").strip()
        # stop_batch on every return upholds the description's promise that
        # every result this tool returns cancels the calls batched after it:
        # the model may batch side-effecting calls relying on plan review
        # gating them, so a denial or an empty task must not let those calls
        # run either. The one gap the promise excludes is raw arguments that
        # fail JSON parsing — ToolNode answers those before the provider is
        # reached and, as with any tool, does not stop the batch; that is why
        # the description and instruction tell the model to call this alone.
        if not task:
            return ToolResult(
                status="error",
                text="enter_plan_mode requires a non-empty 'task'.",
                stop_batch=True,
            )
        if is_plan_active(state):
            return ToolResult(
                status="denied",
                text="Already in plan mode; continue planning and deliver the plan via exit_plan_mode.",
                stop_batch=True,
            )
        if plan_entry_used(state):
            return ToolResult(
                status="denied",
                text=(
                    "Plan mode was already entered this turn; proceed with the work "
                    "directly or ask the user before planning again."
                ),
                stop_batch=True,
            )
        activate_plan_mode(state, task, entered_by="agent")
        mark_plan_entry_used(state)
        return ToolResult(
            status="ok",
            text=(
                "Entered plan mode. Explore read-only context as needed, then present "
                "the plan for review by calling exit_plan_mode(plan)."
            ),
            stop_batch=True,
        )

    def exit_plan_mode(self, plan: str = "") -> ToolResult:
        state = _StateView(self._state_provider())
        plan = (plan or "").strip()
        # Mirrors enter_plan_mode: every result stops the batch so nothing the
        # model batched after the review gate runs before the mode flip (or
        # the denial) is visible to it.
        if not plan:
            return ToolResult(
                status="error",
                text="exit_plan_mode requires a non-empty 'plan'.",
                stop_batch=True,
            )
        if not is_plan_active(state):
            return ToolResult(
                status="error",
                text="Not in plan mode; exit_plan_mode is only available while planning.",
                stop_batch=True,
            )
        deactivate_plan_mode(state)
        # Actor-neutral on purpose: in `auto` approval mode the call is
        # approved by policy without a human reviewing the plan, so the text
        # must not claim the user did. Approval provenance stays recoverable
        # from the journal (manual approvals record approval_required before
        # the decision) and the policy_decided audit event's auto_approved
        # flag.
        return ToolResult(
            status="ok",
            text=(
                "Your plan was approved under the current approval policy. Plan mode "
                "is now off and the full tool surface is available. Begin executing "
                "the approved plan now; do not re-plan unless the user asks."
            ),
            stop_batch=True,
        )


class _StateView:
    """Adapts the raw ``run.state.data`` dict to the ``state.data`` shape the
    plan-state helpers expect."""

    __slots__ = ("data",)

    def __init__(self, data: dict[str, Any]):
        self.data = data


def build_plan_mode_provider(
    state_provider: Callable[[], dict[str, Any]],
    *,
    enter_enabled: bool = True,
) -> LocalToolProvider:
    """Build the plan-mode provider.

    ``exit_plan_mode`` is always registered — a mode the user can enter via
    ``/plan`` must always have its exit — while agent-initiated entry
    (``enter_plan_mode``) is opt-out via ``enter_enabled`` (the
    ``--no-auto-plan`` kill switch).
    """

    toolset = PlanModeToolset(state_provider)
    provider = LocalToolProvider(provider_name="first_party")
    if enter_enabled:
        provider.register(
            name=ENTER_PLAN_MODE_TOOL,
            description=(
                "Switch into plan mode: a persistent read-only planning mode where "
                "you draft a step-by-step plan that is reviewed (via the "
                "exit_plan_mode approval) before execution. Use it when the user "
                "explicitly asks for a plan "
                "or proposal, and for complex multi-step work spanning several files "
                "or with competing approaches worth weighing. Do not use it for "
                "simple or direct tasks. Call it alone, not batched with other "
                "tools; every result this tool returns cancels the calls batched "
                "after it."
            ),
            parameters=ENTER_PLAN_MODE_SCHEMA,
            func=toolset.enter_plan_mode,
            risk=RiskLevel.SAFE,
            category=ToolCategory.BUILTIN,
            planning=ToolPlanning(available=False),
        )
    provider.register(
        name=EXIT_PLAN_MODE_TOOL,
        description=(
            "Present the completed plan for review and exit plan mode. Only "
            "available while in plan mode. Approval starts execution; a denial "
            "carries the reviewer's feedback (revise and call again) or returns "
            "to the conversation. Call it alone, not batched "
            "with other tools; every result this tool returns cancels the calls "
            "batched after it."
        ),
        parameters=EXIT_PLAN_MODE_SCHEMA,
        func=toolset.exit_plan_mode,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
        planning=ToolPlanning(available=True),
    )
    return provider
