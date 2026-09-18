from __future__ import annotations

import sys
from dataclasses import dataclass
from urllib.parse import quote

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

    Bundled files are read through skill URIs; scripts retain their real paths
    for execution through the existing shell tool.
    """

    root = descriptor.root_path
    if not descriptor.path.resolve().is_relative_to(root.resolve()):
        raise OSError("skill instructions escape the selected skill directory")
    text = descriptor.path.read_text(encoding="utf-8")
    _, body = split_frontmatter(text)
    resources: list[SkillResourceRef] = []
    for path in sorted(root.rglob("*")):
        if (
            not path.is_file()
            or path.name == SKILL_FILENAME
            or "__pycache__" in path.parts
            or path.suffix == ".pyc"
            or not path.resolve().is_relative_to(root.resolve())
        ):
            continue
        resources.append(
            SkillResourceRef(
                relative_path=path.relative_to(root).as_posix(),
                absolute_path=str(path.resolve()),
            )
        )
    return SkillBody(name=descriptor.name, body=body, resources=tuple(resources))


def render_skill_body(loaded: SkillBody) -> str:
    """Render a skill body plus its bundled-file listing as a single block of
    text, shared by the ``skill`` tool result and the manual ``/skill`` path."""

    parts = [loaded.body]
    if loaded.resources:
        lines = [
            "",
            "Bundled files (read with read_file using the URI; do not resolve relative paths against the workspace):",
        ]
        for resource in loaded.resources:
            uri = f"austere://skills/{quote(loaded.name, safe='')}/{quote(resource.relative_path, safe='/')}"
            lines.append(f"- {resource.relative_path}: {uri}")
            if resource.relative_path.startswith("scripts/"):
                lines.append(f"  Execution path: {resource.absolute_path}")
        if any(
            resource.relative_path.startswith("scripts/") and resource.relative_path.endswith(".py")
            for resource in loaded.resources
        ):
            lines.append(f"Python interpreter: {sys.executable}")
            lines.append(
                "Execute scripts using these real paths with the available bash/shell tool "
                "and its normal approval policy. "
                "URIs are not executable paths."
            )
        parts.append("\n".join(lines))
    return "\n".join(parts)
