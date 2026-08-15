"""TerminalAdapter — Rich + prompt_toolkit adapter for AgentSession.

Owns the per-session UI state that used to live in module-level globals:
- `PromptSession` (previously `tui.prompt._session`)
- Status fields shown in the bottom toolbar (previously `tui.state.UI_STATUS_V2`)
- Approval-mode display and shortcuts, routed through AgentSession when bound.

The Rich `Console`, the `DisplayManager` and the event stream's
`EventStreamState` remain TUI-internal singletons, each owned by its own module
behind an accessor: Rich requires a single Live owner per console, and the
stream's batches must survive across the handlers that read them. That limit is
unrelated to the app/tui decoupling and stays out of the app protocol.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.patch_stdout import patch_stdout

from austere.app.attachments import PromptSubmission
from austere.app.session import AgentSession, SessionStatus, StopSignal
from austere.app.views import (
    CheckpointsView,
    ContextStatusView,
    MessagesView,
    ReplayView,
    RollbackScope,
    RunRow,
    RunsView,
    ShellTaskRow,
    StatsView,
    SubagentPanelRow,
    SummaryView,
    TaskPanelRow,
    ToolsView,
)
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.policy import ApprovalMode, PolicySet, approval_mode_label
from austere.core.tools.implementations.tasks import TASK_TOOL_NAMES
from austere.core.tools.implementations.user_question import (
    AskUserQuestionResult,
    normalize_ask_user_question_arguments,
)
from austere.tui import messages
from austere.tui import screens as static_renderer
from austere.tui.approval import request_tool_approval
from austere.tui.controls import (
    PROMPT_STYLE,
    PanelNavState,
    ReplInputController,
    V2CommandCompleter,
    answer_text,
    build_question_wizard_app,
    build_select_app,
    create_input_history,
    question_wizard_view,
    run_question_wizard_fallback,
)
from austere.tui.display import get_display
from austere.tui.layout import (
    LABEL_SEP,
)
from austere.tui.live import (
    LiveRegionView,
    StatusRowView,
    chip_panel_rows,
    coerce_nonnegative_int,
    exec_region,
    status_row,
)
from austere.tui.stream import (
    flush_event_stream_v2,
    on_event_v2,
    print_run_replay,
    print_turn_finished,
    reset_event_stream_v2,
)
from austere.tui.theme import GLYPHS

# Live-region repaint cadence. The fast rate drives everything that animates
# between frames; the slow one only has to notice a background chip's count
# changing, which is why it applies exactly when no panel is open and no turn
# is running (see `_tick_interval`).
_LIVE_TICK_SECONDS = 0.15
_IDLE_CHIP_TICK_SECONDS = 1.0

_DEFAULT_STATUS: dict[str, object] = {
    "model": "",
    "reasoning": "default",
    "mcp": False,
    "context_tokens": 0,
    "context_limit_tokens": 0,
    "context_overflow_tokens": 0,
    "task_panel": (),
}


def _prompt_continuation(width: int, line_number: int, is_soft_wrap: int) -> str:
    """Return whitespace matching the width of the primary prompt so continuation lines
    stay visually aligned with the first line."""
    return " " * width


DisplayPathMapper = Callable[[str], str | None]


class TerminalAdapter:
    """Concrete terminal adapter for the local REPL."""

    def __init__(
        self,
        policy: PolicySet | None = None,
        remember_bash_prefix_callback=None,
        display_path_mapper: DisplayPathMapper | None = None,
    ):
        self.policy = policy
        self.session: AgentSession | None = None
        self.remember_bash_prefix_callback = remember_bash_prefix_callback
        self.display_path_mapper = display_path_mapper
        # Snapshot provider for the `subagent` background group, wired by cli.py
        # when the runtime has a registry (cli maps the registry rows into
        # ``SubagentPanelRow`` view models — the TUI never consumes core
        # registry types). Pulled fresh every render (the turn ticker keeps
        # elapsed moving); None = no panel.
        self.subagent_rows_provider: Callable[[], tuple[SubagentPanelRow, ...]] | None = None
        # Running background bash/shell tasks, wired by cli.py the same way from
        # a pure-peek registry snapshot — reading it can never consume output or
        # swallow the exit notification the model is still owed. One provider,
        # not one per consumer: the turn marker's count and the chip's rows are
        # the same fact, and two sources for it would drift.
        self.shell_rows_provider: Callable[[], tuple[ShellTaskRow, ...]] | None = None
        self._status: dict[str, object] = dict(_DEFAULT_STATUS)
        self._controller: ReplInputController | None = None
        # The spinner persists for a whole turn (not per node/mode) and times the
        # whole turn; a ticker repaints it while the turn runs.
        self._turn_active = False
        self._turn_started = 0.0
        self._turn_ticker: asyncio.Task[None] | None = None
        # In-flight fire-and-forget kill invocations; held so no task is ever
        # only weakly referenced by the loop (asyncio's documented GC hazard).
        self._kill_tasks: set[asyncio.Task[None]] = set()
        # None = completed normally; otherwise "canceled" / "stopped".
        self._turn_outcome: str | None = None
        # Whether the current turn actually ran a graph (vs a REPL command).
        self._turn_executed = False
        # 本 turn 收到的 TURN_FINISHED 事件 payload（duration_ms/outcome），
        # live 拦截后由 _end_turn 渲染；None 表示本 turn 没有事件（REPL 命令）。
        self._turn_finished_payload: dict[str, Any] | None = None

    # ── RunEventSink ───────────────────────────────────────────────────────

    def on_event(self, event: Event) -> None:
        if event.kind is EventKind.TURN_FINISHED:
            # live 时不经 on_event_v2 渲染：done 标记必须等 _end_turn（下次
            # prompt 读取、live region 拆除后）落 scrollback，且要带 pinned
            # task panel 的间距处理。回放路径绕过本方法直调 on_event_v2，
            # 由 _on_turn_finished 渲染——结构上保证不双打。
            self._turn_finished_payload = dict(event.payload)
            return
        self._maybe_update_task_panel(event)
        on_event_v2(event)

    def on_subagent_progress(self, event: Event) -> None:
        """SubagentTaskRegistry progress listener: nudge a repaint so an open
        `subagent` group tracks the latest action.

        Delivered OUTSIDE the run event stream (never through
        on_event/RunEventSink): progress keeps flowing while the main run
        pauses at HumanNode, and the chips live across turns. The group's
        content itself is pulled fresh from subagent_rows_provider at render
        time, so this handler only invalidates — and makes sure the repaint
        loop is up, since between two progress events (a subagent generating
        can be silent for tens of seconds) nothing else would repaint the
        group's clock and pulse while the prompt sits idle.
        """
        if self._controller is not None:
            self._controller.invalidate()
            self._ensure_live_ticker()

    def _maybe_update_task_panel(self, event: Event) -> None:
        """Live task panel: refresh from a task tool's roster as it completes."""
        if event.kind is not EventKind.TOOL_CALL_COMPLETED:
            return
        # Only the task tools own the panel: gate on the tool name so an unrelated
        # tool that happens to carry a "tasks" metadata key can't clobber it.
        if event.payload.get("name") not in TASK_TOOL_NAMES:
            return
        metadata = event.payload.get("provider_metadata")
        tasks = metadata.get("tasks") if isinstance(metadata, dict) else None
        if not isinstance(tasks, list):
            return
        self._status["task_panel"] = tuple(
            TaskPanelRow(
                id=str(task.get("id", "")),
                status=str(task.get("status", "")),
                subject=str(task.get("subject", "")),
            )
            for task in tasks
            if isinstance(task, dict)
        )
        if self._controller is not None:
            self._controller.invalidate()

    def reset_run_events(self) -> None:
        # Called only when a graph actually runs (not for /help, /messages, …).
        # Marks the current turn as a real execution so it gets a done indicator.
        self._turn_executed = True
        reset_event_stream_v2()

    def flush_run_events(self) -> None:
        flush_event_stream_v2()

    # ── PromptIO ───────────────────────────────────────────────────────────

    async def read_submission(self, *, allow_rollback_shortcut: bool = False) -> PromptSubmission:
        """Read the primary turn prompt with its bound attachments.

        The persistent input owner queues whole submissions (text + pasted
        attachments); every other path (non-tty, modal one-shot) degrades to a
        plain-text submission with no attachments.
        """
        if sys.stdin.isatty() and self._controller is not None and self._controller.running:
            # Awaiting input means the previous turn finished — stop its timer.
            self._end_turn()
            submission = await self._controller.next_submission()
            self._begin_turn()
            static_renderer.print_user_message(submission.text)
            return submission
        text = await self.read_prompt(allow_rollback_shortcut=allow_rollback_shortcut)
        return PromptSubmission(text=text)

    def prefill_input(self, text: str) -> None:
        """Put text into the persistent input box as an editable draft.

        Only the persistent input owner has a draft to fill; a modal one-shot
        prompt or a non-tty read has none, so this is a no-op there.
        """
        if self._controller is not None and self._controller.running:
            self._controller.set_draft(text)

    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False, hint: str = "") -> str:
        if not sys.stdin.isatty():
            prefix = f"{GLYPHS['prompt_prefix']} {label} " if label else f"{GLYPHS['prompt_prefix']} "
            return await asyncio.to_thread(input, prefix)

        # The primary turn prompt (no label) is served by the persistent input
        # owner so it stays visible during execution. Labeled sub-prompts
        # (feedback / clarify / your view) are modal one-shots.
        if not label and self._controller is not None and self._controller.running:
            return (await self.read_submission(allow_rollback_shortcut=allow_rollback_shortcut)).text

        async with self._modal():
            return await self._one_shot_prompt(label, allow_rollback_shortcut=allow_rollback_shortcut, hint=hint)

    async def _one_shot_prompt(self, label: str, *, allow_rollback_shortcut: bool, hint: str = "") -> str:
        # 一次性子输入（feedback / your view）统一走历史消息观感：
        # prompt_toolkit 回车后擦掉原始输入行，再以灰底回显落盘。
        session: PromptSession = PromptSession(
            completer=V2CommandCompleter(),
            history=create_input_history(),
            auto_suggest=AutoSuggestFromHistory(),
            complete_while_typing=True,
            style=PROMPT_STYLE,
            bottom_toolbar=self._bottom_toolbar,
            erase_when_done=True,
            # Shown only while the buffer is empty: discoverability for the
            # multi-line binding without costing any input real estate.
            placeholder=[("class:muted", hint)] if hint else None,
        )
        prompt_text: list[tuple[str, str]] = [("class:prompt", f"{GLYPHS['prompt_prefix']} ")]
        if label:
            prompt_text.append(("class:muted", f"{label} "))
        text = await session.prompt_async(
            prompt_text,
            key_bindings=self._read_prompt_keys(allow_rollback_shortcut=allow_rollback_shortcut),
            prompt_continuation=_prompt_continuation,
        )
        static_renderer.print_user_message(text, label=label)
        return text

    async def wait_for_stop_signal(self) -> StopSignal:
        if not sys.stdin.isatty() or self._controller is None:
            await asyncio.Future()

        controller = self._controller
        assert controller is not None
        # Do NOT clear before waiting: an Esc pressed between _begin_turn() and here
        # is a real stop request and must be honored. Stale (idle) Esc was already
        # cleared in _begin_turn(). Clear after consuming so it doesn't re-fire.
        await controller.stop_event.wait()
        controller.stop_event.clear()
        self._turn_outcome = "stopped"
        return StopSignal(reason="user pressed Esc to stop the current turn")

    @property
    def supports_background_wake(self) -> bool:
        # The wake race cancels a pending read_submission, which is only safe
        # against the persistent input controller (a non-tty to_thread(input)
        # read would leave a stuck reader thread behind).
        return self._controller is not None and self._controller.running

    def begin_wake_turn_display(self) -> None:
        # The wake bubble itself arrives through the event stream
        # (BACKGROUND_TASK_NOTIFIED, emitted by begin_wake_turn after the
        # notification lands in history). This hook only runs the real turn
        # boundary: clears stale idle Esc (which would otherwise insta-stop
        # the wake turn) and starts the ticker.
        self._begin_turn()

    def end_wake_turn_display(self) -> None:
        self._end_turn()

    async def select_run(self, view: RunsView) -> str | None:
        get_display().hide()
        choices = [(run.run_id, _run_selection_label(run)) for run in view.runs]
        if not choices:
            return None
        return await self._select_prompt(
            messages.text("adapter.select.run.title"),
            choices,
            default_index=0,
            allow_approval_mode_cycle=False,
            page_size=5,
        )

    async def select_checkpoint(self, view: CheckpointsView) -> str | None:
        get_display().hide()
        choices = [(str(index), checkpoint.label) for index, checkpoint in enumerate(view.checkpoints, start=1)]
        if not choices:
            return None
        selected = await self._select_prompt(
            messages.text("adapter.select.checkpoint.title"),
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

    async def select_rollback_scope(self) -> RollbackScope | None:
        get_display().hide()
        selected = await self._select_prompt(
            messages.text("adapter.select.rollback.title"),
            [
                ("1", _rollback_scope_row("conversation")),
                ("2", _rollback_scope_row("files")),
                ("3", messages.text("adapter.select.rollback.cancel")),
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
        return await request_tool_approval(self, invocation)

    async def request_user_questions(self, invocation: ToolInvocation) -> AskUserQuestionResult:
        get_display().hide()

        raw = invocation.arguments.get("questions")
        if not isinstance(raw, list):
            return AskUserQuestionResult(answered=False, feedback="invalid question payload", continue_graph=False)
        questions = normalize_ask_user_question_arguments(invocation.arguments).get("questions")
        if not isinstance(questions, list) or not questions:
            return AskUserQuestionResult(answered=False, feedback="invalid question payload", continue_graph=False)

        specs: list[dict[str, object]] = []
        for question in questions:
            if not isinstance(question, dict):
                return AskUserQuestionResult(answered=False, feedback="invalid question payload", continue_graph=False)
            raw_options = question.get("options")
            options = [o for o in raw_options if isinstance(o, dict)] if isinstance(raw_options, list) else []
            if not options:
                return AskUserQuestionResult(answered=False, feedback="invalid question payload", continue_graph=False)
            multiple = str(question.get("mode") or "single") == "multiple"
            specs.append({"question": question, "options": options, "multiple": multiple})

        if sys.stdin.isatty():
            outcome = await self._run_question_wizard(specs)
        else:
            outcome = await run_question_wizard_fallback(specs, self.read_prompt)
        if outcome is None:
            return AskUserQuestionResult(answered=False, feedback="user question canceled", continue_graph=False)

        answers: dict[str, dict[str, object]] = {}
        for index, (spec, (selected_ids, custom)) in enumerate(zip(specs, outcome, strict=True), start=1):
            question = spec["question"]
            multiple = spec["multiple"]
            ids = list(selected_ids) if multiple else list(selected_ids[:1])
            answers[str(question.get("id") or f"q{index}")] = {
                "mode": "multiple" if multiple else "single",
                "selected": ids,
                "custom": custom,
                "text": answer_text(spec["options"], ids, custom),
            }
        return AskUserQuestionResult(answered=True, answers=answers, continue_graph=True)

    async def _run_question_wizard(self, specs: list[dict[str, object]]) -> list[tuple[list[str], str]] | None:
        """Drive every question in one live wizard; nothing reaches scrollback."""
        app = build_question_wizard_app(question_wizard_view(specs))
        async with self._modal():
            return await app.run_async()

    def _switch_approval_mode_to_auto_edits(self) -> None:
        if self.session is not None:
            self.session.set_approval_mode(ApprovalMode.AUTO_EDITS)
        elif self.policy is not None:
            self.policy.approval_mode = ApprovalMode.AUTO_EDITS
        self.print_info(messages.text("adapter.approval_mode", mode=self.approval_mode_label()))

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
        print_run_replay(view)

    def print_info(self, message: str) -> None:
        static_renderer.print_info(message)

    def print_error(self, message: str) -> None:
        static_renderer.print_error(message)

    def print_blank(self) -> None:
        static_renderer.print_blank()

    def _notify_paste(self, message: str, error: bool) -> None:
        # Paste feedback from the input controller: lands in the scrollback
        # above the input box (patch_stdout keeps the prompt intact).
        if error:
            static_renderer.print_error(message)
        else:
            static_renderer.print_info(message)

    # ── status ─────────────────────────────────────────────────────────────

    def bind_session(self, session: AgentSession) -> None:
        self.session = session
        self.apply_status(session.status())

    def apply_status(self, status: SessionStatus) -> None:
        self._status.update(
            {
                "model": status.model,
                "reasoning": status.reasoning,
                "mcp": status.mcp_enabled,
                "context_tokens": status.context_tokens,
                "context_limit_tokens": status.context_limit_tokens,
                "context_overflow_tokens": status.context_overflow_tokens,
                "task_panel": status.tasks,
                "plan_active": status.plan_active,
            }
        )

    def approval_mode_label(self) -> str:
        if self.session is not None:
            return self.session.approval_mode_label()
        if self.policy is not None:
            return approval_mode_label(self.policy.approval_mode)
        return "manual"

    def cycle_approval_mode(self) -> str:
        if self.session is not None:
            self.session.cycle_approval_mode()
            self.apply_status(self.session.status())
            return self.approval_mode_label()
        if self.policy is None:
            return "manual"
        self.policy.cycle_approval_mode()
        return self.approval_mode_label()

    def _cycle_approval_mode_for_invocation(self, invocation: ToolInvocation) -> bool:
        self.cycle_approval_mode()
        if self.session is not None:
            return self.session.should_auto_approve(invocation)
        return bool(self.policy and self.policy.should_auto_approve(invocation))

    def _cycle_approval_mode_for_menu(self) -> bool:
        self.cycle_approval_mode()
        if self.session is not None:
            return self.session.auto_approve
        return bool(self.policy and self.policy.auto_approve)

    def _plan_mode_active(self) -> bool:
        if self.session is not None:
            try:
                return self.session.plan_mode_active()
            except Exception:
                return False
        return bool(self._status.get("plan_active"))

    def _context_status(self) -> ContextStatusView:
        """Context usage for the status row, read live from the session.

        `apply_status` only fires at turn boundaries, so a snapshot would sit
        frozen for the whole of a long turn — the numbers move at every node.
        Same reasoning as `_plan_mode_active`: state that changes out-of-band
        gets queried, not cached.

        Safe on the render path because `_bottom_toolbar` runs synchronously on
        the event loop and the projection behind `context_status()` never
        awaits — it cannot observe a half-appended step list.
        """
        if self.session is not None:
            try:
                return self.session.context_status()
            except Exception:
                pass
        return ContextStatusView(
            context_tokens=coerce_nonnegative_int(self._status.get("context_tokens")),
            compact_at_tokens=coerce_nonnegative_int(self._status.get("context_limit_tokens")),
            context_overflow_tokens=coerce_nonnegative_int(self._status.get("context_overflow_tokens")),
        )

    # ── internals ──────────────────────────────────────────────────────────

    def _display_arguments(self, arguments: dict[str, Any]) -> dict[str, Any]:
        display_arguments = dict(arguments)
        mapper = self.display_path_mapper
        if mapper is None:
            return display_arguments
        for key in ("file_path", "path"):
            value = display_arguments.get(key)
            if not isinstance(value, str):
                continue
            try:
                display_value = mapper(value)
            except Exception:
                display_value = None
            if display_value:
                display_arguments[key] = display_value
        return display_arguments

    @asynccontextmanager
    async def interactive_session(self, session: AgentSession | None = None):
        """Own the terminal for the REPL: persistent prompt + patch_stdout.

        Non-TTY callers get a no-op so headless/piped runs keep using input().
        """
        if not sys.stdin.isatty():
            if session is not None:
                self.bind_session(session)
            yield
            return
        if session is not None:
            self.bind_session(session)
        self._controller = ReplInputController(
            status_row=self._bottom_toolbar,
            exec_region=self._exec_region,
            cycle_approval_mode=self.cycle_approval_mode,
            is_turn_active=lambda: self._turn_active,
            notify=self._notify_paste,
            nav_chips=self._nav_chips,
            panel_task_ids=self._panel_task_ids,
            request_kill=self._request_kill,
        )
        get_display().set_redraw_hook(self._controller.invalidate)
        # raw=True: Rich already emits its own ANSI (force_terminal). With
        # raw=False the proxy would re-encode those escapes as literal text.
        with patch_stdout(raw=True):
            self._controller.start()
            try:
                yield
            finally:
                self._end_turn()
                # _end_turn leaves the ticker alive for still-running subagents;
                # the terminal is going away, so stop it unconditionally here.
                self._stop_live_ticker()
                await self._controller.stop()
                get_display().set_redraw_hook(None)
                self._controller = None

    @asynccontextmanager
    async def _modal(self):
        """Fully stop the persistent prompt so a modal Application owns input.

        Stopping (not merely pausing) awaits the prompt's teardown, so the modal
        is the sole stdin reader — otherwise a half-detached prompt steals keys
        (arrow keys stop working). The Buffer persists, so type-ahead survives.
        Re-entrant: a nested modal sees the prompt already stopped and no-ops.
        """
        controller = self._controller
        if controller is not None and controller.running:
            await controller.stop()
            try:
                yield
            finally:
                controller.start()
        else:
            yield

    def _begin_turn(self) -> None:
        self._turn_active = True
        self._turn_started = time.monotonic()
        self._turn_outcome = None
        self._turn_executed = False
        self._turn_finished_payload = None
        # Discard any Esc pressed while idle at the prompt. Clearing here (the real
        # turn boundary) rather than in wait_for_stop_signal() means an Esc pressed
        # AFTER the turn begins but before wait_for_stop_signal() starts is kept.
        if self._controller is not None:
            self._controller.stop_event.clear()
        self._ensure_live_ticker()

    def _ensure_live_ticker(self) -> None:
        """Start the live-region repaint loop unless it is already running."""
        if self._turn_ticker is not None and not self._turn_ticker.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._turn_ticker = None  # no loop (tests); the region won't animate
            return
        self._turn_ticker = loop.create_task(self._turn_tick())

    def _stop_live_ticker(self) -> None:
        if self._turn_ticker is not None:
            self._turn_ticker.cancel()
            self._turn_ticker = None

    def _wake_turn_imminent(self) -> bool:
        """A background completion is already queued, so the REPL opens a wake
        turn instead of idling.

        The same predicate the REPL's wake race uses, so display and control
        flow cannot disagree: false when wake is disabled (--no-auto-wake /
        non-tty, where the session really does idle), and in plan mode it
        counts subagents only (bash notices defer there). The sub-millisecond
        window between this check and the race's own stays open by design —
        closing it would mean not pausing at HumanNode at all.

        Live-only on purpose: replay keeps the marker. The persisted stream
        cannot tell "the wake replaced the pause" from "the session idled and
        the completion landed later" — both are a `TURN_FINISHED` followed by
        a `*_TASK_NOTIFIED`, and the second one is the common case (spawn,
        idle, wake minutes later) whose marker is real. Deleting on that
        adjacency loses real markers; showing one extra in the narrow
        suppressed case is the cheaper side of an undecidable call.

        Guarded like the two background queries `_end_turn` already makes: a
        raising query must not abort the teardown below it, which would strand
        the turn in the active state with the live region still spinning —
        and, on the wake path, escape `_run_wake_turn`'s finally past its own
        `except Exception` and take the REPL loop down with it. False degrades
        to printing the marker, the behavior before this check existed.
        """
        if self.session is None:
            return False
        try:
            return self.session.has_pending_background_wake()
        except Exception:
            return False

    def _end_turn(self) -> None:
        # Only a real graph execution gets a done marker; REPL commands
        # (/help, /messages, …) begin a turn but never set _turn_executed.
        # The marker is committed to scrollback — the live region above the
        # input box exists only while a turn is executing.
        if self._turn_active and self._turn_executed:
            payload = self._turn_finished_payload or {}
            # 本地非 None 的 outcome 优先于事件 payload：审批菜单的 fallback
            # cancel（无 approval_canceled step outcome）只有 adapter 知道。
            outcome = self._turn_outcome or str(payload.get("outcome") or "ok")
            # 成功路径上，唤醒已排队就整条不打：下一件事是继续（wake turn，
            # 或用户已排队的那条消息——它在竞争里胜出，通知改并入那一轮），
            # 不是等用户，标记会宣布一个不存在的停顿。失败/停止路径照打——
            # 「后台还剩什么」与「这一轮怎么结束」是两件事，吞掉 ✕ 就等于
            # 吞掉用户那次 Esc 的反馈。
            if outcome != "ok" or not self._wake_turn_imminent():
                duration_ms = payload.get("duration_ms")
                if not isinstance(duration_ms, int) or duration_ms < 0:
                    # 无事件时（旧路径/异常兜底）退回本地 monotonic 计时。
                    duration_ms = int((time.monotonic() - self._turn_started) * 1000)
                # Pinned task panel renders directly below in the live region: keep
                # the marker hugging it (blank-less end) instead of pushing a blank
                # between; the next turn still gets its leading gap via the mark.
                # The SubAgent panel is blank-less too, but for the opposite reason:
                # it wants a blank, and supplies its own (_exec_region) rather than
                # committing one that a completion block would then double.
                print_turn_finished(
                    duration_ms,
                    outcome,
                    trailing_blank=not (self._status.get("task_panel") or self._chip_panel_rows()),
                    background_explorations=len(self._running_subagent_rows()),
                    background_commands=len(self._running_shell_rows()),
                )
        self._turn_active = False
        # Background tasks outlive the turn and their chips tick, so the repaint
        # loop only stops when nothing is left to animate; it exits on its own
        # once the last one finishes.
        if not self._has_background_tasks():
            self._stop_live_ticker()
        if self._controller is not None:
            self._controller.invalidate()

    async def _turn_tick(self) -> None:
        try:
            while self._turn_active or self._has_background_tasks():
                flushed_transcript = get_display().flush_deferred_markdown()
                if self._controller is not None and not flushed_transcript:
                    self._controller.invalidate()
                await asyncio.sleep(self._tick_interval())
            # The loop ends the moment the last background task finishes, and
            # the frame still on screen is the one that counted it. Nothing else
            # is guaranteed to repaint it away: bash exit notifications defer
            # for the whole of plan mode, and --no-auto-wake turns the doorbell
            # off entirely — either way the row would keep claiming a task that
            # is over until the user happened to press a key.
            if self._controller is not None:
                self._controller.invalidate()
        except asyncio.CancelledError:
            # Cancelled at teardown or by a new turn taking over; whoever
            # cancelled owns the repaint from here.
            pass

    def _tick_interval(self) -> float:
        """How fast the live region has to be redrawn right now.

        The fast rate exists for things that move between frames: the spinner,
        the streaming tail, and an open background panel's pulse and clock. A
        long-lived background task with every panel closed leaves only a static
        chip count on screen, and its one pending change — the chip going away
        when the task ends — is fine to notice a beat later. Without this an
        idle prompt next to a dev server that has been up for hours would repaint
        ~7 times a second forever, for a row that never changes.
        """
        if self._turn_active or self._panel_state().expanded_chip is not None:
            return _LIVE_TICK_SECONDS
        return _IDLE_CHIP_TICK_SECONDS

    def _exec_region(self):
        """一帧 live region：装配视图结构体，渲染交给 `live/`。"""
        return exec_region(self._live_region_view())

    def _live_region_view(self) -> LiveRegionView:
        """这一帧要画什么。

        provider 与面板导航状态在这里各取一次样：芯片与它的面板本来就各自取样、
        允许相差一帧（见 `_background_chips`），一帧内统一成一次读取只会更自洽。
        """
        return LiveRegionView(
            turn_active=self._turn_active,
            turn_elapsed=time.monotonic() - self._turn_started,
            panel=self._panel_state(),
            shell_rows=self._running_shell_rows(),
            subagent_rows=self._running_subagent_rows(),
            task_panel=tuple(self._status.get("task_panel") or ()),
        )

    def _running_subagent_rows(self) -> tuple[SubagentPanelRow, ...]:
        provider = self.subagent_rows_provider
        if provider is None:
            return ()
        try:
            return tuple(row for row in provider() if row.status == "running")
        except Exception:
            return ()

    def _running_shell_rows(self) -> tuple[ShellTaskRow, ...]:
        provider = self.shell_rows_provider
        if provider is None:
            return ()
        try:
            return tuple(provider())
        except Exception:
            return ()

    # ── background-task chips ──────────────────────────────────────────────

    def _background_chips(self) -> list[tuple[str, int]]:
        """`(key, running count)` per non-empty background group, in row order.

        Counts are running-only, so a chip stops claiming work the moment it
        ends. The chip and its panel read the same provider but take their own
        snapshot of it, so a task exiting between the two reads can leave them
        off by one for a frame; the next repaint settles it, which is cheaper
        than caching a frame's worth of registry state to make a transient
        count agree with itself.
        """
        groups = [("shell", len(self._running_shell_rows())), ("subagent", len(self._running_subagent_rows()))]
        return [group for group in groups if group[1] > 0]

    def _nav_chips(self) -> tuple[str, ...]:
        return tuple(key for key, _count in self._background_chips())

    def _panel_state(self) -> PanelNavState:
        if self._controller is None:
            return PanelNavState(focused_chip=None, expanded_chip=None, selected_index=0, kill_confirm_task_id=None)
        return self._controller.panel_state()

    def _panel_task_ids(self, key: str) -> tuple[str, ...]:
        """Ordered task ids of one group, from the same snapshot the panel
        renders — the controller's row selection and the rendered rows must
        never disagree about which task is which."""
        if key == "shell":
            return tuple(row.task_id for row in self._running_shell_rows())
        if key == "subagent":
            return tuple(row.task_id for row in self._running_subagent_rows())
        return ()

    def _request_kill(self, key: str, task_id: str) -> None:
        """Fire-and-forget kill of a panel row (the confirmed second `x`).

        The key handler must not block on the kill (a subagent settle can
        take seconds), so the outcome comes back as a transcript echo; the
        row itself disappears on the frame after the registry drops it.
        """
        if self.session is None:
            return
        task = asyncio.create_task(self._invoke_kill(key, task_id))
        self._kill_tasks.add(task)
        task.add_done_callback(self._kill_tasks.discard)

    async def _invoke_kill(self, key: str, task_id: str) -> None:
        session = self.session
        if session is None:
            return
        try:
            result = await session.kill_background_task(key, task_id)
        except Exception as exc:
            self.print_error(messages.text("adapter.kill_failed", error=exc))
            return
        finally:
            if self._controller is not None:
                self._controller.invalidate()
        if result.status == "ok":
            # Silent only when the session promises a `Killed by user` bubble
            # (BACKGROUND_TASK_KILLED) will reach the transcript soon —
            # echoing then would only say it twice. Without that promise the
            # keypress would otherwise vanish without a trace.
            if result.notice_expected:
                return
            self.print_info(result.message)
        elif result.status == "noop":
            # No notice is stashed (the task had already exited, or was
            # already killed), so no bubble will ever come — this echo is the
            # only answer the keypress gets.
            self.print_info(result.message)
        else:
            self.print_error(result.message)

    def _has_background_tasks(self) -> bool:
        """Anything running in the background — the repaint loop's liveness test.

        Not "is a panel showing": the chips tick across turns whether or not
        anything is expanded, and they have to stop counting a task the moment
        it finishes.
        """
        return bool(self._background_chips())

    def _chip_panel_rows(self) -> list[list[tuple[str, str]]]:
        """展开的那一个后台分组的行；`_end_turn` 靠它判 turn 标记后要不要留空行。"""
        return chip_panel_rows(self._live_region_view())

    def _bottom_toolbar(self):
        """常驻状态栏：装配视图结构体，渲染交给 `live/`。"""
        return status_row(
            StatusRowView(
                approval=self.approval_mode_label(),
                model=str(self._status.get("model", "")),
                reasoning=str(self._status.get("reasoning", "default")),
                # Live query (like approval_mode_label): plan mode persists
                # across turns, so the chip must track the session, not the
                # last apply_status.
                plan_active=self._plan_mode_active(),
                panel=self._panel_state(),
                context=self._context_status(),
                chips=tuple(self._background_chips()),
            )
        )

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
        erase_when_done: bool = True,
        show_hint: bool = True,
        cancel_hint: str | None = None,
        leading_blank: bool = False,
        header: AnyFormattedText | None = None,
        page_size: int | None = None,
    ) -> str | None:
        if not choices:
            raise ValueError("_select_prompt requires at least one choice")

        if not sys.stdin.isatty():
            return await self._select_fallback(title, choices)

        app = build_select_app(
            title,
            choices,
            default_index,
            on_cycle_approval_mode=approval_mode_callback
            if approval_mode_callback is not None
            else self._cycle_approval_mode_for_menu
            if allow_approval_mode_cycle
            else None,
            erase_when_done=erase_when_done,
            show_hint=show_hint,
            cancel_hint=cancel_hint,
            leading_blank=leading_blank,
            header=header,
            page_size=page_size,
        )
        async with self._modal():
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


def _rollback_scope_row(name: str) -> str:
    """回滚范围选单的一行：`<label> · <hint>`（两半各带各的样式，各是一条）。"""
    label = messages.text(f"adapter.select.rollback.{name}.label")
    hint = messages.text(f"adapter.select.rollback.{name}.hint")
    return f"{label}{LABEL_SEP}{hint}"


def _run_selection_label(run: RunRow) -> str:
    summary = f"{LABEL_SEP}{run.summary[:70]}" if run.summary else ""
    return f"{run.run_id[:8]}{LABEL_SEP}{run.status}{LABEL_SEP}{_format_time(run.updated_at)}{summary}"


def _format_time(ts: float) -> str:
    if ts <= 0:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
