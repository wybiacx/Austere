"""TerminalFrontend — Rich + prompt_toolkit implementation of `Frontend`.

Owns the per-session UI state that used to live in module-level globals:
- `PromptSession` (previously `tui.prompt._session`)
- Status fields shown in the bottom toolbar (previously `tui.state.UI_STATUS_V2`)
- Approval-mode toggle, which mutates the shared `PolicySet.approval_mode`

The Rich `Console` and `DisplayManager` remain TUI-internal singletons because
Rich requires a single Live owner per console; that limit is unrelated to the
app/tui decoupling and stays out of the protocol.
"""

from __future__ import annotations

import asyncio
import inspect
import shutil
import sys
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import datetime
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input.defaults import create_input
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from rich import box
from rich.panel import Panel
from rich.text import Text

from austere.app.frontend import StopSignal
from austere.app.views import (
    CheckpointsView,
    MessagesView,
    ReplayView,
    RollbackScope,
    RunRow,
    RunsView,
    StatsView,
    SummaryView,
    ToolsView,
)
from austere.core.runtime.event import Event
from austere.core.runtime.plan import (
    PlanClarificationAction,
    PlanClarificationRequest,
    PlanClarificationResult,
    PlanReviewAction,
    PlanReviewRequest,
    PlanReviewResult,
)
from austere.core.tools.approval import ToolApprovalResult
from austere.core.tools.execution.bash_prefix_approval import (
    BASH_APPROVAL_CANCEL_REASON,
    derive_bash_approval_pattern,
)
from austere.core.tools.invocation import ToolInvocation
from austere.core.tools.policy import ApprovalMode, PolicySet
from austere.tui import renderer as static_renderer
from austere.tui.console import get_console, without_output_margin
from austere.tui.display import get_display
from austere.tui.events import (
    flush_event_stream_v2,
    on_event_v2,
    reset_event_stream_v2,
    suppress_next_update_file_result_diff,
)
from austere.tui.layout import section_rule
from austere.tui.markdown import CompactMarkdown
from austere.tui.prompt import PROMPT_STYLE, V2CommandCompleter, _build_select_app
from austere.tui.theme import GLYPHS
from austere.tui.tool_renderers import ToolRenderContext, get_renderer

try:
    import termios
    import tty
except ModuleNotFoundError:  # pragma: no cover - Windows compatibility
    termios = None
    tty = None

_DEFAULT_STATUS: dict[str, object] = {
    "mode": "react-v2",
    "model": "",
    "reasoning": "default",
    "mcp": False,
    "trust": False,
    "context_tokens": 0,
    "context_limit_tokens": 0,
    "context_overflow_tokens": 0,
}
_NO_VERTICAL_PANEL_BOX = box.Box("────\n    \n────\n    \n────\n────\n    \n────\n")
_CONTEXT_STATUS_RIGHT_PADDING = 4


def _prompt_continuation(width: int, line_number: int, is_soft_wrap: int) -> str:
    """Return whitespace matching the width of the primary prompt so continuation lines
    stay visually aligned with the first line."""
    return " " * width


