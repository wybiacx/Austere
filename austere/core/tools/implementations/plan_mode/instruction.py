from __future__ import annotations

from austere.core.instructions.model import InstructionSource

# Sits with the first-party tool guidance block (58-64) before the safety layer
# (70). The enter guidance is injected only when the enter_plan_mode tool is
# registered, and only into ReAct context; the exit guidance is injected only
# into plan-mode context.
PLAN_MODE_TOOL_PRIORITY = 61

_PLAN_MODE_TOOL_GUIDANCE = """\
Plan mode (enter_plan_mode is available):
- Use it to switch into plan mode before complex work: multi-step
  implementation spanning several files, architectural changes, or competing
  approaches whose trade-offs the user should decide. Plan mode is a
  persistent read-only mode; you draft a plan in a named plan file that is
  reviewed (via the exit_plan_mode approval) before any execution continues.
- When the user explicitly asks for a plan, proposal, or approach (e.g. "give
  me a plan", "how would you implement this"), enter plan mode instead of
  answering inline — even if a plan existed earlier in the conversation.
- Do not use it for simple or direct tasks, pure Q&A, analysis, or precise
  instructions you can execute correctly right away, and never call it when
  already in plan mode.
- Call it alone, never batched with other tool calls. Every result this tool
  returns cancels the calls batched after it — but a call whose arguments fail
  to parse never reaches the tool and cannot stop the batch, so do not batch
  side-effecting calls behind it."""

_EXIT_PLAN_MODE_GUIDANCE = """\
You are in plan mode (write_plan, update_plan, and exit_plan_mode are available):
- Plan mode is persistent: it stays on across user turns until a submitted
  plan is approved or the user explicitly exits. Only read-only tools are
  available; do not perform the implementation or claim work has been done.
- Plain text replies are ordinary conversation with the user — use them to
  discuss, clarify, or think out loud while planning.
- The plan lives in a named plan file under austere://plans/: write the
  first draft with write_plan (name it descriptively, e.g. plan-fix-auth.md;
  omit the name to auto-create plan-<n>.md), revise incrementally with
  update_plan. Existing named plan files can be read with read_file for
  reference; supplying an existing name to write_plan intentionally rewrites
  that file. exit_plan_mode submits only the file this session has written.
- If you are unsure of the plan file's current content — for example after a
  context summary — re-read it with read_file before calling update_plan;
  old_string must match the file exactly.
- When the plan file is ready for review, call exit_plan_mode (no arguments;
  it submits this session's plan file). Call it alone, never batched with
  other tool calls; every result it returns cancels the calls batched after
  it.
- A denied exit_plan_mode carrying reviewer feedback means: revise the plan
  file and call exit_plan_mode again. You are still in plan mode.
- An approved exit_plan_mode turns plan mode off; begin executing the
  approved plan immediately — if the task tools are available, first convert
  its steps into tasks with task_create and work through them in order. The
  approved plan stays at its austere://plans/ URI — re-read it with read_file
  if it is no longer in context."""


def plan_mode_tool_instruction(*, priority: int = PLAN_MODE_TOOL_PRIORITY) -> InstructionSource:
    """Discovery-layer instruction telling the agent when to enter plan mode.

    Injected by the runtime only when the enter_plan_mode tool is registered,
    and only into ReAct context (never plan-mode context)."""

    return InstructionSource(
        name="plan_mode_tool",
        content=_PLAN_MODE_TOOL_GUIDANCE,
        priority=priority,
        source="runtime.plan_mode_tool",
        tags=frozenset({"plan_mode", "runtime"}),
    )


def exit_plan_mode_instruction(*, priority: int = PLAN_MODE_TOOL_PRIORITY) -> InstructionSource:
    """Plan-mode-only instruction describing the exit/review contract.

    Injected into the plan-mode context alongside the planner profile; the
    ordinary ReAct context never sees it."""

    return InstructionSource(
        name="exit_plan_mode",
        content=_EXIT_PLAN_MODE_GUIDANCE,
        priority=priority,
        source="runtime.plan_mode_tool",
        tags=frozenset({"plan_mode", "runtime"}),
    )
