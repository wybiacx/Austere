from __future__ import annotations

from dataclasses import dataclass

from austere.core.skills.model import SkillDescriptor
from austere.core.skills.parse import split_frontmatter
from austere.core.skills.registry import SKILL_FILENAME


@dataclass(frozen=True)
class SkillResourceRef:
    relative_path: str
    absolute_path: str


@dataclass(frozen=True)
class SkillBody:
    name: str
    body: str
    resources: tuple[SkillResourceRef, ...]


def load_skill_body(descriptor: SkillDescriptor) -> SkillBody:
    """Read a skill's full instruction body and enumerate its bundled files.

    Bundled files (everything in the skill directory except SKILL.md) are listed
    with both their relative and absolute paths so the agent can read them with
    ``read_file`` or run them with ``bash`` — first-party filesystem tools
    require absolute paths.
    """

    text = descriptor.path.read_text(encoding="utf-8")
    _, body = split_frontmatter(text)
    root = descriptor.root_path
    resources: list[SkillResourceRef] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == SKILL_FILENAME:
            continue
        resources.append(
            SkillResourceRef(
                relative_path=path.relative_to(root).as_posix(),
                absolute_path=str(path),
            )
        )
    return SkillBody(name=descriptor.name, body=body, resources=tuple(resources))


def render_skill_body(loaded: SkillBody) -> str:
    """Render a skill body plus its bundled-file listing as a single block of
    text, shared by the ``skill`` tool result and the manual ``/skill`` path."""

    parts = [loaded.body]
    if loaded.resources:
        lines = ["", "Bundled files (read with read_file or run with bash as needed):"]
        for resource in loaded.resources:
            lines.append(f"- {resource.relative_path}  (absolute: {resource.absolute_path})")
        parts.append("\n".join(lines))
    return "\n".join(parts)
