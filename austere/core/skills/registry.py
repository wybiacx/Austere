from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import Path

from austere.core.skills.model import SkillDescriptor
from austere.core.skills.parse import split_frontmatter

SKILL_FILENAME = "SKILL.md"


def builtin_skills_root() -> Path:
    """Directory of the built-in (ships-with-Austere) skills.

    Anchored on this module's location so it resolves correctly both in the
    source tree and in an unpacked wheel (the ``builtin/`` data directory sits
    alongside the skills package)."""

    return Path(__file__).resolve().parent / "builtin"


class SkillRegistry:
    """Discovers skills under the built-in, global, and project roots.

    Layout: ``<root>/<name>/SKILL.md``. The directory name is the authoritative
    skill name; a mismatching ``name`` in frontmatter is ignored. Precedence is
    built-in < global < project: a user skill overrides a same-named built-in.
    Within the global and project tiers, a later root overrides an earlier one.
    Malformed or description-less skills are skipped (never raised), since a
    skill with no description has no discovery basis.
    """

    def __init__(
        self,
        *,
        builtin_root: Path | None = None,
        global_roots: Iterable[Path] = (),
        project_roots: Iterable[Path] = (),
    ) -> None:
        self._builtin_root = builtin_root
        self._global_roots = tuple(global_roots)
        self._project_roots = tuple(project_roots)
        self._cache: tuple[SkillDescriptor, ...] | None = None

    def descriptors(self) -> tuple[SkillDescriptor, ...]:
        # The skill set is stable within a session; memoize the discovery scan
        # and refresh it explicitly via reload(). Only the discovery layer
        # (name/description) is cached — skill bodies are read live by
        # load_skill_body(), so editing a SKILL.md body takes effect immediately
        # while adding/removing skills or editing frontmatter needs a reload().
        if self._cache is None:
            self._cache = self._scan_all()
        return self._cache

    def reload(self) -> None:
        self._cache = None

    def get(self, name: str) -> SkillDescriptor | None:
        for descriptor in self.descriptors():
            if descriptor.name == name:
                return descriptor
        return None

    def _scan_all(self) -> tuple[SkillDescriptor, ...]:
        by_name: dict[str, SkillDescriptor] = {}
        if self._builtin_root is not None:
            for descriptor in self._scan(self._builtin_root, "builtin"):
                by_name[descriptor.name] = descriptor
        for root in self._global_roots:
            for descriptor in self._scan(root, "global"):
                by_name[descriptor.name] = descriptor
        for root in self._project_roots:
            for descriptor in self._scan(root, "project"):
                by_name[descriptor.name] = descriptor
        return tuple(sorted(by_name.values(), key=lambda d: d.name))

    def _scan(self, root: Path, source: str) -> Iterator[SkillDescriptor]:
        try:
            if not root.is_dir():
                return
            entries = sorted(root.iterdir())
        except OSError:
            return
        for entry in entries:
            skill_md = entry / SKILL_FILENAME
            try:
                if not entry.is_dir() or not skill_md.is_file():
                    continue
                if not skill_md.resolve().is_relative_to(entry.resolve()):
                    continue
                text = skill_md.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            meta, _ = split_frontmatter(text)
            description = meta.get("description", "").strip()
            if not description:
                continue
            yield SkillDescriptor(
                name=entry.name,
                description=description,
                path=skill_md,
                source=source,
            )
