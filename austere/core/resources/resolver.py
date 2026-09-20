from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlparse

from austere.core.persistence.plan_file import PlanFileStore
from austere.core.persistence.subagent_outputs import SubagentOutputStore
from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.persistence.web_pages import WebPageStore
from austere.core.resources.memory import MemoryResourceHandler
from austere.core.resources.model import ResolvedResource, ResourceCapability, ResourceError, ResourceRef
from austere.core.resources.plan import PlanResourceHandler
from austere.core.resources.skills import SkillResourceHandler
from austere.core.resources.subagent import SubagentResourceHandler
from austere.core.resources.tool_output import ToolOutputResourceHandler
from austere.core.resources.web import WebResourceHandler

if TYPE_CHECKING:
    from austere.core.skills.registry import SkillRegistry


class ResourceHandler(Protocol):
    namespace: str

    def parse(self, uri: str) -> ResourceRef: ...

    def resolve(self, uri: str, capability: ResourceCapability) -> ResolvedResource: ...

    def display_uri_for_path(self, path: str | Path) -> str | None: ...


class AustereResourceResolver:
    def __init__(self, handlers: list[ResourceHandler] | None = None) -> None:
        self._handlers = {handler.namespace: handler for handler in handlers or []}

    @classmethod
    def for_runtime(
        cls,
        *,
        tool_output_store: ToolOutputStore | None,
        current_run_id: Callable[[], str],
        memory_root: Path | None = None,
        current_workspace_id: Callable[[], str] | None = None,
        plan_file_store: PlanFileStore | None = None,
        subagent_output_store: SubagentOutputStore | None = None,
        skill_registry: SkillRegistry | None = None,
        web_page_store: WebPageStore | None = None,
    ) -> AustereResourceResolver:
        handlers: list[ResourceHandler] = [
            ToolOutputResourceHandler(store=tool_output_store, current_run_id=current_run_id)
        ]
        if web_page_store is not None:
            handlers.append(WebResourceHandler(web_page_store, current_run_id))
        if memory_root is not None and current_workspace_id is not None:
            handlers.append(MemoryResourceHandler(root=memory_root, current_workspace_id=current_workspace_id))
        if plan_file_store is not None:
            handlers.append(PlanResourceHandler(store=plan_file_store, current_run_id=current_run_id))
        if subagent_output_store is not None:
            handlers.append(SubagentResourceHandler(store=subagent_output_store, current_run_id=current_run_id))
        if skill_registry is not None:
            handlers.append(SkillResourceHandler(skill_registry))
        return cls(handlers)

    def is_resource_uri(self, value: str) -> bool:
        return urlparse(value).scheme == "austere"

    def parse(self, uri: str) -> ResourceRef:
        handler = self._handler_for_uri(uri)
        return handler.parse(uri)

    def resolve(self, uri: str, capability: ResourceCapability) -> ResolvedResource:
        handler = self._handler_for_uri(uri)
        return handler.resolve(uri, capability)

    def display_uri_for_path(self, path: str | Path) -> str | None:
        for handler in self._handlers.values():
            display = handler.display_uri_for_path(path)
            if display is not None:
                return display
        return None

    def _handler_for_uri(self, uri: str) -> ResourceHandler:
        parsed = urlparse(uri)
        if parsed.scheme != "austere":
            raise ResourceError(f"unsupported resource scheme: {parsed.scheme!r}")
        handler = self._handlers.get(parsed.netloc)
        if handler is None:
            raise ResourceError(f"unsupported austere resource namespace: {parsed.netloc!r}")
        return handler
