"""Application-registered tools for the public SDK.

A HostTool is a tool the embedding application implements itself: the SDK
registers its schema with the model and routes each call to the handler.
Calls go through the ordinary tool flow (policy, approval, journal, result
preparation), so a host tool is approved and audited exactly like a
first-party or MCP tool. The handler receives the ids of the call so a host
can correlate its own request with the tool.started/completed events.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal

from austere.api.errors import AustereConfigurationError
from austere.core.tools.contracts import RiskLevel, ToolCategory, ToolDefinition, ToolProviderInfo, ToolResult
from austere.core.tools.flow import get_tool_execution_context

logger = logging.getLogger(__name__)

HOST_TOOL_PROVIDER = "host"
# user_input is the question protocol's own level, never a declared risk.
HOST_TOOL_RISKS: frozenset[RiskLevel] = frozenset(RiskLevel) - {RiskLevel.USER_INPUT}
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class HostToolCall:
    """One call of a host tool, as handed to its handler."""

    tool_name: str
    arguments: dict[str, Any]
    run_id: str = ""
    step_id: str = ""
    tool_call_id: str = ""
    invocation_id: str = ""


@dataclass(frozen=True)
class HostToolResult:
    """What a handler returns; ``timeout`` means the outcome is unknown."""

    status: Literal["ok", "error", "timeout"] = "ok"
    text: str = ""
    data: Any = None
    error: str | None = None


HostToolHandler = Callable[[HostToolCall], Awaitable[HostToolResult | str]]


@dataclass(frozen=True)
class HostTool:
    """A tool the application implements; ``risk`` drives policy and approval."""

    name: str
    description: str
    schema: Mapping[str, Any]
    risk: RiskLevel
    handler: HostToolHandler

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _TOOL_NAME.match(self.name):
            raise AustereConfigurationError(
                f"host tool name {self.name!r} must match {_TOOL_NAME.pattern} (letters, digits, '_' and '-')"
            )
        if not isinstance(self.description, str) or not self.description.strip():
            raise AustereConfigurationError(f"host tool '{self.name}' needs a non-empty description")
        if not isinstance(self.schema, Mapping) or self.schema.get("type") != "object":
            raise AustereConfigurationError(f"host tool '{self.name}' schema must be a JSON Schema of type 'object'")
        try:
            risk = RiskLevel(self.risk)
        except ValueError as exc:
            raise AustereConfigurationError(f"host tool '{self.name}' has unknown risk {self.risk!r}") from exc
        if risk not in HOST_TOOL_RISKS:
            allowed = ", ".join(sorted(level.value for level in HOST_TOOL_RISKS))
            raise AustereConfigurationError(f"host tool '{self.name}' risk must be one of: {allowed}")
        object.__setattr__(self, "risk", risk)
        if not callable(self.handler):
            raise AustereConfigurationError(f"host tool '{self.name}' handler must be an async callable")


class HostToolProvider:
    """Core ToolProvider over a list of HostTools (SDK-internal)."""

    def __init__(self, tools: Sequence[HostTool]) -> None:
        self._tools: dict[str, HostTool] = {}
        for tool in tools:
            if not isinstance(tool, HostTool):
                raise AustereConfigurationError(f"tools must contain HostTool instances, got {type(tool).__name__}")
            if tool.name in self._tools:
                raise AustereConfigurationError(f"duplicate host tool name '{tool.name}'")
            self._tools[tool.name] = tool

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    def list(self) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name=tool.name,
                description=tool.description,
                schema=dict(tool.schema),
                risk=tool.risk,
                provider=HOST_TOOL_PROVIDER,
                category=ToolCategory.HOST,
                provider_info=ToolProviderInfo(source=HOST_TOOL_PROVIDER),
            )
            for tool in self._tools.values()
        ]

    async def invoke(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(status="error", text=f"unknown host tool '{name}'", error="unknown_tool")
        context = get_tool_execution_context()
        call = HostToolCall(
            tool_name=name,
            # Deep copy: the handler may mutate nested values, and the original dict
            # is the invocation record that history, events and the journal share.
            arguments=deepcopy(arguments),
            run_id=context.run_id if context is not None else "",
            step_id=context.step_id if context is not None else "",
            tool_call_id=context.tool_call_id if context is not None else "",
            invocation_id=context.invocation_id if context is not None else "",
        )
        try:
            reply = await tool.handler(call)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("host tool %r raised", name, exc_info=True)
            return ToolResult(
                status="error",
                text=f"host tool '{name}' failed: {exc}",
                error=f"{type(exc).__name__}: {exc}",
            )
        return _tool_result(name, reply)


def _tool_result(name: str, reply: object) -> ToolResult:
    if isinstance(reply, str):
        return ToolResult(status="ok", text=reply)
    if isinstance(reply, HostToolResult):
        if reply.status not in {"ok", "error", "timeout"}:
            return ToolResult(
                status="error",
                text=f"host tool '{name}' returned an invalid status {reply.status!r}",
                error="invalid_result",
            )
        return ToolResult(status=reply.status, text=reply.text, data=reply.data, error=reply.error)
    return ToolResult(
        status="error",
        text=f"host tool '{name}' returned {type(reply).__name__}; expected HostToolResult or str",
        error="invalid_result",
    )
