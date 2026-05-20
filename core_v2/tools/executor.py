from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
import inspect
import time

from core_v2.tools.invocation import ToolInvocation
from core_v2.tools.policy.set import Invocation, PolicyDecision, PolicySet
from core_v2.tools.providers.base import ToolProvider
from core_v2.tools.result import ToolResult

ApprovalCallback = Callable[[ToolInvocation], bool | Awaitable[bool]]


class ToolExecutor:
    def __init__(
        self,
        provider: ToolProvider,
        policy: PolicySet | None = None,
        approval_callback: ApprovalCallback | None = None,
    ):
        self.provider = provider
        self.policy = policy or PolicySet()
        self.approval_callback = approval_callback

    def schemas(self) -> list[dict[str, Any]]:
        return self.provider.schemas()

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        decision = self.policy.decide(
            Invocation(
                tool_name=invocation.tool_name,
                arguments=invocation.arguments,
                run_id=invocation.run_id,
                node_id=invocation.node_id,
                tool_call_id=invocation.tool_call_id,
                metadata=invocation.metadata,
            )
        )
        if decision == PolicyDecision.DENY:
            return ToolResult(status="denied", text=f"Tool '{invocation.tool_name}' denied by policy.")
        if decision == PolicyDecision.REQUIRE_APPROVAL:
            approved = await self._approve(invocation)
            if not approved:
                return ToolResult(status="denied", text=f"Tool '{invocation.tool_name}' denied by approval.")

        started = time.monotonic()
        try:
            result = await self.provider.invoke(invocation.tool_name, invocation.arguments)
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            return ToolResult(
                status="error",
                text=f"Error executing {invocation.tool_name}: {exc}",
                duration_ms=duration_ms,
            )
        if result.duration_ms == 0:
            result.duration_ms = int((time.monotonic() - started) * 1000)
        return result

    async def _approve(self, invocation: ToolInvocation) -> bool:
        if self.approval_callback is None:
            return False
        approved = self.approval_callback(invocation)
        if inspect.isawaitable(approved):
            approved = await approved
        return bool(approved)
