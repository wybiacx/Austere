from __future__ import annotations

SUBAGENT_TOOL_PRIORITY = 65

# Division of labor with the tool description (which owns the detailed call
# contract: task self-containment, verifiable end state, anchors + Open
# questions in expected_output): this standing layer owns the delegation
# decision and the discipline for consuming or retiring a spawned task.
_SUBAGENT_GUIDANCE = """\
Exploration delegation (the explore tool is available):
- For broad codebase reconnaissance that would otherwise require reading many
  files, proactively delegate to explore instead of filling the main context
  with raw file contents. Use its conclusions and evidence anchors to guide
  the main task.
- Keep direct reads in the main agent focused on files whose exact contents
  are needed for the answer or an upcoming edit.
- Spot-check a few returned anchors instead of re-reading everything the
  subagent read — re-reading forfeits the isolation you delegated for.
- Items under "Open questions" in the result are unconfirmed by definition.
  Triage them yourself; never present them as established findings."""

# Appended only when the runtime actually has the background registry —
# capability honesty: on a sync-only surface this guidance would describe
# tools and notifications that do not exist.
_SUBAGENT_BACKGROUND_GUIDANCE_HEAD = """
- Spawns run in the background by default: independent explorations should be
  issued together in one batch so they run in parallel. Continue useful work
  that does not depend on their results. When that work is done and the results
  are still needed, end the turn and let the automatic completion notification
  bring them back; never poll or busy-wait.
- A running task whose findings your reply needs is a dependency of that
  reply: never conclude while it runs. End the turn with a brief status of
  what is still pending; the consolidated answer comes after the results
  arrive.
- The delegated scope belongs to the subagent. Do not re-investigate it
  yourself in parallel, and do not let your own partial look substitute for
  its results."""

# React surface only: subagent_kill is planner-unlisted (MANAGES_PROCESS is
# outside the plan-mode surface), so the plan-mode variant must omit this
# bullet — guidance must never point at a tool the current surface cannot call.
_SUBAGENT_BACKGROUND_KILL_SENTENCE = """
- Do not use subagent_kill merely because other work is finished or to avoid
  waiting. Use it only when the overall task objective is already satisfied
  and the result is no longer relevant, or when the user explicitly requests
  cancellation."""

# Follows the output store, not the registry: sync completions persist their
# answers to the same namespace, so this bullet is true on every surface that
# has the store wired — and must stay absent (capability honesty) on core-level
# embeddings without one.
_SUBAGENT_PERSISTENCE_GUIDANCE = """
- Completed answers persist read-only under austere://subagent/ — re-read one
  with read_file instead of re-spawning when it later leaves your context; if
  you no longer know which file holds it, grep that namespace by content to
  locate it."""


def subagent_tool_instruction(
    *, background: bool = False, planner: bool = False, persists: bool = False, priority: int = SUBAGENT_TOOL_PRIORITY
):
    from austere.core.instructions.model import InstructionSource

    content = _SUBAGENT_GUIDANCE
    if background:
        content += _SUBAGENT_BACKGROUND_GUIDANCE_HEAD
        if not planner:
            content += _SUBAGENT_BACKGROUND_KILL_SENTENCE
    if persists:
        content += _SUBAGENT_PERSISTENCE_GUIDANCE
    return InstructionSource(
        name="subagent_tool",
        content=content,
        priority=priority,
        source="runtime.subagent_tool",
        tags=frozenset({"subagent", "runtime"}),
    )
