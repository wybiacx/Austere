from __future__ import annotations

from collections.abc import Iterable

from austere.core.instructions.model import InstructionSource
from austere.core.skills.model import SkillDescriptor

# Sits after memory (56) and before the safety layer (70) so safety always wins.
SKILL_MANIFEST_PRIORITY = 57


def skill_manifest_instruction(
    descriptors: Iterable[SkillDescriptor],
    *,
    priority: int = SKILL_MANIFEST_PRIORITY,
) -> InstructionSource | None:
    """Build the discovery-layer instruction listing available skills.

    Returns ``None`` when no skills exist so nothing is injected (matching the
    other instruction sources' "empty means absent" convention)."""

    descriptors = tuple(descriptors)
    if not descriptors:
        return None
    lines = [
        "Available Skills:",
        "Skills are on-demand instruction manuals for specific kinds of tasks. "
        "When the current task matches a skill, call the `skill` tool with its name "
        "to load the full instructions, then follow them. Do not call `skill` again "
        "for a skill whose full instructions are already available in the current "
        "context, unless the user asks to reload it, the skill may have changed, the "
        "previous load failed, or the needed instructions are no longer present.",
        "",
    ]
    for descriptor in descriptors:
        lines.append(f"- {descriptor.name}: {descriptor.description}")
    return InstructionSource(
        name="skills",
        content="\n".join(lines),
        priority=priority,
        source="runtime.skills",
        tags=frozenset({"skills", "runtime"}),
    )
