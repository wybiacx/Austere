from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from urllib.parse import unquote, urlparse

from austere.core.resources.model import ResolvedResource, ResourceCapability, ResourceError, ResourceRef

DEFAULT_PROJECT_MEMORY_INDEX = (
    "# Project Memory Index\n\n"
    "- facts.md: Durable project facts.\n"
    "- preferences.md: Project-specific preferences.\n"
    "- workflows.md: Project-specific workflows.\n"
)


def memory_path_for_uri(root: Path, uri: str) -> Path:
    prefix = "austere://memory/"
    if not uri.startswith(prefix):
        return root / "unknown"
    rel = uri[len(prefix) :].strip("/")
    return root / rel


def project_index_path_for_memory_uri_path(path: str | Path, uri: str) -> Path | None:
    prefix = "austere://memory/projects/"
    if not uri.startswith(prefix):
        return None
    rel_parts = uri[len(prefix) :].strip("/").split("/")
    if len(rel_parts) < 2 or rel_parts[-1] == "index.md":
        return None
    index_path = Path(path).parent
    for _ in rel_parts[1:-1]:
        index_path = index_path.parent
    return index_path / "index.md"


class MemoryResourceHandler:
    namespace = "memory"
    root_uri = "austere://memory/"
    _read_capabilities = frozenset(
        {
            ResourceCapability.READ_TEXT,
            ResourceCapability.LIST,
            ResourceCapability.SEARCH_TEXT,
            ResourceCapability.METADATA,
        }
    )
    _write_capabilities = frozenset({ResourceCapability.WRITE_TEXT})

    def __init__(self, *, root: Path, current_workspace_id: Callable[[], str]) -> None:
        self._root = root.expanduser().resolve(strict=False)
        self._current_workspace_id = current_workspace_id

    def parse(self, uri: str) -> ResourceRef:
        parsed = urlparse(uri)
        if parsed.scheme != "austere":
            raise ResourceError(f"unsupported resource scheme: {parsed.scheme!r}")
        if parsed.netloc != self.namespace:
            raise ResourceError(f"unsupported austere resource namespace: {parsed.netloc!r}")
        if parsed.params or parsed.query or parsed.fragment:
            raise ResourceError("austere resource URIs must not include params, query, or fragment")
        if parsed.path in {"", "/"}:
            return ResourceRef(uri=uri, namespace=self.namespace, scope="global-user", name="", path="")
        if not parsed.path.startswith("/"):
            raise ResourceError("memory resource path must start with '/'")
        if parsed.path.startswith("//"):
            raise ResourceError("memory resource path must be relative to the memory root")

        path = unquote(parsed.path[1:])
        self._validate_path(path)
        name = path.rstrip("/")
        self._validate_project_scope(name)
        return ResourceRef(uri=uri, namespace=self.namespace, scope=self._scope_for_path(name), name=name, path=name)

    def resolve(self, uri: str, capability: ResourceCapability) -> ResolvedResource:
        ref = self.parse(uri)
        self._validate_capability_scope(ref.path or "", capability)
        is_root = ref.path in {None, ""}
        is_file = bool(ref.path) and Path(ref.path).suffix == ".md"
        if capability in self._write_capabilities and not is_file:
            raise ResourceError(f"resource {uri!r} does not support {capability.value}")
        if capability == ResourceCapability.READ_TEXT and not is_file:
            raise ResourceError(f"resource {uri!r} does not support {capability.value}")
        if capability not in self._read_capabilities and capability not in self._write_capabilities:
            raise ResourceError(f"resource {uri!r} does not support {capability.value}")

        path = self._root if is_root else self._root / (ref.path or "")
        resolved = path.resolve(strict=False)
        if not self._is_inside_root(resolved):
            raise ResourceError("memory resource path escapes the memory root")
        kind = "file" if is_file else "directory"
        return ResolvedResource(
            uri=uri,
            kind=f"memory-{kind}",
            readonly=capability not in self._write_capabilities,
            path=resolved,
        )

    def display_uri_for_path(self, path: str | Path) -> str | None:
        try:
            resolved = Path(path).expanduser().resolve(strict=False)
            if not self._is_inside_root(resolved):
                return None
            if resolved == self._root:
                return self.root_uri
            rel = resolved.relative_to(self._root).as_posix()
            if Path(rel).suffix and Path(rel).suffix != ".md":
                return None
            uri = f"austere://memory/{rel}"
            return f"{uri}/" if resolved.is_dir() else uri
        except Exception:
            return None

    def current_project_uri(self) -> str:
        return f"austere://memory/projects/{self._current_workspace_id()}/"

    @property
    def root_path(self) -> Path:
        return self._root

    def _validate_path(self, path: str) -> None:
        if "\x00" in path:
            raise ResourceError("memory resource path must not contain null bytes")
        if "\\" in path:
            raise ResourceError("memory resource path must use '/' separators")
        if path.startswith("/"):
            raise ResourceError("memory resource path must be relative")
        parts = path.split("/")
        if "" in parts[:-1]:
            raise ResourceError("memory resource path must not contain empty segments")
        for index, part in enumerate(parts):
            if part in {"", ".", ".."}:
                if part == "" and path.endswith("/") and index == len(parts) - 1:
                    continue
                raise ResourceError("memory resource path must not contain dot or empty segments")
        if not path.endswith("/") and Path(path).suffix and Path(path).suffix != ".md":
            raise ResourceError("memory resource files must use the .md extension")

    def _scope_for_path(self, path: str) -> str:
        parts = path.split("/")
        if parts[:1] == ["projects"] and len(parts) >= 2:
            return f"project:{parts[1]}"
        if parts[:1] == ["global"]:
            return "global-user"
        return "global-user"

    def _validate_project_scope(self, path: str) -> None:
        parts = path.split("/")
        if parts[:1] == ["projects"] and len(parts) >= 2 and parts[1] != self._current_workspace_id():
            raise ResourceError("memory project id does not match the current workspace")

    def _validate_capability_scope(self, path: str, capability: ResourceCapability) -> None:
        normalized = path.rstrip("/")
        if normalized == "projects":
            raise ResourceError("memory projects root is not accessible")
        if capability == ResourceCapability.LIST and normalized == "":
            raise ResourceError("memory root does not support list")
        if capability == ResourceCapability.SEARCH_TEXT and normalized == "":
            raise ResourceError("memory root does not support search")

    def _is_inside_root(self, path: Path) -> bool:
        try:
            return os.path.commonpath([os.fspath(path), os.fspath(self._root)]) == os.fspath(self._root)
        except ValueError:
            return False
