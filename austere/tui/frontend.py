"""TerminalFrontend — Rich + prompt_toolkit implementation of `Frontend`.

Owns the per-session UI state that used to live in module-level globals:
- `PromptSession` (previously `tui.prompt._session`)
- Status fields shown in the bottom toolbar (previously `tui.state.UI_STATUS_V2`)
- Approval-mode toggle, which mutates the shared `PolicySet.auto_approve`

The Rich `Console` and `DisplayManager` remain TUI-internal singletons because
Rich requires a single Live owner per console; that limit is unrelated to the
app/tui decoupling and stays out of the protocol.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from rich.panel import Panel
from rich.text import Text

from austere.app.views import MessagesView, ReplayView, RunsView, StatsView, SummaryView, ToolsView
from austere.core.runtime.event import Event
from austere.core.tools.approval import ToolApprovalResult
from austere.core.tools.invocation import ToolInvocation
from austere.core.tools.policy import PolicySet
from austere.tui import renderer as static_renderer
from austere.tui.console import get_console
from austere.tui.display import get_display, reset_display
from austere.tui.events import on_event_v2
from austere.tui.layout import section_rule
from austere.tui.prompt import PROMPT_STYLE, V2CommandCompleter, _build_select_app
from austere.tui.theme import GLYPHS
from austere.tui.tool_renderers import ToolRenderContext, get_renderer

_DEFAULT_STATUS: dict[str, object] = {
    "mode": "react-v2",
    "provider": "",
    "model": "",
    "mcp": False,
}


class TerminalFrontend:
    """Concrete `Frontend` implementation for the local terminal REPL."""

    def __init__(self, policy: PolicySet):
        self.policy = policy
        self._status: dict[str, object] = dict(_DEFAULT_STATUS)
        self._session: PromptSession | None = None

    # ── EventSink ──────────────────────────────────────────────────────────

    def on_event(self, event: Event) -> None:
        on_event_v2(event)

    def reset_event_stream(self) -> None:
        reset_display()

    def flush_display(self) -> None:
        get_display().reset()

    # ── PromptIO ───────────────────────────────────────────────────────────

    async def read_prompt(self, label: str = "") -> str:
        if not sys.stdin.isatty():
            prefix = f"{GLYPHS['prompt_prefix']} {label} " if label else f"{GLYPHS['prompt_prefix']} "
            return await asyncio.to_thread(input, prefix)

        console = get_console()
        console.print(section_rule())

        session = self._get_session()
        prompt_text: list[tuple[str, str]] = [("class:prompt", f"{GLYPHS['prompt_prefix']} ")]
        if label:
            prompt_text.append(("class:muted", f"{label} "))

        try:
            return await session.prompt_async(prompt_text)
        finally:
            console.print(section_rule())

    # ── ApprovalUI ─────────────────────────────────────────────────────────

    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult:
        # auto-approve is handled upstream by ToolExecutor reading policy.auto_approve;
        # if we got here, the user must explicitly decide.
        get_display().hide()

        ctx = ToolRenderContext(name=invocation.tool_name, arguments=invocation.arguments)
        renderer = get_renderer(invocation.tool_name)
        detail = renderer.render_approval_detail(ctx)

        title = Text()
        title.append("approval required", style="approval.title")
        title.append("  ·  ", style="muted")
        title.append(invocation.tool_name, style="approval.title")
        suffix = renderer.approval_title_suffix(ctx)
        if suffix:
            title.append("  ·  ", style="muted")
            title.append(suffix, style="approval.title")

        panel = Panel(
            detail,
            title=title,
            title_align="left",
            border_style="approval.border",
            padding=(1, 3),
        )
        console = get_console()
        console.print()
        console.print(panel)
        console.print()

        choice = await self._select_prompt(
            "select an action",
            [
                ("approve", "approve · execute the tool"),
                ("deny", "deny · cancel this call"),
                ("feedback", "deny + feedback · let the agent retry"),
            ],
        )

        if choice == "approve":
            return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)
        if choice == "feedback":
            try:
                feedback = (await self.read_prompt("feedback ")).strip()
            except (EOFError, KeyboardInterrupt):
                feedback = ""
            return ToolApprovalResult(
                approved=False,
                feedback=feedback,
                continue_batch=False,
                continue_graph=True,
            )
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    # ── Screens ────────────────────────────────────────────────────────────

    def print_banner(self, agent_type: str, provider: str, model: str, *, mcp: bool = False) -> None:
        static_renderer.print_banner(agent_type, provider, model, mcp=mcp)

    def print_help(self) -> None:
        static_renderer.print_help()

    def print_messages(self, view: MessagesView) -> None:
        static_renderer.print_messages(view)

    def print_stats(self, view: StatsView) -> None:
        static_renderer.print_stats(view)

    def print_tools(self, view: ToolsView) -> None:
        static_renderer.print_tools(view)

    def print_runs(self, view: RunsView) -> None:
        static_renderer.print_runs(view)

    def print_summary(self, view: SummaryView) -> None:
        static_renderer.print_summary(view)

    def print_run_replay(self, view: ReplayView) -> None:
        static_renderer.print_run_replay(view)

    def print_info(self, message: str) -> None:
        static_renderer.print_info(message)

    def print_error(self, message: str) -> None:
        static_renderer.print_error(message)

    def print_blank(self) -> None:
        static_renderer.print_blank()

    # ── StatusBar ──────────────────────────────────────────────────────────

    def set_status(self, **kwargs: Any) -> None:
        self._status.update(kwargs)

    def is_approval_auto(self) -> bool:
        return self.policy.auto_approve

    def toggle_approval_auto(self) -> bool:
        self.policy.auto_approve = not self.policy.auto_approve
        return self.policy.auto_approve

    # ── internals ──────────────────────────────────────────────────────────

    def _get_session(self) -> PromptSession:
        if self._session is None:
            self._session = PromptSession(
                completer=V2CommandCompleter(),
                history=InMemoryHistory(),
                auto_suggest=AutoSuggestFromHistory(),
                complete_while_typing=True,
                style=PROMPT_STYLE,
                bottom_toolbar=self._bottom_toolbar,
                key_bindings=self._read_prompt_keys(),
            )
        return self._session

    def _bottom_toolbar(self):
        approval = "auto" if self.policy.auto_approve else "manual"
        sep = ("class:toolbar.sep", "  ·  ")
        return [
            ("class:toolbar.key", "mode "),
            ("class:toolbar.value", str(self._status.get("mode", "react-v2"))),
            sep,
            ("class:toolbar.key", "provider "),
            ("class:toolbar.value", str(self._status.get("provider", ""))),
            sep,
            ("class:toolbar.key", "approval "),
            ("class:toolbar.value", approval),
            sep,
            ("class:toolbar.hint", "Shift+Tab to toggle"),
        ]

    def _read_prompt_keys(self) -> KeyBindings:
        kb = KeyBindings()

        @kb.add("s-tab")
        def _toggle(event):
            self.toggle_approval_auto()
            event.app.invalidate()

        return kb

    async def _select_prompt(
        self,
        title: str,
        choices: list[tuple[str, str]],
        default_index: int = 0,
    ) -> str | None:
        if not choices:
            raise ValueError("_select_prompt requires at least one choice")

        if not sys.stdin.isatty():
            return await self._select_fallback(title, choices)

        app = _build_select_app(
            title,
            choices,
            default_index,
            on_toggle_auto=self.toggle_approval_auto,
        )
        return await app.run_async()

    async def _select_fallback(self, title: str, choices: list[tuple[str, str]]) -> str | None:
        labels = " ".join(f"[{value[0]}]{label}" for value, label in choices)
        valid = {value for value, _ in choices}
        shortcuts = {value[0]: value for value, _ in choices if value}

        while True:
            try:
                answer = (await self.read_prompt(f"{title} {labels}")).strip().lower()
            except (EOFError, KeyboardInterrupt):
                return None
            if not answer:
                continue
            if answer in valid:
                return answer
            if answer in shortcuts:
                return shortcuts[answer]
