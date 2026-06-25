from __future__ import annotations

import inspect

from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
from austere.core.tools.contracts.provider import (
    ToolDefinition,
    ToolProvider,
    closable_provider,
    preflight_provider,
    previewable_provider,
)
from austere.core.tools.contracts.result import ToolResult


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

    async def invoke(self, name: str, arguments: dict) -> ToolResult:
        provider = self._tool_map.get(name)
        if provider is None:
            return ToolResult(status="error", text=f"unknown tool '{name}'")
        return await provider.invoke(name, arguments)

    async def preview(self, name: str, arguments: dict) -> ToolPreview | None:
        provider = self._tool_map.get(name)
        previewable = previewable_provider(provider)
        if previewable is None:
            return None
        return await previewable.preview(name, arguments)

    async def preflight(self, name: str, arguments: dict) -> ToolPreflight | None:
        provider = self._tool_map.get(name)
        preflightable = preflight_provider(provider)
        if preflightable is None:
            return None
        return await preflightable.preflight(name, arguments)

    async def close(self) -> None:
        for provider in reversed(self.providers):
            closable = closable_provider(provider)
            if closable is None:
                continue
            result = closable.close()
            if inspect.isawaitable(result):
                await result
