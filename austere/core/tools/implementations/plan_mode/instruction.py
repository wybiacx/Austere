from __future__ import annotations

from austere.core.instructions.model import InstructionSource

# Resident entry guidance, conditional on registration rather than mode.
PLAN_MODE_TOOL_PRIORITY = 61

_PLAN_MODE_TOOL_GUIDANCE = """\
Plan mode (enter_plan_mode is available):
- Enter before complex work: implementation across several files,
  architectural changes, or competing approaches whose trade-offs the user
  should decide. The current deliverable becomes a plan submitted for review
  through exit_plan_mode; tools retain their ordinary authorization policy.
- When the user explicitly asks for a plan, proposal, or approach, enter plan
  mode instead of answering inline, even if a plan existed earlier.
- Do not enter for simple or direct tasks, pure Q&A, analysis, or precise
  instructions you can execute correctly right away. While already planning,
  continue the current plan; another enter call only reports the active mode
  and does not replace its task or plan file.
- Call enter_plan_mode alone. Every result cancels calls batched after it;
  malformed argument JSON cannot reach the tool to stop a batch."""


def plan_mode_tool_instruction(*, priority: int = PLAN_MODE_TOOL_PRIORITY) -> InstructionSource:
    """Stable entry guidance for every stage where the tool is registered."""
    return InstructionSource(
        name="plan_mode_tool",
        content=_PLAN_MODE_TOOL_GUIDANCE,
        priority=priority,
        source="runtime.plan_mode_tool",
        tags=frozenset({"plan_mode", "runtime"}),
    )
