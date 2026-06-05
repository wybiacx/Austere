from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from typing import Any

from austere.core.artifacts import Artifact
from austere.core.tools.providers.base import RiskLevel, ToolDefinition, ToolProvider
from austere.core.tools.result import ToolResult


class LocalToolProvider(ToolProvider):
    def __init__(self, *, provider_name: str = "local"):
        self._definitions: dict[str, ToolDefinition] = {}
        self._tools: dict[str, Callable[..., Any]] = {}
        self.provider_name = provider_name

    def register(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        func: Callable[..., Any],
        *,
        risk: RiskLevel = RiskLevel.SAFE,
    ) -> None:
        self._definitions[name] = ToolDefinition(
            name=name,
            description=description,
            schema=parameters,
            risk=risk,
            provider=self.provider_name,
        )
        self._tools[name] = func

    def list(self) -> list[ToolDefinition]:
        return list(self._definitions.values())

    def schemas(self) -> list[dict[str, Any]]:
        return [definition.to_openai_schema() for definition in self.list()]

    async def invoke(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        if name not in self._tools:
            return ToolResult(status="error", text=f"unknown tool '{name}'")
        func = self._tools[name]
        if inspect.iscoroutinefunction(func):
            result = await func(**arguments)
        else:
            # Synchronous tools (notably bash/shell) can block for the full
            # command timeout. Run them off the event loop so the loop stays
            # free to service the user stop signal and UI refreshes. to_thread
            # propagates the current contextvars, so per-toolset state survives.
            result = await asyncio.to_thread(func, **arguments)
            if inspect.isawaitable(result):
                result = await result
        if isinstance(result, ToolResult):
            return result
        if isinstance(result, Artifact):
            return ToolResult(status="ok", text=result.summary(), data=result, artifacts=[result])
        return ToolResult(status="ok", text=str(result), data=result)
