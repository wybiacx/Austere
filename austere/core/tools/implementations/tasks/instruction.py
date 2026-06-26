from __future__ import annotations

from austere.core.instructions.model import InstructionSource

# Sits in the first-party tool guidance block (58-64) before the safety layer
# (70) so safety always wins. Injected only when the task tools are registered.
TASK_TOOLS_PRIORITY = 60

_TASK_TOOLS_GUIDANCE = """\
Task tracking (the task tools task_create/task_list/task_get/task_update are available):
- Use task_create for multi-step work: 3+ distinct steps, or non-trivial work
  that needs planning. Capture multi-step user requests as tasks up front, and in
  plan mode track implementation progress as tasks.
- Do not create tasks for single-step, two-step, or pure question/answer
  requests; just do those directly.
- Work one task at a time. Mark a task in_progress before starting it, and
  completed only when it is truly done. Never mark a task completed when tests are
  failing, the implementation is partial, errors are unresolved, or required
  files or dependencies are missing.
- If a task is blocked, keep it in_progress and create a new task describing the
  blocker instead of marking it completed.
- Respect dependencies: do not start a task whose blockedBy tasks are not all
  completed. Prefer pending, unblocked tasks, lowest id first, since earlier
  tasks usually set up context for later ones.
- Keep the list current: update status as work progresses so it reflects reality.
- Once the whole tracked effort is finished and reported, delete the now-obsolete
  tasks (task_update with status "deleted") so a later, unrelated request starts
  from a clean list. Before deleting, use task_list to verify which tasks exist
  and confirm they are the correct targets. Do not delete tasks one by one as you
  finish them: keep completed tasks while the work is ongoing so the list still
  shows progress."""


def task_tools_instruction(*, priority: int = TASK_TOOLS_PRIORITY) -> InstructionSource:
    """Discovery-layer instruction telling the agent when to use the task tools.

    Injected by the runtime only when the task tools are registered, mirroring
    the skill manifest instruction."""

    return InstructionSource(
        name="task_tools",
        content=_TASK_TOOLS_GUIDANCE,
        priority=priority,
        source="runtime.task_tools",
        tags=frozenset({"tasks", "runtime"}),
    )
