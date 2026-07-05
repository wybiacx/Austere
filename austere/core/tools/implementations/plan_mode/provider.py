from __future__ import annotations

from collections.abc import Callable
from typing import Any

from austere.core.runtime.plan import (
    is_plan_active,
    mark_plan_entry_used,
    plan_entry_used,
    request_plan_entry,
)
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory, ToolPlanning
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.providers.local import LocalToolProvider

ENTER_PLAN_MODE_TOOL = "enter_plan_mode"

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


class PlanModeToolset:
    """Agent-initiated entry into the planner subgraph.

    The state provider returns the live ``run.state.data`` dict. The tool only
    records the entry request; the graph's tools route detects it and hands
    control to the ``plan_enter`` node, which anchors the plan request in
    history and initializes plan state.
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
                text="Already in plan mode; continue the current planning loop instead.",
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
        if not request_plan_entry(state, task):
            return ToolResult(status="denied", text="Plan entry is not available right now.", stop_batch=True)
        mark_plan_entry_used(state)
        return ToolResult(
            status="ok",
            text=("Entering plan mode: the planner will draft a plan for user review before any execution continues."),
            stop_batch=True,
        )


class _StateView:
    """Adapts the raw ``run.state.data`` dict to the ``state.data`` shape the
    plan-state helpers expect."""

    __slots__ = ("data",)

    def __init__(self, data: dict[str, Any]):
        self.data = data


def build_plan_mode_provider(state_provider: Callable[[], dict[str, Any]]) -> LocalToolProvider:
    toolset = PlanModeToolset(state_provider)
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        name=ENTER_PLAN_MODE_TOOL,
        description=(
            "Switch into plan mode: a read-only planner drafts a step-by-step plan "
            "that the user reviews before execution. Use it when the user explicitly "
            "asks for a plan or proposal, and for complex multi-step work spanning "
            "several files or with competing approaches worth weighing. Do not use "
            "it for simple or direct tasks. Call it alone, not batched with other "
            "tools; every result this tool returns cancels the calls batched after it."
        ),
        parameters=ENTER_PLAN_MODE_SCHEMA,
        func=toolset.enter_plan_mode,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
        planning=ToolPlanning(available=False),
    )
    return provider
