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


# The denial reason is the only signal the model ever sees about why the
# call failed, so it must both explain the auto-denial and talk the model
# out of retrying. Kept as a constant so tests pin the exact text.
HEADLESS_AUTO_DENY_REASON = (
    "this run has no approval channel, so any call requiring approval is "
    "denied automatically and retrying it will never succeed — continue "
    "with the resources already available to you"
)


class DenyContinueUserInteractionPort(DenyUserInteractionPort):
    """Headless deny port that keeps the graph alive after a denial.

    For unattended runs with their own budget bounds (e.g. exploration
    sub-runs), a denial must flow back to the model as an observation it
    can adjust to — ending the whole run over one out-of-scope attempt
    turns a recoverable detour into a total loss. The user-question path
    stays the fail-safe deny: there is still no human to answer.
    """

    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult:
        return ToolApprovalResult(
            approved=False,
            reason=HEADLESS_AUTO_DENY_REASON,
            continue_batch=True,
            continue_graph=True,
        )


DENY_USER_INTERACTION_PORT = DenyUserInteractionPort()
DENY_CONTINUE_USER_INTERACTION_PORT = DenyContinueUserInteractionPort()
