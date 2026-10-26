"""Host-declared tools: ``session.open`` declarations become SDK HostTools.

The dispatcher has already checked each declaration's shape against
``protocol.HostToolDeclaration``; this module applies the semantic rules
(name pattern, object schema, allowed risk, positive timeout, unique names)
and binds every tool to the interaction bridge, which runs the call as a
``host_tool`` interaction.
"""

from __future__ import annotations

from typing import Any

from austere.api import AustereConfigurationError, HostTool, HostToolCall, HostToolResult, RiskLevel
from austere.host.dispatch import RpcError
from austere.host.interactions import InteractionBridge


def build_host_tools(declarations: list[dict[str, Any]] | None, bridge: InteractionBridge) -> list[HostTool]:
    problems: list[str] = []
    tools: list[HostTool] = []
    seen: set[str] = set()
    for index, declaration in enumerate(declarations or ()):
        where = f"params.host_tools[{index}]"
        timeout = declaration.get("timeout_seconds")
        if timeout is not None and not timeout > 0:
            problems.append(f"{where}.timeout_seconds: must be a positive number of seconds")
        name = declaration["name"]
        if name in seen:
            problems.append(f"{where}.name: duplicate host tool name {name!r}")
        seen.add(name)
        try:
            tools.append(
                HostTool(
                    name=name,
                    description=declaration["description"],
                    schema=declaration["schema"],
                    risk=RiskLevel(declaration["risk"]),
                    handler=_bound_handler(bridge, timeout),
                )
            )
        except AustereConfigurationError as exc:
            problems.append(f"{where}: {exc}")
    if problems:
        raise RpcError("invalid_params", "; ".join(problems), errors=problems)
    return tools


def _bound_handler(bridge: InteractionBridge, timeout: float | None):
    async def handler(call: HostToolCall) -> HostToolResult:
        return await bridge.call_tool(call, timeout)

    return handler
