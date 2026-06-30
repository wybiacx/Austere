from __future__ import annotations

from austere.core.instructions.model import InstructionSource

# Sits in the first-party tool guidance block (58-64) before the safety layer
# (70) so safety always wins. Injected only when the task tools are registered.
TASK_TOOLS_PRIORITY = 60

_TASK_TOOLS_GUIDANCE = """\
Task tracking (task_create/task_list/task_get/task_update are available):
- Use tasks only for substantial multi-step work that benefits from progress tracking,
  such as complex implementation, bug fixes, migrations, long investigations, or when
  the user asks for tracking. Do not create tasks for pure Q&A, ordinary analysis,
  lightweight review, short inspections, or merely because your internal workflow has
  multiple steps.
- If the request may continue existing tracked work, call task_list first and reuse
  relevant pending/in_progress tasks instead of creating duplicates.
- Tasks should be user-visible goals, not internal operations like reading files,
  running commands, or reporting results.
- For complex tracked work, build the task graph before execution: create the known
  user-visible work-unit tasks first, then add blockedBy/blocks dependencies, then
  start the first pending unblocked task in topological order.
- During execution, work one task at a time; mark it in_progress before starting
  actual work and completed only when it is truly done; never complete it
  while tests fail, errors remain, implementation is partial, or required
  files/dependencies are missing.
- Keep blocked tasks truthful: leave not-yet-started work pending; keep already-started
  blocked work in_progress only if accurate. Create a blocker task only when the blocker
  is actionable work, not when waiting for user input, approval, credentials, permissions,
  or external services.
- Respect dependencies: do not start a task whose blockedBy tasks are unfinished.
  After graph setup, prefer pending, unblocked tasks, lowest id first.
- Keep the list current. While an effort is ongoing, keep completed tasks so progress
  remains visible. Before the final response, use task_list and delete only obsolete
  tasks from the completed effort; do not delete unrelated or still-relevant tasks."""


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
