from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.resources.model import ResolvedResource, ResourceCapability, ResourceError, ResourceRef


class ToolOutputResourceHandler:
    namespace = "tool-output"
    root_uri = "austere://tool-output/"
    _file_capabilities = frozenset(
        {
            ResourceCapability.READ_TEXT,
            ResourceCapability.LIST,
            ResourceCapability.SEARCH_TEXT,
            ResourceCapability.METADATA,
        }
    )
    _root_capabilities = frozenset(
        {
            ResourceCapability.LIST,
            ResourceCapability.SEARCH_TEXT,
            ResourceCapability.METADATA,
        }
    )

    def __init__(self, *, store: ToolOutputStore | None, current_run_id: Callable[[], str]) -> None:
        self._store = store
        self._current_run_id = current_run_id

    def parse(self, uri: str) -> ResourceRef:
        parsed = urlparse(uri)
        if parsed.scheme != "austere":
            raise ResourceError(f"unsupported resource scheme: {parsed.scheme!r}")
        if parsed.netloc != self.namespace:
            raise ResourceError(f"unsupported austere resource namespace: {parsed.netloc!r}")
        if parsed.params or parsed.query or parsed.fragment:
            raise ResourceError("austere resource URIs must not include params, query, or fragment")
        if parsed.path == "/":
            name = ""
        elif parsed.path.startswith("/"):
            name = parsed.path[1:]
        else:
            raise ResourceError("tool-output resource path must start with '/'")
        if name:
            self._validate_name(name)
        return ResourceRef(uri=uri, namespace=self.namespace, scope="current-run", name=name)

    def resolve(self, uri: str, capability: ResourceCapability) -> ResolvedResource:
        ref = self.parse(uri)
        is_root = ref.name == ""
        allowed = self._root_capabilities if is_root else self._file_capabilities
        if capability not in allowed:
            raise ResourceError(f"resource {uri!r} does not support {capability.value}")
        if self._store is None:
            raise ResourceError("durable tool output resources are not available for this runtime")
        run_id = self._current_run_id()
        path = self._store.output_dir(run_id) if is_root else self._store.resolve_output_path(run_id, ref.name)
        kind = "directory" if is_root else "file"
        return ResolvedResource(uri=uri, kind=kind, readonly=True, path=path)

    def display_uri_for_path(self, path: str | Path) -> str | None:
        if self._store is None:
            return None
        try:
            return self._store.display_uri_for_path(self._current_run_id(), path)
        except Exception:
            return None

    def _validate_name(self, name: str) -> None:
        if "\x00" in name:
            raise ResourceError("tool-output resource name must not contain null bytes")
        if "/" in name or "\\" in name:
            raise ResourceError("tool-output resource name must be a basename")
        if name in {".", ".."}:
            raise ResourceError("tool-output resource name must not be '.' or '..'")
