from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from austere.core.persistence.subagent_outputs import SubagentOutputStore, normalize_subagent_output_name
from austere.core.resources.model import ResolvedResource, ResourceCapability, ResourceError, ResourceRef


class SubagentResourceHandler:
    """Read-only view of the current run's completed subagent answers.

    Subagent answers land as ``austere://subagent/<task-id>.md`` when an
    exploration completes — background and sync alike; the root URI lists
    them. The namespace is deliberately not writable through the resource
    layer: the explore tool's completion paths are the only writers, so the
    URI a completion notification or an eviction stub hands to the model
    always reflects what the subagent actually returned. Answers are grep
    material as much as read material, hence SEARCH_TEXT on both the root
    and the files.
    """

    namespace = "subagent"
    root_uri = "austere://subagent/"
    _file_capabilities = frozenset(
        {
            ResourceCapability.READ_TEXT,
            ResourceCapability.METADATA,
            ResourceCapability.SEARCH_TEXT,
        }
    )
    _root_capabilities = frozenset(
        {
            ResourceCapability.LIST,
            ResourceCapability.METADATA,
            ResourceCapability.SEARCH_TEXT,
        }
    )

    def __init__(self, *, store: SubagentOutputStore, current_run_id: Callable[[], str]) -> None:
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
            try:
                name = normalize_subagent_output_name(parsed.path[1:])
            except ValueError as exc:
                raise ResourceError(str(exc)) from exc
        else:
            raise ResourceError("subagent resource path must start with '/'")
        return ResourceRef(uri=uri, namespace=self.namespace, scope="current-run", name=name)

    def resolve(self, uri: str, capability: ResourceCapability) -> ResolvedResource:
        ref = self.parse(uri)
        is_root = ref.name == ""
        allowed = self._root_capabilities if is_root else self._file_capabilities
        if capability not in allowed:
            raise ResourceError(f"resource {uri!r} does not support {capability.value}")
        run_id = self._current_run_id()
        path = self._store.output_dir(run_id) if is_root else self._store.output_path(run_id, ref.name)
        kind = "directory" if is_root else "file"
        return ResolvedResource(uri=uri, kind=kind, readonly=True, path=path)

    def display_uri_for_path(self, path: str | Path) -> str | None:
        try:
            return self._store.display_uri_for_path(self._current_run_id(), path)
        except Exception:
            return None
