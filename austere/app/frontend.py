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

from typing import Any, Protocol, runtime_checkable

from austere.core.runtime.event import Event
from austere.core.tools.approval import ToolApprovalResult
from austere.core.tools.invocation import ToolInvocation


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
    async def read_prompt(self, label: str = "") -> str: ...


@runtime_checkable
class ApprovalUI(Protocol):
    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult: ...


@runtime_checkable
class Screens(Protocol):
    """Static REPL screens — banner, help, slash-command views.

    TODO: the `runtime: Any` / `memory: Any` arguments here let the terminal
    renderer reach into app-runtime internals (e.g. `runtime.executor.provider`,
    `runtime.list_saved_runs()`, `memory.items()`). That breaks the "app↔UI
    one contract" goal for non-terminal frontends. Headless callers are
    unaffected (NullFrontend no-ops these), so this is deferred until a second
    frontend (web/SDK) actually needs to consume the same views. Fix shape:
    define view-model dataclasses in `austere/app/views.py`, convert in the
    slash-command handlers, and retype these methods to take the view models.
    """

    def print_banner(self, agent_type: str, provider: str, model: str, *, mcp: bool = False) -> None: ...
    def print_help(self) -> None: ...
    def print_messages(self, memory: Any) -> None: ...
    def print_stats(self, runtime: Any) -> None: ...
    def print_tools(self, runtime: Any) -> None: ...
    def print_runs(self, runtime: Any) -> None: ...
    def print_summary(self, memory: Any) -> None: ...
    def print_run_replay(self, run_or_memory: Any) -> None: ...
    def print_info(self, message: str) -> None: ...
    def print_error(self, message: str) -> None: ...
    def print_blank(self) -> None: ...


@runtime_checkable
class StatusBar(Protocol):
    def set_status(self, **kwargs: Any) -> None: ...
    def is_approval_auto(self) -> bool: ...
    def toggle_approval_auto(self) -> bool: ...


class Frontend(EventSink, PromptIO, ApprovalUI, Screens, StatusBar, Protocol):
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

    async def read_prompt(self, label: str = "") -> str:
        return ""

    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult:
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    def print_banner(self, agent_type: str, provider: str, model: str, *, mcp: bool = False) -> None:
        return None

    def print_help(self) -> None:
        return None

    def print_messages(self, memory: Any) -> None:
        return None

    def print_stats(self, runtime: Any) -> None:
        return None

    def print_tools(self, runtime: Any) -> None:
        return None

    def print_runs(self, runtime: Any) -> None:
        return None

    def print_summary(self, memory: Any) -> None:
        return None

    def print_run_replay(self, run_or_memory: Any) -> None:
        return None

    def print_info(self, message: str) -> None:
        return None

    def print_error(self, message: str) -> None:
        return None

    def print_blank(self) -> None:
        return None

    def set_status(self, **kwargs: Any) -> None:
        return None

    def is_approval_auto(self) -> bool:
        return False

    def toggle_approval_auto(self) -> bool:
        return False


NULL_FRONTEND = NullFrontend()
