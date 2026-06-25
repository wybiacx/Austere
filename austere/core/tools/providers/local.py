from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from typing import Any

from austere.core.artifacts import Artifact
from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
from austere.core.tools.contracts.provider import (
    RiskLevel,
    ToolCategory,
    ToolDefinition,
    ToolLLMOptions,
    ToolOutputHandling,
    ToolPlanning,
    ToolProvider,
    ToolProviderInfo,
)
from austere.core.tools.contracts.result import ToolResult


class LocalToolProvider(ToolProvider):
    def __init__(self, *, provider_name: str = "local"):
        self._definitions: dict[str, ToolDefinition] = {}
        self._tools: dict[str, Callable[..., Any]] = {}
        self._previews: dict[str, Callable[..., ToolPreview]] = {}
        self._preflights: dict[str, Callable[..., ToolPreflight]] = {}
        self.provider_name = provider_name

    def register(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        func: Callable[..., Any],
        *,
        risk: RiskLevel = RiskLevel.SAFE,
        preview: Callable[..., ToolPreview] | None = None,
        preflight: Callable[..., ToolPreflight] | None = None,
        resolve_risk: Callable[[dict[str, Any]], RiskLevel | None] | None = None,
        resolver_only_args: frozenset[str] | None = None,
        category: ToolCategory | None = None,
        planning: ToolPlanning | None = None,
        output_handling: ToolOutputHandling | None = None,
        llm_options: ToolLLMOptions | None = None,
        provider_info: ToolProviderInfo | None = None,
        provider_metadata: dict[str, Any] | None = None,
    ) -> None:
        self._definitions[name] = ToolDefinition(
            name=name,
            description=description,
            schema=parameters,
            risk=risk,
            provider=self.provider_name,
            category=category,
            planning=planning or ToolPlanning(),
            output_handling=output_handling or ToolOutputHandling(),
            llm_options=llm_options or ToolLLMOptions(),
            provider_info=provider_info or ToolProviderInfo(),
            provider_metadata=dict(provider_metadata or {}),
            resolve_risk=resolve_risk,
            resolver_only_args=resolver_only_args or frozenset(),
        )
        self._tools[name] = func
        if preview is not None:
            self._previews[name] = preview
        if preflight is not None:
            self._preflights[name] = preflight

    def list(self) -> list[ToolDefinition]:
        return list(self._definitions.values())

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

    async def preview(self, name: str, arguments: dict[str, Any]) -> ToolPreview | None:
        func = self._previews.get(name)
        if func is None:
            return None
        # Preview reads the target file; offload like invoke so it never blocks
        # the event loop, and so a bad-arguments TypeError never aborts approval.
        try:
            return await asyncio.to_thread(func, **arguments)
        except Exception:
            return None

    async def preflight(self, name: str, arguments: dict[str, Any]) -> ToolPreflight | None:
        func = self._preflights.get(name)
        if func is None:
            return None
        try:
            return await asyncio.to_thread(func, **arguments)
        except Exception:
            return None
