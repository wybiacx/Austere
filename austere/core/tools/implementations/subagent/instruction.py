from __future__ import annotations

SUBAGENT_TOOL_PRIORITY = 65

_SUBAGENT_GUIDANCE = """\
Exploration delegation (the explore tool is available):
- Delegating reconnaissance protects your own context window: the subagent
  burns its context reading files so yours keeps only the conclusions. Prefer
  it over reading through many files yourself when you need the map, not the
  raw text.
- Write `task` as a verifiable end state, not an activity: "list every
  location that resolves or validates filesystem paths, with file:line", not
  "investigate path handling".
- Always demand evidence anchors (file:line) in `expected_output`, sized so
  you can spot-check the claims without re-reading the files yourself.
- Spot-check a few returned anchors instead of re-reading everything the
  subagent read — re-reading forfeits the isolation you delegated for.
- Items under "Open questions" in the result are unconfirmed by definition.
  Triage them yourself; never present them as established findings."""

# Appended only when the runtime actually has the background registry —
# capability honesty: on a sync-only surface this guidance would describe
# tools and notifications that do not exist.
_SUBAGENT_BACKGROUND_GUIDANCE_HEAD = """
- Spawns run in the background by default: independent explorations should be
  issued together in one batch so they run in parallel. After spawning, keep
  working or end your turn — completion is announced to you automatically;
  never poll or idle waiting for it."""

# React surface only: subagent_kill is planner-unlisted (MANAGES_PROCESS is
# outside the plan-mode surface), so the plan-mode variant must omit this
# sentence — guidance must never point at a tool the current surface cannot
# call.
_SUBAGENT_BACKGROUND_KILL_SENTENCE = " Stop a task you no longer need with subagent_kill."

_SUBAGENT_BACKGROUND_GUIDANCE_TAIL = """
- Completed answers persist read-only under austere://subagent/ — re-read one
  with read_file instead of re-spawning when it later leaves your context."""


def subagent_tool_instruction(
    *, background: bool = False, planner: bool = False, priority: int = SUBAGENT_TOOL_PRIORITY
):
    from austere.core.instructions.model import InstructionSource

    content = _SUBAGENT_GUIDANCE
    if background:
        content += _SUBAGENT_BACKGROUND_GUIDANCE_HEAD
        if not planner:
            content += _SUBAGENT_BACKGROUND_KILL_SENTENCE
        content += _SUBAGENT_BACKGROUND_GUIDANCE_TAIL
    return InstructionSource(
        name="subagent_tool",
        content=content,
        priority=priority,
        source="runtime.subagent_tool",
        tags=frozenset({"subagent", "runtime"}),
    )
