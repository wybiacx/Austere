"""Frontend protocols decoupling the app layer from any specific UI.

The app layer (runners, repl, cli) depends only on these structural Protocols.
Concrete implementations:

- `austere.tui.frontend.TerminalFrontend` — Rich + prompt_toolkit terminal UI
- `NullFrontend` (below) — silent no-op, suitable for headless SDK / batch use

The protocols are split by concern (events, prompt, approval, screens, status)
so a partial implementation (e.g. headless batch runner) can implement only
the surfaces it actually needs. `Frontend` is the structural union used at the
REPL boundary where every concern is in scope.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from austere.app.views import (
    CheckpointsView,
    MessagesView,
    ReplayView,
    RollbackScope,
    RunsView,
    StatsView,
    SummaryView,
    ToolsView,
)
from austere.core.runtime.event import Event
from austere.core.runtime.plan import (
    PlanClarificationRequest,
    PlanClarificationResult,
    PlanReviewRequest,
    PlanReviewResult,
)
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.implementations.user_question import AskUserQuestionResult


@dataclass(frozen=True)
class StopSignal:
    reason: str = "user requested to stop the current turn"


@runtime_checkable
class EventSink(Protocol):
    """Receives graph-level typed events and manages streaming display state."""

    def on_event(self, event: Event) -> None: ...

    def reset_event_stream(self) -> None:
        """Called at the start of a turn — clear any per-turn streaming state."""
        ...

    def flush_display(self) -> None:
        """Called at the end of a turn — commit any in-flight stream buffer."""
        ...


@runtime_checkable
class PromptIO(Protocol):
    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str: ...

    async def wait_for_stop_signal(self) -> StopSignal: ...


@runtime_checkable
class RunSelectionUI(Protocol):
    async def request_run_selection(self, view: RunsView) -> str | None: ...


@runtime_checkable
class RollbackUI(Protocol):
    async def request_checkpoint_selection(self, view: CheckpointsView) -> str | None: ...
    async def request_rollback_scope(self) -> RollbackScope | None: ...


@runtime_checkable
class ApprovalUI(Protocol):
    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult: ...


@runtime_checkable
class UserQuestionUI(Protocol):
    async def request_user_questions(self, invocation: ToolInvocation) -> AskUserQuestionResult: ...


@runtime_checkable
class PlanClarificationUI(Protocol):
    async def request_plan_clarification(self, request: PlanClarificationRequest) -> PlanClarificationResult: ...


@runtime_checkable
class PlanReviewUI(Protocol):
    async def request_plan_review(self, request: PlanReviewRequest) -> PlanReviewResult: ...


@runtime_checkable
class Screens(Protocol):
    """Static REPL screens. Slash-command views are typed view models from `austere.app.views`."""

    def print_banner(self, provider: str, model: str, *, mcp: bool = False, reasoning: str = "default") -> None: ...
    def print_help(self) -> None: ...
    def print_messages(self, view: MessagesView) -> None: ...
    def print_stats(self, view: StatsView) -> None: ...
    def print_tools(self, view: ToolsView) -> None: ...
    def print_runs(self, view: RunsView) -> None: ...
    def print_summary(self, view: SummaryView) -> None: ...
    def print_run_replay(self, view: ReplayView) -> None: ...
    def print_info(self, message: str) -> None: ...
    def print_error(self, message: str) -> None: ...
    def print_blank(self) -> None: ...


@runtime_checkable
class StatusBar(Protocol):
    def set_status(self, **kwargs: Any) -> None: ...
    def approval_mode_label(self) -> str: ...
    def cycle_approval_mode(self) -> str: ...


class Frontend(
    EventSink,
    PromptIO,
    RunSelectionUI,
    RollbackUI,
    ApprovalUI,
    UserQuestionUI,
    PlanClarificationUI,
    PlanReviewUI,
    Screens,
    StatusBar,
    Protocol,
):
    """Full frontend facade used by the REPL."""


class NullFrontend:
    """Silent no-op frontend.

    Default for `run_react_v2` / `resume_react_v2` so headless callers and tests
    can drive the graph without any terminal coupling. `request_tool_approval`
    is fail-safe: returns denied rather than auto-approving, so a misconfigured
    SDK embedder cannot accidentally run risky tools without explicit consent.
    """

    def on_event(self, event: Event) -> None:
        return None

    def reset_event_stream(self) -> None:
        return None

    def flush_display(self) -> None:
        return None

    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str:
        return ""

    async def wait_for_stop_signal(self) -> StopSignal:
        await _never()

    async def request_run_selection(self, view: RunsView) -> str | None:
        return None

    async def request_checkpoint_selection(self, view: CheckpointsView) -> str | None:
        return None

    async def request_rollback_scope(self) -> RollbackScope | None:
        return None

    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult:
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    async def request_user_questions(self, invocation: ToolInvocation) -> AskUserQuestionResult:
        return AskUserQuestionResult(
            answered=False,
            feedback="user question UI unavailable",
            continue_graph=False,
        )

    async def request_plan_clarification(self, request: PlanClarificationRequest) -> PlanClarificationResult:
        return PlanClarificationResult(action="defer", feedback="plan clarification unavailable")

    async def request_plan_review(self, request: PlanReviewRequest) -> PlanReviewResult:
        return PlanReviewResult(action="cancel", feedback="plan review unavailable")

    def print_banner(self, provider: str, model: str, *, mcp: bool = False, reasoning: str = "default") -> None:
        return None

    def print_help(self) -> None:
        return None

    def print_messages(self, view: MessagesView) -> None:
        return None

    def print_stats(self, view: StatsView) -> None:
        return None

    def print_tools(self, view: ToolsView) -> None:
        return None

    def print_runs(self, view: RunsView) -> None:
        return None

    def print_summary(self, view: SummaryView) -> None:
        return None

    def print_run_replay(self, view: ReplayView) -> None:
        return None

    def print_info(self, message: str) -> None:
        return None

    def print_error(self, message: str) -> None:
        return None

    def print_blank(self) -> None:
        return None

    def set_status(self, **kwargs: Any) -> None:
        return None

    def approval_mode_label(self) -> str:
        return "manual"

    def cycle_approval_mode(self) -> str:
        return self.approval_mode_label()


async def _never() -> None:
    import asyncio

    await asyncio.Future()


NULL_FRONTEND = NullFrontend()
