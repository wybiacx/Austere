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


def subagent_tool_instruction(*, priority: int = SUBAGENT_TOOL_PRIORITY):
    from austere.core.instructions.model import InstructionSource

    return InstructionSource(
        name="subagent_tool",
        content=_SUBAGENT_GUIDANCE,
        priority=priority,
        source="runtime.subagent_tool",
        tags=frozenset({"subagent", "runtime"}),
    )
