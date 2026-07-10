"""Platform-neutral user interaction ports.

These protocols cover only runtime/tool decisions that require a user response.
They deliberately exclude prompt input, slash-command rendering, and terminal
status concerns. Plan review is not a separate port: the plan is reviewed as
the ``exit_plan_mode`` tool approval, which flows through ToolApprovalPort.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.implementations.user_question import AskUserQuestionResult


@runtime_checkable
class ToolApprovalPort(Protocol):
    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult: ...


@runtime_checkable
class UserQuestionPort(Protocol):
    async def request_user_questions(self, invocation: ToolInvocation) -> AskUserQuestionResult: ...


class UserInteractionPort(ToolApprovalPort, UserQuestionPort, Protocol):
    """Full user-decision boundary used by graph runners."""


class DenyUserInteractionPort:
    """Fail-safe interaction port for headless usage."""

    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult:
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    async def request_user_questions(self, invocation: ToolInvocation) -> AskUserQuestionResult:
        return AskUserQuestionResult(
            answered=False,
            feedback="user question UI unavailable",
            continue_graph=False,
        )


DENY_USER_INTERACTION_PORT = DenyUserInteractionPort()
