from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace

from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.preview import ToolPreflight
from austere.core.tools.contracts.provider import ToolProvider, preflight_provider, previewable_provider
from austere.core.tools.flow.policy import PolicySet

ApprovalResponse = bool | ToolApprovalResult
ApprovalCallback = Callable[[ToolInvocation], ApprovalResponse | Awaitable[ApprovalResponse]]
logger = logging.getLogger(__name__)


class ToolApprovalFlow:
    def __init__(
        self,
        provider: ToolProvider,
        policy: PolicySet,
        approval_callback: ApprovalCallback | None = None,
    ):
        self.provider = provider
        self.policy = policy
        self.approval_callback = approval_callback

    async def with_preview(self, invocation: ToolInvocation) -> ToolInvocation:
        previewable = previewable_provider(self.provider)
        if previewable is None:
            return invocation
        try:
            preview = await previewable.preview(invocation.tool_name, invocation.arguments)
        except Exception:
            logger.debug("Tool preview failed; continuing without preview", exc_info=True)
            return invocation
        if preview is None:
            return invocation
        return replace(invocation, preview=preview)

    async def preflight(self, invocation: ToolInvocation) -> ToolPreflight | None:
        preflightable = preflight_provider(self.provider)
        if preflightable is None:
            return None
        try:
            return await preflightable.preflight(invocation.tool_name, invocation.arguments)
        except Exception:
            logger.debug("Tool preflight failed; continuing without preflight", exc_info=True)
            return None

    async def approve(self, invocation: ToolInvocation) -> ToolApprovalResult:
        if self.policy.should_auto_approve(invocation):
            return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)
        if self.approval_callback is None:
            return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)
        approved = self.approval_callback(invocation)
        if inspect.isawaitable(approved):
            approved = await approved
        if isinstance(approved, ToolApprovalResult):
            return approved
        return ToolApprovalResult(
            approved=bool(approved),
            continue_batch=bool(approved),
            continue_graph=bool(approved),
        )