class TerminalFrontend:
    """Concrete `Frontend` implementation for the local terminal REPL."""

    def __init__(self, policy: PolicySet, remember_bash_prefix_callback=None):
        self.policy = policy
        self.remember_bash_prefix_callback = remember_bash_prefix_callback
        self._status: dict[str, object] = dict(_DEFAULT_STATUS)
        self._session: PromptSession | None = None
        self._input_owner_depth = 0
        self._stop_reader_depth = 0
        self._input_owner_condition: asyncio.Condition | None = None

    # ── EventSink ──────────────────────────────────────────────────────────

    def on_event(self, event: Event) -> None:
        on_event_v2(event)

    def reset_event_stream(self) -> None:
        reset_event_stream_v2()

    def flush_display(self) -> None:
        flush_event_stream_v2()

    # ── PromptIO ───────────────────────────────────────────────────────────

    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str:
        if not sys.stdin.isatty():
            prefix = f"{GLYPHS['prompt_prefix']} {label} " if label else f"{GLYPHS['prompt_prefix']} "
            return await asyncio.to_thread(input, prefix)

        console = get_console()
        with without_output_margin(console):
            console.print(section_rule())

        session = self._get_session()
        prompt_text: list[tuple[str, str]] = [("class:prompt", f"{GLYPHS['prompt_prefix']} ")]
        if label:
            prompt_text.append(("class:muted", f"{label} "))

        async with self._own_terminal_input():
            try:
                return await session.prompt_async(
                    prompt_text,
                    key_bindings=self._read_prompt_keys(allow_rollback_shortcut=allow_rollback_shortcut),
                    prompt_continuation=_prompt_continuation,
                )
            finally:
                with without_output_margin(console):
                    console.print(section_rule())

    async def wait_for_stop_signal(self) -> StopSignal:
        if not sys.stdin.isatty():
            await asyncio.Future()

        while True:
            await self._wait_until_terminal_input_free()
            loop = asyncio.get_running_loop()
            stopped = loop.create_future()
            input_owned = asyncio.create_task(self._wait_until_terminal_input_owned())
            input_obj = create_input()

            def _on_input_ready(input_obj=input_obj, stopped=stopped) -> None:
                for key_press in input_obj.read_keys():
                    if key_press.key == Keys.Escape or key_press.data == "\x1b":
                        if not stopped.done():
                            stopped.set_result(StopSignal(reason="user pressed Esc to stop the current turn"))
                        return

            try:
                async with self._own_stop_reader():
                    with _cbreak_mode_preserve_sig(input_obj.fileno()), input_obj.attach(_on_input_ready):
                        done, _pending = await asyncio.wait(
                            {stopped, input_owned},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if stopped in done:
                            return stopped.result()
            finally:
                input_obj.close()
                if not input_owned.done():
                    input_owned.cancel()
                    with suppress(asyncio.CancelledError):
                        await input_owned

    async def request_run_selection(self, view: RunsView) -> str | None:
        get_display().hide()
        choices = [(run.run_id, _run_selection_label(run)) for run in view.runs]
        if not choices:
            return None
        return await self._select_prompt(
            "select run to resume",
            choices,
            default_index=0,
            allow_approval_mode_cycle=False,
        )

    async def request_checkpoint_selection(self, view: CheckpointsView) -> str | None:
        get_display().hide()
        choices = [(str(index), checkpoint.label) for index, checkpoint in enumerate(view.checkpoints, start=1)]
        if not choices:
            return None
        selected = await self._select_prompt(
            "select rollback point",
            choices,
            default_index=0,
            allow_approval_mode_cycle=False,
        )
        if selected is None:
            return None
        try:
            return view.checkpoints[int(selected) - 1].checkpoint_id
        except (ValueError, IndexError):
            return None

    async def request_rollback_scope(self) -> RollbackScope | None:
        get_display().hide()
        selected = await self._select_prompt(
            "select rollback scope",
            [
                ("1", "conversation only · keep workspace files"),
                ("2", "conversation + files · restore tracked file changes"),
                ("3", "cancel"),
            ],
            default_index=0,
            allow_approval_mode_cycle=False,
        )
        if selected == "1":
            return "conversation"
        if selected == "2":
            return "all"
        return None

    # ── ApprovalUI ─────────────────────────────────────────────────────────

    async def request_tool_approval(self, invocation: ToolInvocation) -> ToolApprovalResult:
        # Auto-approval is handled upstream by ToolExecutor reading the shared
        # policy. If we got here, the current mode does not cover this call.
        get_display().hide()

        ctx = ToolRenderContext(
            name=invocation.tool_name,
            arguments=invocation.arguments,
            preview=invocation.preview,
        )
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
            box=_NO_VERTICAL_PANEL_BOX,
            border_style="approval.border",
            padding=(0, 1),
        )
        console = get_console()
        console.print()
        console.print(panel)
        console.print()

        if _is_bash_approval_invocation(invocation):
            choice = await self._request_bash_approval_choice(invocation)
        else:
            choice = await self._select_prompt(
                "select an action",
                [
                    ("approve", "approve · execute the tool"),
                    ("deny", "deny · cancel this call"),
                    ("feedback", "deny + feedback · let the agent retry"),
                ],
                approval_mode_callback=lambda: self._cycle_approval_mode_for_invocation(invocation),
            )

        if choice == "approve":
            suppress_next_update_file_result_diff(invocation.tool_name, invocation.arguments)
            return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)
        if choice == "cancel_to_human":
            return ToolApprovalResult(
                approved=False,
                reason=BASH_APPROVAL_CANCEL_REASON,
                continue_batch=False,
                continue_graph=True,
            )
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

    async def _request_bash_approval_choice(self, invocation: ToolInvocation) -> str:
        choices = [("approve", "accept · execute once")]
        if self.remember_bash_prefix_callback is not None:
            try:
                pattern = derive_bash_approval_pattern(invocation.arguments)
                label = _format_bash_approval_prefix_label(pattern)
                choices.append(("remember", f"remember · allow future `{label}` commands"))
            except ValueError:
                pass
        choices.append(("cancel_to_human", "cancel · return to user"))

        while True:
            choice = await self._select_prompt(
                "select an action",
                choices,
                approval_mode_callback=lambda: self._cycle_approval_mode_for_invocation(invocation),
            )
            if choice != "remember":
                return choice or "cancel_to_human"
            try:
                saved = self.remember_bash_prefix_callback(invocation)
                if inspect.isawaitable(saved):
                    saved = await saved
            except Exception as exc:
                self.print_error(str(exc))
                continue
            self.print_info(f"remembered bash approval prefix: {_format_bash_approval_prefix_label(str(saved))}")
            self.print_blank()
            return "approve"

    async def request_plan_clarification(self, request: PlanClarificationRequest) -> PlanClarificationResult:
        get_display().hide()

        title = Text()
        title.append("plan clarify", style="approval.title")
        title.append("  ·  ", style="muted")
        title.append(f"round {request.round}", style="approval.title")

        lines: list[str] = []
        for index, question in enumerate(request.questions, start=1):
            lines.append(f"{index}. **{question.question}**")
            if question.why:
                lines.append(f"   - {question.why}")
        panel = Panel(
            CompactMarkdown("\n".join(lines) or "(no clarification questions)"),
            title=title,
            title_align="left",
            box=_NO_VERTICAL_PANEL_BOX,
            border_style="approval.border",
            padding=(0, 1),
        )
        console = get_console()
        console.print()
        console.print(panel)
        console.print()

        try:
            answer = (await self.read_prompt("clarify")).strip()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if not answer:
            return PlanClarificationResult(
                action=PlanClarificationAction.DEFER,
                feedback="plan clarification deferred",
            )
        return PlanClarificationResult(action=PlanClarificationAction.ANSWER, answer=answer)

    async def request_plan_review(self, request: PlanReviewRequest) -> PlanReviewResult:
        get_display().hide()

        title = Text()
        title.append("plan review", style="approval.title")
        title.append("  ·  ", style="muted")
        title.append(f"v{request.version}", style="approval.title")

        panel = Panel(
            CompactMarkdown(request.plan_text or "(empty plan)"),
            title=title,
            title_align="left",
            box=_NO_VERTICAL_PANEL_BOX,
            border_style="approval.border",
            padding=(0, 1),
        )
        console = get_console()
        console.print()
        console.print(panel)
        console.print()

        choice = await self._select_prompt(
            "review plan",
            [
                ("approve", "approve · execute the approved plan"),
                ("reject", "reject with feedback · revise the plan"),
                ("chat", "chat with planner · ask or clarify"),
            ],
            allow_approval_mode_cycle=False,
        )

        if choice == "approve":
            return PlanReviewResult(action=PlanReviewAction.APPROVE)
        if choice in {"reject", "chat"}:
            label = "feedback " if choice == "reject" else "planner chat "
            try:
                feedback = (await self.read_prompt(label)).strip()
            except (EOFError, KeyboardInterrupt):
                feedback = ""
            return PlanReviewResult(action=choice, feedback=feedback)
        return PlanReviewResult(action=PlanReviewAction.DEFER, feedback="plan review deferred")

    # ── Screens ────────────────────────────────────────────────────────────

    def print_banner(self, provider: str, model: str, *, mcp: bool = False, reasoning: str = "default") -> None:
        static_renderer.print_banner(provider, model, mcp=mcp, reasoning=reasoning)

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

    def approval_mode_label(self) -> str:
        return _approval_mode_label(self.policy.approval_mode)

    def cycle_approval_mode(self) -> str:
        modes = (ApprovalMode.MANUAL, ApprovalMode.FS_AUTO, ApprovalMode.AUTO)
        index = modes.index(self.policy.approval_mode)
        self.policy.approval_mode = modes[(index + 1) % len(modes)]
        return self.approval_mode_label()

    def _cycle_approval_mode_for_invocation(self, invocation: ToolInvocation) -> bool:
        self.cycle_approval_mode()
        return self.policy.should_auto_approve(invocation)

    def _cycle_approval_mode_for_menu(self) -> bool:
        self.cycle_approval_mode()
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
            )
        return self._session

    def _bottom_toolbar(self):
        approval = self.approval_mode_label()
        sep = ("class:toolbar.sep", "  ·  ")
        toolbar: list[tuple[str, str]] = [
            ("class:toolbar.key", "model "),
            ("class:toolbar.value", str(self._status.get("model", ""))),
            ("class:toolbar.sep", " "),
            ("class:toolbar.value", str(self._status.get("reasoning", "default"))),
            sep,
            ("class:toolbar.key", "approval "),
            ("class:toolbar.value", approval),
        ]
        # Trust mode relaxes the bash/shell blocklist to the hard red line only;
        # show the resolved state persistently so approvals have the right context.
        trust_label = "trust" if self._status.get("trust") else "non-trust"
        toolbar += [sep, ("class:toolbar.trust", trust_label)]
        context = _context_status_fragments(
            self._status.get("context_tokens"),
            self._status.get("context_limit_tokens"),
            self._status.get("context_overflow_tokens"),
        )
        if context:
            width = shutil.get_terminal_size((80, 24)).columns
            used = sum(len(fragment) for _style, fragment in toolbar) + sum(
                len(fragment) for _style, fragment in context
            )
            target_width = max(0, width - _CONTEXT_STATUS_RIGHT_PADDING)
            toolbar += [
                ("", " " * max(2, target_width - used)),
                *context,
            ]
        return toolbar

    def _read_prompt_keys(self, *, allow_rollback_shortcut: bool = False) -> KeyBindings:
        kb = KeyBindings()

        @kb.add("s-tab")
        def _toggle(event):
            self.cycle_approval_mode()
            event.app.invalidate()

        @kb.add("c-l")
        def _clear_input(event):
            event.current_buffer.reset()
            event.app.invalidate()

        @kb.add("c-j")
        def _insert_newline(event):
            event.current_buffer.insert_text("\n")

        if allow_rollback_shortcut:

            @kb.add("escape", "escape")
            def _rollback_shortcut(event):
                event.app.exit(result="/rollback")

        return kb

    async def _select_prompt(
        self,
        title: str,
        choices: list[tuple[str, str]],
        default_index: int = 0,
        *,
        allow_approval_mode_cycle: bool = True,
        approval_mode_callback=None,
    ) -> str | None:
        if not choices:
            raise ValueError("_select_prompt requires at least one choice")

        if not sys.stdin.isatty():
            return await self._select_fallback(title, choices)

        app = _build_select_app(
            title,
            choices,
            default_index,
            on_cycle_approval_mode=approval_mode_callback
            if approval_mode_callback is not None
            else self._cycle_approval_mode_for_menu
            if allow_approval_mode_cycle
            else None,
        )
        async with self._own_terminal_input():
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

    @asynccontextmanager
    async def _own_terminal_input(self):
        condition = self._terminal_input_condition()
        async with condition:
            self._input_owner_depth += 1
            condition.notify_all()
            while self._stop_reader_depth > 0:
                await condition.wait()
        try:
            yield
        finally:
            async with condition:
                self._input_owner_depth -= 1
                condition.notify_all()

    @asynccontextmanager
    async def _own_stop_reader(self):
        condition = self._terminal_input_condition()
        async with condition:
            while self._input_owner_depth > 0:
                await condition.wait()
            self._stop_reader_depth += 1
            condition.notify_all()
        try:
            yield
        finally:
            async with condition:
                self._stop_reader_depth -= 1
                condition.notify_all()

    async def _wait_until_terminal_input_free(self) -> None:
        condition = self._terminal_input_condition()
        async with condition:
            while self._input_owner_depth > 0:
                await condition.wait()

    async def _wait_until_terminal_input_owned(self) -> None:
        condition = self._terminal_input_condition()
        async with condition:
            while self._input_owner_depth == 0:
                await condition.wait()

    def _terminal_input_condition(self) -> asyncio.Condition:
        if self._input_owner_condition is None:
            self._input_owner_condition = asyncio.Condition()
        return self._input_owner_condition


