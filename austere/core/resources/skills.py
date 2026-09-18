from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, urlparse

from austere.core.resources.model import ResolvedResource, ResourceCapability, ResourceError, ResourceRef

if TYPE_CHECKING:
    from austere.core.skills.registry import SkillRegistry


class SkillResourceHandler:
    """Read-only resources from the registry's currently selected skill."""

    namespace = "skills"

    def __init__(self, registry: SkillRegistry):
        self.registry = registry

    def parse(self, uri: str) -> ResourceRef:
        parsed = urlparse(uri)
        if parsed.scheme != "austere" or parsed.netloc != self.namespace:
            raise ResourceError("invalid skill resource URI")
        if parsed.params or parsed.query or parsed.fragment:
            raise ResourceError("skill URIs must not include params, query, or fragment")
        path = unquote(parsed.path)
        parts = path.removeprefix("/").rstrip("/").split("/")
        if not path.startswith("/") or any(
            not p or p in {".", ".."} or "\\" in p or ":" in p or "\x00" in p for p in parts
        ):
            raise ResourceError("specify a skill name and a safe relative resource path; use /skill to list skills")
        return ResourceRef(uri=uri, namespace=self.namespace, scope=parts[0], name="/".join(parts[1:]))

    def resolve(self, uri: str, capability: ResourceCapability) -> ResolvedResource:
        ref = self.parse(uri)
        if capability not in {ResourceCapability.READ_TEXT, ResourceCapability.LIST, ResourceCapability.METADATA}:
            raise ResourceError("skill resource URIs are read-only")
        descriptor = self.registry.get(ref.scope)
        if descriptor is None:
            raise ResourceError(f"unknown skill: {ref.scope}; try /skill reload")
        root = descriptor.root_path.resolve()
        path = (root / ref.name).resolve()
        if not path.is_relative_to(root):
            raise ResourceError("skill resource escapes the selected skill directory")
        if not path.exists():
            raise ResourceError(f"resource missing from selected skill: {ref.scope}/{ref.name}")
        if capability == ResourceCapability.READ_TEXT and not path.is_file():
            raise ResourceError("skill text reads require a file")
        if capability == ResourceCapability.LIST and not path.is_dir():
            raise ResourceError("skill listings require a directory")
        return ResolvedResource(uri=uri, kind="directory" if path.is_dir() else "file", readonly=True, path=path)

    def display_uri_for_path(self, path: str | Path) -> str | None:
        target = Path(path).resolve()
        for descriptor in self.registry.descriptors():
            root = descriptor.root_path.resolve()
            if target.is_relative_to(root):
                relative = target.relative_to(root).as_posix()
                return f"austere://skills/{quote(descriptor.name, safe='')}/" + (
                    quote(relative, safe="/") if relative != "." else ""
                )
        return None
