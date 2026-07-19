from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from austere.core.persistence.plan_file import PlanFileStore, normalize_plan_file_name
from austere.core.resources.model import ResolvedResource, ResourceCapability, ResourceError, ResourceRef


class PlanResourceHandler:
    """Read-only view of the current run's plan files.

    Plan drafts live as named files (``austere://plans/<name>.md``, selected
    per planning session by write_plan); the root URI lists them. The
    namespace is deliberately not writable through the resource layer: the
    plan-mode tools (write_plan/update_plan) are the single write path, so an
    approved ``write_file`` can never bypass the plan-mode surface to edit a
    plan.
    """

    namespace = "plans"
    root_uri = "austere://plans/"
    _file_capabilities = frozenset(
        {
            ResourceCapability.READ_TEXT,
            ResourceCapability.METADATA,
        }
    )
    _root_capabilities = frozenset(
        {
            ResourceCapability.LIST,
            ResourceCapability.METADATA,
        }
    )

    def __init__(self, *, store: PlanFileStore, current_run_id: Callable[[], str]) -> None:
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
                name = normalize_plan_file_name(parsed.path[1:])
            except ValueError as exc:
                raise ResourceError(str(exc)) from exc
        else:
            raise ResourceError("plans resource path must start with '/'")
        return ResourceRef(uri=uri, namespace=self.namespace, scope="current-run", name=name)

    def resolve(self, uri: str, capability: ResourceCapability) -> ResolvedResource:
        ref = self.parse(uri)
        is_root = ref.name == ""
        allowed = self._root_capabilities if is_root else self._file_capabilities
        if capability not in allowed:
            raise ResourceError(f"resource {uri!r} does not support {capability.value}")
        run_id = self._current_run_id()
        path = self._store.plan_dir(run_id) if is_root else self._store.plan_path(run_id, ref.name)
        kind = "directory" if is_root else "file"
        return ResolvedResource(uri=uri, kind=kind, readonly=True, path=path)

    def display_uri_for_path(self, path: str | Path) -> str | None:
        try:
            return self._store.display_uri_for_path(self._current_run_id(), path)
        except Exception:
            return None