def _approval_mode_label(mode: ApprovalMode) -> str:
    if mode == ApprovalMode.FS_AUTO:
        return "fs auto"
    return mode.value


def _is_bash_approval_invocation(invocation: ToolInvocation) -> bool:
    if invocation.tool_name not in {"bash", "shell"}:
        return False
    command = invocation.arguments.get("command")
    return isinstance(command, str) and bool(command.strip())


def _format_bash_approval_prefix_label(pattern: str) -> str:
    pattern = " ".join(pattern.strip().split())
    if pattern.endswith(" *"):
        return pattern[:-2].strip()
    return pattern


def _run_selection_label(run: RunRow) -> str:
    summary = f" · {run.summary[:70]}" if run.summary else ""
    return f"{run.run_id[:8]} · {_format_time(run.updated_at)}{summary}"


def _format_time(ts: float) -> str:
    if ts <= 0:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _context_status_fragments(
    context_tokens: object,
    context_limit_tokens: object,
    overflow_tokens: object = 0,
) -> list[tuple[str, str]]:
    used = _coerce_nonnegative_int(context_tokens)
    limit = _coerce_nonnegative_int(context_limit_tokens)
    overflow = _coerce_nonnegative_int(overflow_tokens)
    if limit <= 0:
        return []
    ratio = used / limit
    segments = 8
    filled = max(1, min(segments, int(ratio * segments + 0.999))) if used else 0
    level = _context_status_level(ratio, overflow)
    fragments = [
        ("class:toolbar.key", "ctx "),
        (f"class:toolbar.ctx.{level}", "▰" * filled),
        ("class:toolbar.ctx.empty", "▱" * (segments - filled)),
        ("class:toolbar.value", f" {min(999, round(ratio * 100))}%"),
    ]
    if overflow > 0 or ratio >= 1:
        fragments.append(("class:toolbar.ctx.danger", "!"))
    return fragments


def _context_status_level(ratio: float, overflow_tokens: int) -> str:
    if overflow_tokens > 0 or ratio >= 1:
        return "danger"
    if ratio >= 0.8:
        return "high"
    if ratio >= 0.5:
        return "mid"
    return "low"


def _coerce_nonnegative_int(value: object) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    return max(0, number)


@contextmanager
def _cbreak_mode_preserve_sig(fileno: int):
    if termios is None or tty is None:
        yield
        return

    try:
        attrs_before = termios.tcgetattr(fileno)
    except termios.error:
        yield
        return

    try:
        attrs = termios.tcgetattr(fileno)
        attrs[tty.LFLAG] &= ~(termios.ECHO | termios.ICANON | termios.IEXTEN)
        attrs[tty.IFLAG] &= ~(termios.IXON | termios.IXOFF | termios.ICRNL | termios.INLCR | termios.IGNCR)
        attrs[tty.CC][termios.VMIN] = 1
        termios.tcsetattr(fileno, termios.TCSANOW, attrs)
        yield
    finally:
        try:
            termios.tcsetattr(fileno, termios.TCSANOW, attrs_before)
        except termios.error:
            pass
