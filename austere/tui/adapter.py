"""TerminalAdapter — full-screen prompt_toolkit frontend for AgentSession.

Owns presentation, interaction and turn lifecycle; runtime access crosses typed
views and ports. Non-interactive callers retain the Rich text output path.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.formatted_text import AnyFormattedText, StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings

from austere.app.attachments import PromptSubmission
from austere.app.frontend import (
    ApprovalMode,
    AskUserQuestionResult,
    Event,
    EventKind,
    PolicySet,
    ToolApprovalResult,
    ToolInvocation,
    approval_mode_label,
    build_question_answer,
    normalize_ask_user_question_arguments,
)
from austere.app.replay import ReplayView
from austere.app.session import AgentSession, SessionStatus, StopSignal
from austere.app.views import (
    CheckpointsView,
    ContextStatusView,
    ModelRow,
    ModelsView,
    ModelSwitchView,
    ReasoningOptionsView,
    ResumeHintView,
    RollbackPreviewView,
    RollbackScope,
    RunsView,
    ShellTaskDetail,
    ShellTaskRow,
    SubagentPanelRow,
)
from austere.tui import messages, selection
from austere.tui import screens as static_renderer
from austere.tui import session as terminal_session
from austere.tui.approval import request_tool_approval
from austere.tui.console import interactive_terminal
from austere.tui.controls import (
    PROMPT_STYLE,
    PanelNavState,
    ReplInputController,
    V2CommandCompleter,
    build_question_wizard_app,
    build_select_app,
    create_input_history,
    prompt_color_depth,
    question_wizard_view,
    run_question_wizard_fallback,
)
from austere.tui.controls.frame import TitleFit
from austere.tui.controls.modal import ModalPresentation, input_panel
from austere.tui.controls.panel import PanelView
from austere.tui.controls.select import ChoiceLabel, build_select_panel, run_select_fallback
from austere.tui.controls.wizard import build_question_wizard_panel
from austere.tui.display import get_display
from austere.tui.layout import set_display_workspace_root
from austere.tui.live import (
    LiveRegionView,
    StatusRowView,
    background_panel_view,
    coerce_nonnegative_int,
    exec_region,
    shell_detail_view,
    status_row,
    subagent_detail_view,
)
from austere.tui.rollback import request_rollback_scope
from austere.tui.screens.adapter import TerminalScreens
from austere.tui.stream import (
    done_word_key,
    flush_event_stream_v2,
    on_event_v2,
    print_run_replay,
    print_turn_finished,
    refresh_read_batch_history,
    refresh_retained_tools,
    reset_event_stream_v2,
)
from austere.tui.terminal_background import resolve_theme
from austere.tui.theme import GLYPHS, apply_theme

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


def _payload_count(payload: dict[str, Any], key: str, fallback: Callable[[], int]) -> int:
    """A non-negative count recorded in a TURN_FINISHED payload, else `fallback()`."""
    value = payload.get(key)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return fallback()


def _prompt_continuation(width: int, line_number: int, is_soft_wrap: int) -> str:
    """Return whitespace matching the width of the primary prompt so continuation lines
    stay visually aligned with the first line."""
    return " " * width


DisplayPathMapper = Callable[[str], str | None]


class TerminalAdapter(TerminalScreens):
    """Concrete terminal adapter for the local REPL."""

    def __init__(
        self,
        policy: PolicySet | None = None,
        remember_bash_prefix_callback=None,
        display_path_mapper: DisplayPathMapper | None = None,
        *,
        log_file: Path | None = None,
        theme: str | None = None,
    ):
        # `theme` is a mode (auto/dark/light), applied once before anything is
        # rendered; None keeps the current palette and never queries the
        # terminal (tests and embedders construct adapters freely).
        if theme is not None:
            apply_theme(resolve_theme(theme))
        self.policy = policy
        self.presentation = terminal_session.TerminalPresentation(log_file=log_file)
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
        # One command's detail page (command, log tail, exit code), wired by
        # cli.py from the same pure-peek registry. The last snapshot a detail
        # page showed is kept, so the page can stay on it after the task ends
        # and leaves the registry.
        self.shell_detail_provider: Callable[[str], ShellTaskDetail | None] | None = None
        self._detail_snapshot: tuple[str, ShellTaskDetail | SubagentPanelRow] | None = None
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
        # 同一事件的选词键（D50）：live 与回放据此为同一 turn 选同一个完成词。
        self._turn_finished_word_key: str | None = None

    # ── RunEventSink ───────────────────────────────────────────────────────

    def on_event(self, event: Event) -> None:
        if event.kind is EventKind.TURN_FINISHED:
            # live 时不经 on_event_v2 渲染：done 标记必须等 _end_turn（下次
            # prompt 读取、live region 拆除后）落 scrollback，且要带 pinned
            # task panel 的间距处理。回放路径绕过本方法直调 on_event_v2，
            # 由 _on_turn_finished 渲染——结构上保证不双打。
            self._turn_finished_payload = dict(event.payload)
            self._turn_finished_word_key = done_word_key(event)
            return
        tasks = self.presentation.update_task_event(event)
        if tasks is not None:
            self._status["task_panel"] = tasks
            if self._controller is not None:
                self._controller.invalidate()
        if event.kind is EventKind.USER_STEERED and self._controller is not None:
            self._controller.steer_landed(str(event.payload.get("steer_id", "")))
        on_event_v2(event)
        self._refresh_transcript()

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

    def reset_run_events(self) -> None:
        # Called only when a graph actually runs (not for /help, /messages, …).
        # Marks the current turn as a real execution so it gets a done indicator.
        self._turn_executed = True
        reset_event_stream_v2()
        self._refresh_transcript()

    def flush_run_events(self) -> None:
        flush_event_stream_v2()

    # ── PromptIO ───────────────────────────────────────────────────────────

    async def read_submission(self, *, allow_rollback_shortcut: bool = False) -> PromptSubmission:
        """Read the primary turn prompt with its bound attachments.

        The persistent input owner queues whole submissions (text + pasted
        attachments); every other path (non-tty, modal one-shot) degrades to a
        plain-text submission with no attachments.
        """
        if self.interactive and self._controller is not None:
            # Awaiting input means the previous turn finished — stop its timer.
            self._end_turn()
            submission = await self._controller.next_submission()
            self._begin_turn()
            command = submission.text.lower().split(maxsplit=1)
            if not (self.presentation.retained and command and command[0] in {"/model", "/effort"}):
                static_renderer.print_user_message(submission.text)
                # The turn that follows runs synchronously until its first real
                # IO; a coalesced invalidate would keep postponing behind it.
                self._controller.request_urgent_redraw()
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

    def restore_steers(self, texts: Sequence[str]) -> None:
        """Return steer the finished turn never delivered to the input box."""
        if self._controller is None or not self._controller.running:
            for text in texts:
                self.print_info(messages.text("adapter.steer.returned_line", text=text))
            return
        self._controller.restore_steers(texts)
        self.print_info(messages.text("adapter.steer.returned"))

    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False, hint: str = "") -> str:
        if not self.interactive:
            prefix = f"{GLYPHS['prompt_prefix']} {label} " if label else f"{GLYPHS['prompt_prefix']} "
            return await asyncio.to_thread(input, prefix)

        # The primary turn prompt (no label) is served by the persistent input
        # owner so it stays visible during execution. Labeled sub-prompts
        # (feedback / clarify / your view) are modal one-shots.
        if not label and self._controller is not None:
            return (await self.read_submission(allow_rollback_shortcut=allow_rollback_shortcut)).text

        if self._controller is not None:
            panel = input_panel(label, allow_rollback_shortcut=allow_rollback_shortcut, framed=True, hint=hint)
            text = await self._controller.show_modal(panel)
            if text is None:
                raise EOFError
            static_renderer.print_user_message(text, label=label)
            return text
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
            color_depth=prompt_color_depth,
            bottom_toolbar=None if label else self._bottom_toolbar,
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
            key_bindings=self._read_prompt_keys(
                allow_rollback_shortcut=allow_rollback_shortcut, allow_approval_mode_cycle=not label
            ),
            prompt_continuation=_prompt_continuation,
        )
        static_renderer.print_user_message(text, label=label)
        return text

    async def wait_for_stop_signal(self) -> StopSignal:
        if not self.interactive or self._controller is None:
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

    async def select_model(self, view: ModelsView) -> ModelRow | None:
        return await selection.select_model(self, view)

    async def select_reasoning(self, view: ReasoningOptionsView) -> str | None:
        return await selection.select_reasoning(self, view)

    async def confirm_model(self, view: ModelSwitchView) -> bool:
        return await selection.confirm_model(self, view)

    def print_model_result(self, view: ModelSwitchView) -> None:
        selection.print_model_result(self, view)

    async def select_run(self, view: RunsView) -> str | None:
        return await selection.select_run(self, view)

    async def select_checkpoint(self, view: CheckpointsView) -> str | None:
        return await selection.select_checkpoint(self, view)

    async def select_rollback_scope(self, view: RollbackPreviewView) -> RollbackScope | None:
        return await request_rollback_scope(self, view)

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

        if self.interactive:
            outcome = await self._run_question_wizard(specs)
        else:
            outcome = await run_question_wizard_fallback(specs, self.read_prompt)
        if outcome is None:
            return AskUserQuestionResult(answered=False, feedback="user question canceled", continue_graph=False)

        answers: dict[str, dict[str, object]] = {}
        for index, (spec, (selected_ids, custom)) in enumerate(zip(specs, outcome, strict=True), start=1):
            question = spec["question"]
            answers[str(question.get("id") or f"q{index}")] = build_question_answer(question, selected_ids, custom)
        return AskUserQuestionResult(answered=True, answers=answers, continue_graph=True)

    async def _run_question_wizard(self, specs: list[dict[str, object]]) -> list[tuple[list[str], str]] | None:
        """Drive every question in one live wizard; nothing reaches scrollback."""
        view = question_wizard_view(specs)
        if self._controller is not None:
            return await self._controller.show_modal(build_question_wizard_panel(view, framed=True))
        return await build_question_wizard_app(view).run_async()

    def _switch_approval_mode_to_auto_edits(self) -> None:
        if self.session is not None:
            self.session.set_approval_mode(ApprovalMode.AUTO_EDITS)
        elif self.policy is not None:
            self.policy.approval_mode = ApprovalMode.AUTO_EDITS

    # ── Screens ────────────────────────────────────────────────────────────

    def print_run_replay(self, view: ReplayView) -> None:
        print_run_replay(view)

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
        terminal_session.apply_status(self, status)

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

    def set_workspace_root(self, root: str | Path | None) -> None:
        """Paths inside `root` (the first workspace root) display relative to it."""
        set_display_workspace_root(root)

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

    @property
    def interactive(self) -> bool:
        return interactive_terminal()

    def output_session(self):
        return self.presentation.output_session()

    def interactive_session(self, session: AgentSession | None = None):
        return terminal_session.interactive_session(self, session)

    def replace_transcript(self, view: ReplayView | None) -> None:
        terminal_session.replace_transcript(self, view)

    def reset_conversation(self, status: SessionStatus) -> bool:
        return terminal_session.reset_conversation(self, status)

    def print_exit_hint(self, view: ResumeHintView) -> None:
        self.presentation.print_exit_hint(view)

    def _begin_turn(self) -> None:
        self._turn_active = True
        self._turn_started = time.monotonic()
        self._turn_outcome = None
        self._turn_executed = False
        self._turn_finished_payload = None
        self._turn_finished_word_key = None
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
                print_turn_finished(
                    duration_ms,
                    outcome,
                    trailing_blank=not self._status.get("task_panel"),
                    # The session records what was still running when the turn
                    # ended (D51); a payload without it (no event, or an older
                    # session) falls back to asking the registries now.
                    background_explorations=_payload_count(
                        payload, "background_explorations", lambda: len(self._running_subagent_rows())
                    ),
                    background_commands=_payload_count(
                        payload, "background_commands", lambda: len(self._running_shell_rows())
                    ),
                    word_key=self._turn_finished_word_key,
                )
        self._turn_active = False
        self.presentation.update_turn_status(active=False, elapsed=0)
        # Background tasks outlive the turn and their chips tick, so the repaint
        # loop only stops when nothing is left to animate; it exits on its own
        # once the last one finishes.
        if not self._has_background_tasks():
            self._stop_live_ticker()
        if self._controller is not None:
            self._controller.invalidate()

    def _refresh_transcript(self) -> None:
        if self.presentation.retained:
            refresh_retained_tools()
            refresh_read_batch_history()
            self.presentation.update_turn_status(
                active=self._turn_active and self._turn_executed,
                elapsed=max(0.0, time.monotonic() - self._turn_started),
            )

    async def _turn_tick(self) -> None:
        try:
            while self._turn_active or self._has_background_tasks():
                flushed_transcript = get_display().flush_deferred_markdown()
                self._refresh_transcript()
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
        return exec_region(self._live_region_view(), retained=self.presentation.retained)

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

    def _background_panel(self) -> PanelView | None:
        """展开的那一个后台分组（带框面板的视图）：列表，或其中一个任务的详情页；
        没有打开的分组时为 None。"""
        view = self._live_region_view()
        key, task_id = view.panel.expanded_chip, view.panel.detail_task_id
        if key is None or task_id is None:
            return background_panel_view(view)
        armed = view.panel.kill_confirm_task_id == task_id
        detail, gone = self._task_detail(key, task_id)
        if isinstance(detail, ShellTaskDetail):
            return shell_detail_view(detail, gone=gone, armed=armed)
        if isinstance(detail, SubagentPanelRow):
            return subagent_detail_view(detail, gone=gone, armed=armed)
        return background_panel_view(view)

    def _open_task_detail(self, key: str, task_id: str) -> bool:
        """Whether a detail page can open for this task. Reading it here takes
        the snapshot at open time, so the page survives the task leaving the
        registry before its first frame."""
        return self._task_detail(key, task_id)[0] is not None

    def _task_detail(self, key: str, task_id: str) -> tuple[ShellTaskDetail | SubagentPanelRow | None, bool]:
        """The task's current snapshot, or its last one marked gone once the
        registry has dropped it (a kill or the agent's drain pops it)."""
        detail: ShellTaskDetail | SubagentPanelRow | None = None
        try:
            if key == "shell" and self.shell_detail_provider is not None:
                detail = self.shell_detail_provider(task_id)
            elif key == "subagent" and self.subagent_rows_provider is not None:
                detail = next((row for row in self.subagent_rows_provider() if row.task_id == task_id), None)
        except Exception:
            detail = None
        if detail is not None:
            self._detail_snapshot = (task_id, detail)
            return detail, False
        if self._detail_snapshot is not None and self._detail_snapshot[0] == task_id:
            return self._detail_snapshot[1], True
        return None, True

    def _bottom_toolbar(self):
        """常驻状态栏：装配视图结构体，渲染交给 `live/`。"""
        return status_row(
            StatusRowView(
                approval=self.approval_mode_label(),
                model=str(self._status.get("model", "")),
                reasoning=str(self._status.get("reasoning", "default")),
                # Query plan mode live, like approval mode: it persists across turns
                # and may change since the last apply_status snapshot.
                plan_active=self._plan_mode_active(),
                panel=self._panel_state(),
                context=self._context_status(),
                chips=tuple(self._background_chips()),
            )
        )

    def _read_prompt_keys(
        self, *, allow_rollback_shortcut: bool = False, allow_approval_mode_cycle: bool = True
    ) -> KeyBindings:
        kb = KeyBindings()

        if allow_approval_mode_cycle:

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
        choices: list[tuple[str, str | ChoiceLabel]],
        default_index: int = 0,
        *,
        erase_when_done: bool = True,
        show_hint: bool = True,
        cancel_hint: str | None = None,
        leading_blank: bool = False,
        header: AnyFormattedText | None = None,
        page_size: int | None = None,
        presentation: ModalPresentation = "docked",
        frame_title: str | StyleAndTextTuples | None = None,
        frame_title_fit: TitleFit = "lead",
        danger: bool = False,
    ) -> str | None:
        if not choices:
            raise ValueError("_select_prompt requires at least one choice")

        if not self.interactive:
            return await self._select_fallback(title, choices)

        options = dict(
            show_hint=show_hint,
            cancel_hint=cancel_hint,
            leading_blank=leading_blank,
            header=header,
            page_size=page_size,
            presentation=presentation,
        )
        if self._controller is not None:
            # Docked in the persistent app: the frame is the panel boundary
            # (D47) — title on the top border, legend on the bottom one.
            panel = build_select_panel(
                title,
                choices,
                default_index,
                framed=True,
                frame_title=frame_title,
                frame_title_fit=frame_title_fit,
                danger=danger,
                **options,
            )
            return await self._controller.show_modal(panel)
        app = build_select_app(title, choices, default_index, erase_when_done=erase_when_done, **options)
        return await app.run_async()

    async def _select_fallback(self, title: str, choices: list[tuple[str, str | ChoiceLabel]]) -> str | None:
        return await run_select_fallback(title, choices, self.read_prompt)
