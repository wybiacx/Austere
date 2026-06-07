from __future__ import annotations

import inspect

from austere.core.tools.preview import ToolPreflight, ToolPreview
from austere.core.tools.providers.base import ToolDefinition, ToolProvider
from austere.core.tools.result import ToolResult


class CompositeToolProvider(ToolProvider):
    def __init__(self, providers: list[ToolProvider]):
        self.providers = providers
        self._tool_map: dict[str, ToolProvider] = {}
        for provider in providers:
            for definition in provider.list():
                if definition.name in self._tool_map:
                    raise RuntimeError(f"Duplicate tool name '{definition.name}' discovered in tool providers.")
                self._tool_map[definition.name] = provider

    def list(self) -> list[ToolDefinition]:
        definitions: list[ToolDefinition] = []
        for provider in self.providers:
            definitions.extend(provider.list())
        return definitions

    def schemas(self) -> list[dict]:
        schemas: list[dict] = []
        for provider in self.providers:
            schemas.extend(provider.schemas())
        return schemas

    async def invoke(self, name: str, arguments: dict) -> ToolResult:
        provider = self._tool_map.get(name)
        if provider is None:
            return ToolResult(status="error", text=f"unknown tool '{name}'")
        return await provider.invoke(name, arguments)

    async def preview(self, name: str, arguments: dict) -> ToolPreview | None:
        provider = self._tool_map.get(name)
        preview = getattr(provider, "preview", None)
        if preview is None:
            return None
        return await preview(name, arguments)

    async def preflight(self, name: str, arguments: dict) -> ToolPreflight | None:
        provider = self._tool_map.get(name)
        preflight = getattr(provider, "preflight", None)
        if preflight is None:
            return None
        return await preflight(name, arguments)

    async def close(self) -> None:
        for provider in reversed(self.providers):
            close = getattr(provider, "close", None)
            if close is None:
                continue
            result = close()
            if inspect.isawaitable(result):
                await result
