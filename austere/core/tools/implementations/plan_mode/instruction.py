from __future__ import annotations

from austere.core.instructions.model import InstructionSource

# Sits with the first-party tool guidance block (58-64) before the safety layer
# (70). Injected only when the enter_plan_mode tool is registered, and only into
# ReAct context — the planner never sees this tool.
PLAN_MODE_TOOL_PRIORITY = 61

_PLAN_MODE_TOOL_GUIDANCE = """\
Plan mode (enter_plan_mode is available):
- Use it to switch into plan mode before starting complex work: multi-step
  implementation spanning several files, architectural changes, or tasks with
  competing approaches whose trade-offs the user should decide. The planner is
  read-only; it drafts a plan the user reviews (approve/revise/cancel) before
  any execution continues.
- When the user explicitly asks for a plan, proposal, or approach (e.g. "give
  me a plan", "how would you implement this"), enter plan mode instead of
  answering inline — even if a plan existed earlier in the conversation.
- Do not use it for simple or direct tasks, pure Q&A, analysis, or anything you
  can complete correctly right away. When the user already gave a precise,
  detailed instruction, just execute it.
- Never call it when already in plan mode.
- Call it alone, never batched with other tool calls. Every result this tool
  returns cancels the calls batched after it so nothing executes before the
  plan review — but a call whose arguments fail to parse never reaches the
  tool and cannot stop the batch, so do not batch side-effecting calls behind
  it."""


def plan_mode_tool_instruction(*, priority: int = PLAN_MODE_TOOL_PRIORITY) -> InstructionSource:
    """Discovery-layer instruction telling the agent when to enter plan mode.

    Injected by the runtime only when the enter_plan_mode tool is registered,
    and only into ReAct context (never the planner's)."""

    return InstructionSource(
        name="plan_mode_tool",
        content=_PLAN_MODE_TOOL_GUIDANCE,
        priority=priority,
        source="runtime.plan_mode_tool",
        tags=frozenset({"plan_mode", "runtime"}),
    )
