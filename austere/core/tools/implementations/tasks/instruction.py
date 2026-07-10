from __future__ import annotations

from austere.core.instructions.model import InstructionSource

# Sits in the first-party tool guidance block (58-64) before the safety layer
# (70) so safety always wins. Injected only when the task tools are registered,
# and only into ReAct context: all task tools are planner-unavailable, so
# plan-mode context never carries guidance for tools it cannot call.
TASK_TOOLS_PRIORITY = 60

_TASK_TOOLS_GUIDANCE = """\
Task tracking (task_create/task_list/task_get/task_update are available):
- Use tasks only for substantial multi-step work that benefits from progress
  tracking — complex implementation, migrations, long investigations — or when
  the user asks for tracking. Do not create tasks for Q&A, ordinary analysis,
  short inspections, or merely because your internal workflow has multiple
  steps.
- Tasks should be user-visible goals, not internal operations like reading
  files or running commands.
- If the request may continue existing tracked work, call task_list first and
  reuse relevant pending/in_progress tasks instead of creating duplicates.
- For complex tracked work, build the task graph before execution: create the
  known user-visible work-unit tasks, add blockedBy/blocks dependencies, then
  start the first pending unblocked task, lowest id first. Do not start a task
  whose blockedBy tasks are unfinished.
- Work one task at a time: mark it in_progress before starting actual work and
  completed only when it is truly done — never while tests fail, errors
  remain, or the implementation is partial.
- Keep blocked tasks truthful: leave not-yet-started work pending, and create
  a blocker task only when the blocker is actionable work, not when waiting
  for user input, approval, or external services.
- Keep the list current: while an effort is ongoing, keep completed tasks so
  progress stays visible; before the final response, delete only obsolete
  tasks from the completed effort."""


def task_tools_instruction(*, priority: int = TASK_TOOLS_PRIORITY) -> InstructionSource:
    """Discovery-layer instruction telling the agent when to use the task tools.

    Injected by the runtime only when the task tools are registered, mirroring
    the skill manifest instruction. ReAct-only: task tracking is an execution
    concern and every task tool is planner-unavailable."""

    return InstructionSource(
        name="task_tools",
        content=_TASK_TOOLS_GUIDANCE,
        priority=priority,
        source="runtime.task_tools",
        tags=frozenset({"tasks", "runtime"}),
    )
