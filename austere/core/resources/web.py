from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from austere.core.persistence.web_pages import WEB_URI_PREFIX, WebPageStore
from austere.core.resources.model import ResolvedResource, ResourceCapability, ResourceError, ResourceRef


class WebResourceHandler:
    namespace = "web"

    def __init__(self, store: WebPageStore, current_run_id: Callable[[], str]):
        self._store = store
        self._current_run_id = current_run_id

    def parse(self, uri: str) -> ResourceRef:
        parsed = urlparse(uri)
        if parsed.scheme != "austere" or parsed.netloc != self.namespace:
            raise ResourceError("invalid web resource URI")
        if parsed.params or parsed.query or parsed.fragment or not parsed.path.startswith("/"):
            raise ResourceError("invalid web resource URI")
        name = parsed.path[1:]
        if name:
            try:
                self._store.resolve_path(self._current_run_id(), name)
            except ValueError as exc:
                raise ResourceError(str(exc)) from exc
        return ResourceRef(uri=uri, namespace=self.namespace, scope="current-run", name=name)

    def resolve(self, uri: str, capability: ResourceCapability) -> ResolvedResource:
        ref = self.parse(uri)
        if capability == ResourceCapability.WRITE_TEXT or (not ref.name and capability == ResourceCapability.READ_TEXT):
            raise ResourceError(f"resource {uri!r} does not support {capability.value}")
        path = (
            self._store.resolve_path(self._current_run_id(), ref.name)
            if ref.name
            else self._store.output_dir(self._current_run_id())
        )
        return ResolvedResource(uri=uri, kind="file" if ref.name else "directory", readonly=True, path=path)

    def display_uri_for_path(self, path: str | Path) -> str | None:
        candidate = Path(path).expanduser().resolve()
        try:
            expected = self._store.resolve_path(self._current_run_id(), candidate.name)
        except ValueError:
            return None
        return WEB_URI_PREFIX + candidate.name if candidate == expected else None
