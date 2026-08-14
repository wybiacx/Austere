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
import inspect
import math
import shutil
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.formatted_text import ANSI, AnyFormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.utils import get_cwidth
from rich import box
from rich.cells import cell_len
from rich.color import Color
from rich.console import Group, RenderableType
from rich.rule import Rule
from rich.text import Text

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
from austere.core.tools.contracts.safety import SafetyReviewResult, SafetyVerdict
from austere.core.tools.flow.policy import ApprovalMode, PolicySet, approval_mode_label
from austere.core.tools.implementations.plan_mode import EXIT_PLAN_MODE_TOOL
from austere.core.tools.implementations.shell.bash_prefix_approval import (
    BASH_APPROVAL_CANCEL_REASON,
    derive_bash_approval_pattern,
)
from austere.core.tools.implementations.subagent import SUBAGENT_TOOL_NAME
from austere.core.tools.implementations.tasks import TASK_TOOL_NAMES
from austere.core.tools.implementations.user_question import (
    AskUserQuestionResult,
    normalize_ask_user_question_arguments,
)
from austere.tui import screens as static_renderer
from austere.tui.blocks import ClampedCommand
from austere.tui.console import OUTPUT_MARGIN_COLUMNS, AustereConsole, get_console
from austere.tui.controls import PROMPT_STYLE
from austere.tui.display import ReadBatchView, ToolTail, WebActivityView, get_display
from austere.tui.events import (
    discard_deferred_tool_call,
    flush_deferred_tool_call,
    flush_event_stream_v2,
    format_subagent_action,
    hold_deferred_call_note,
    hold_execution_call,
    on_event_v2,
    print_tool_renderable,
    print_turn_finished,
    reset_event_stream_v2,
    suppress_next_denied_trace,
    suppress_next_write_result_detail,
)
from austere.tui.input_app import PanelNavState, ReplInputController
from austere.tui.layout import (
    ELLIPSIS,
    LABEL_SEP,
    count_phrase,
    display_tool_name,
    format_turn_duration,
    left_ruled,
    read_only_tally_noun_key,
    read_only_tally_verb,
    truncate,
)
from austere.tui.prompt import (
    V2CommandCompleter,
    build_question_wizard_app,
    build_select_app,
    create_input_history,
)
from austere.tui.replay import print_run_replay
from austere.tui.theme import GLYPHS, PALETTE
from austere.tui.tools import ToolRenderContext, get_renderer

_SPINNER_FRAMES = GLYPHS["spinner_frames"]
_SPINNER_PERIOD = 0.12
# Live-region repaint cadence. The fast rate drives everything that animates
# between frames; the slow one only has to notice a background chip's count
# changing, which is why it applies exactly when no panel is open and no turn
# is running (see `_tick_interval`).
_LIVE_TICK_SECONDS = 0.15
_IDLE_CHIP_TICK_SECONDS = 1.0

# Modal task panel affordances: the armed-kill hint rides the selected row,
# the key legend takes the status row's tail while the panel replaces the
# input box.
_KILL_CONFIRM_HINT = f"{LABEL_SEP}press x again to kill"
_PANEL_KEYS_HINT = LABEL_SEP.join(("↑↓ select", "x kill", "←→ switch", "esc close"))

_DEFAULT_STATUS: dict[str, object] = {
    "model": "",
    "reasoning": "default",
    "mcp": False,
    "context_tokens": 0,
    "context_limit_tokens": 0,
    "context_overflow_tokens": 0,
    "task_panel": (),
}
_TASK_PANEL_MAX_ROWS = 4
_TASK_PANEL_INDENT = "  "
# Columns the committed transcript reserves around the command text: 2 left +
# 2 right output margins plus a 2-column Padding indent. The live tail renders
# the command through the SAME ClampedCommand at (console width − this), so the
# live and committed command wrap/truncate identically (no reflow on handoff).
_COMMITTED_COMMAND_INSET = 6
# 任务面板与 transcript 共用 turn-marker 词汇（D4 已裁决 live region 全
# Unicode：同一多行区域早已在跑 ●/⎿/›/盲文 spinner，原 ASCII-only 规则事实
# 已死）——✓ 完成、◐ 进行中、○ 未开始，字形一律取自 GLYPHS。
_TASK_PANEL_GLYPHS = {
    "completed": ("class:toolbar.done", GLYPHS["done"]),
    "in_progress": ("class:toolbar.running", GLYPHS["running"]),
    "pending": ("class:toolbar.status", GLYPHS["pending"]),
}
# 三个状态字形同宽（1 cell）才能让主体列对齐；取 max 让换 token 时对不齐
# 立刻可见（宽度不一时最宽者决定主体列）。
_TASK_PANEL_GLYPH_CELLS = max(cell_len(glyph) for _, glyph in _TASK_PANEL_GLYPHS.values())
_NO_VERTICAL_PANEL_BOX = box.Box("────\n    \n────\n    \n────\n────\n    \n────\n")
# Symmetric with the 2-column left inset the status row opens with.
_CONTEXT_STATUS_RIGHT_PADDING = 2
# Ten cells so one cell reads as one tenth without arithmetic.
_CONTEXT_GAUGE_CELLS = 10
_CONTEXT_STATUS_MIN_GAP = 2
# Approval mode color, keyed by `approval_mode_label` output. Each mode is a
# distinct hue: green (manual) → teal (auto edits) → red (full auto). See
# PROMPT_STYLE `toolbar.mode.*`.
_APPROVAL_MODE_STYLE = {
    "manual": "class:toolbar.mode.manual",
    "auto edits": "class:toolbar.mode.auto_edits",
    "auto": "class:toolbar.mode.full_auto",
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
            "select run to load/resume",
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

    async def select_rollback_scope(self) -> RollbackScope | None:
        get_display().hide()
        selected = await self._select_prompt(
            "select rollback scope",
            [
                ("1", f"conversation only{LABEL_SEP}keep workspace files"),
                ("2", f"conversation + files{LABEL_SEP}restore tracked file changes"),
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
            display_arguments=self._display_arguments(invocation.arguments),
            preview=invocation.preview,
            execution_sandboxed=invocation.execution_sandboxed,
        )
        renderer = get_renderer(invocation.tool_name)
        detail = renderer.render_approval_detail(ctx)
        safety_line = _safety_review_line(invocation.safety_review)
        if safety_line is not None:
            detail = Group(detail, Text(), safety_line)

        # Same separator density as the tool-line grammar; the decision record
        # left in scrollback ("bash · … · accepted") is its sibling.
        # No "approval" prefix — the menu below already says a decision is
        # being asked for.
        sep = LABEL_SEP
        title: RenderableType | None = renderer.render_approval_title(ctx)
        if title is None:
            head = Text()
            head.append(display_tool_name(invocation.tool_name), style="approval.head")
            suffix = renderer.approval_title_suffix(ctx)
            if suffix:
                head.append(sep, style="muted")
                head.append(suffix, style="approval.head")
            title = head

        dangerous = _is_dangerous_safety_review(invocation.safety_review)
        # Same head + left-rule grammar as tool blocks (tool blue, blank line
        # after the head) — full-width horizontal rules and the accent orange
        # broke the transcript's visual language. Shell commands drop the left
        # rule entirely: the highlighted command reads better bare.
        if renderer.approval_detail_ruled:
            body: RenderableType = left_ruled(
                detail,
                rule_style="left_rule.danger" if dangerous else "left_rule.tool",
            )
            panel: RenderableType = Group(title, Text(), body)
        else:
            # Unruled details (shell commands) sit flush with the head: the
            # tinted code strip provides the boundary, and a tool-blue top
            # rule marks where the approval block begins.
            top_rule = Rule(
                style="left_rule.danger" if dangerous else "left_rule.tool",
                characters=GLYPHS["section_rule"],
            )
            panel = Group(top_rule, title, Text(), detail)
        # 面板是「值」：被测宽、capture 成 pt 头、打 scrollback、决策后重打。
        # marker 不预先烘进去——每个打印点用 print 的 marker 参数带上 ● 头。
        panel_bullet_style = renderer.approval_title_bullet_style(ctx)
        # The panel is transient interaction context: it lives in the dynamic
        # region with the menu and is erased with it. Scrollback gets only the
        # decision record. Fallback to the scrollback print when there is no
        # dynamic region (non-tty) or the content is taller than the viewport
        # (review needs terminal scrollback then).
        header = _approval_panel_header(panel, panel_bullet_style)
        panel_in_scrollback = header is None
        if panel_in_scrollback:
            console = get_console()
            get_display().begin_screen()
            _print_approval_panel(console, panel, panel_bullet_style)
            get_display().end_screen()

        # With the panel in the dynamic header the menu needs no title of its
        # own; only the scrollback-panel fallback keeps one to anchor the menu.
        menu_title = "select an action" if header is None else ""
        feedback = ""
        if _is_bash_approval_invocation(invocation):
            choice = await self._request_bash_approval_choice(invocation, header=header, menu_title=menu_title)
        elif invocation.tool_name == EXIT_PLAN_MODE_TOOL:
            choice, feedback = await self._request_exit_plan_approval_choice(
                invocation, header=header, menu_title=menu_title
            )
            if choice == "approve_auto_edits":
                self._switch_approval_mode_to_auto_edits()
                choice = "approve"
        else:
            choice = await self._select_prompt(
                menu_title,
                [
                    ("approve", f"approve{LABEL_SEP}execute the tool"),
                    ("cancel_to_human", f"cancel{LABEL_SEP}return to user"),
                ],
                default_index=1 if dangerous else 0,
                approval_mode_callback=lambda: self._cycle_approval_mode_for_invocation(invocation),
                header=header,
            )
            choice = choice or "cancel_to_human"

        _print_approval_decision(
            invocation,
            panel,
            panel_bullet_style=panel_bullet_style,
            approved=choice == "approve",
            revising=choice == "feedback",
            panel_in_scrollback=panel_in_scrollback,
        )

        if choice == "approve":
            suppress_next_write_result_detail(invocation.tool_name, invocation.arguments)
            return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)
        if choice == "cancel_to_human":
            self._turn_outcome = "canceled"
            return ToolApprovalResult(
                approved=False,
                reason=BASH_APPROVAL_CANCEL_REASON,
                continue_batch=False,
                continue_graph=True,
            )
        if choice == "feedback":
            # Collected inside the exit-plan menu loop (never empty here): an
            # empty prompt returns to the menu instead of denying blind.
            return ToolApprovalResult(
                approved=False,
                feedback=feedback,
                continue_batch=False,
                continue_graph=True,
            )
        self._turn_outcome = "canceled"
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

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
            outcome = await self._run_question_wizard_fallback(specs)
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
                "text": _answer_text(spec["options"], ids, custom),
            }
        return AskUserQuestionResult(answered=True, answers=answers, continue_graph=True)

    async def _run_question_wizard(self, specs: list[dict[str, object]]) -> list[tuple[list[str], str]] | None:
        """Drive every question in one live wizard; nothing reaches scrollback."""
        view = [
            {
                "title": str(spec["question"].get("question") or "").strip(),
                "why": str(spec["question"].get("why") or "").strip(),
                "multiple": spec["multiple"],
                "options": [(_option_id(option), _option_label(option)) for option in spec["options"]],
            }
            for spec in specs
        ]
        app = build_question_wizard_app(view)
        async with self._modal():
            return await app.run_async()

    async def _run_question_wizard_fallback(self, specs: list[dict[str, object]]) -> list[tuple[list[str], str]] | None:
        """Non-tty path: ask each question in order via line input."""
        results: list[tuple[list[str], str]] = []
        for index, spec in enumerate(specs, start=1):
            options = spec["options"]
            multiple = spec["multiple"]
            title = str(spec["question"].get("question") or "").strip() or "answer question"
            custom_index = len(options) + 1
            labels = " ".join(f"[{n}]{_option_label(o)}" for n, o in enumerate(options, start=1))
            prompt = f"{index}/{len(specs)} {title} {labels} [{custom_index}]输入你的看法"
            while True:
                try:
                    raw = (await self.read_prompt(prompt)).strip()
                except (EOFError, KeyboardInterrupt):
                    return None
                picked: list[str] = []
                wants_custom = False
                valid = bool(raw)
                for token in raw.replace(",", " ").split():
                    try:
                        idx = int(token)
                    except ValueError:
                        valid = False
                        break
                    if idx == custom_index:
                        wants_custom = True
                    elif 1 <= idx <= len(options):
                        picked.append(_option_id(options[idx - 1]))
                    else:
                        valid = False
                        break
                if not valid:
                    continue
                if not multiple and len(picked) > 1:
                    picked = picked[:1]
                custom = ""
                if wants_custom:
                    try:
                        custom = (await self.read_prompt("your view ")).strip()
                    except (EOFError, KeyboardInterrupt):
                        custom = ""
                if not multiple and custom:
                    # Single-select is mutually exclusive: a custom answer wins,
                    # so a preset option is never returned alongside it.
                    picked = []
                if not picked and not custom:
                    continue
                results.append((picked, custom))
                break
        return results

    async def _request_bash_approval_choice(
        self,
        invocation: ToolInvocation,
        *,
        header: AnyFormattedText | None = None,
        menu_title: str = "select an action",
    ) -> str:
        choices = [("approve", f"accept{LABEL_SEP}run once")]
        if self.remember_bash_prefix_callback is not None:
            try:
                pattern = derive_bash_approval_pattern(invocation.arguments)
                label = _format_bash_approval_prefix_label(pattern)
                # 这里的 … 是「前缀通配、后接任意参数」的示意，不是截断标记；
                # 与截断共用 ELLIPSIS token 是 3A 引入的耦合，阶段 7 一符一义复核。
                choices.append(("remember", f"remember{LABEL_SEP}allow `{label} {ELLIPSIS}` without asking"))
            except ValueError:
                pass
        choices.append(("cancel_to_human", f"cancel{LABEL_SEP}return to user"))
        # A dangerous safety-review verdict defaults the selection to cancel so
        # a reflexive Enter never runs the flagged command.
        default_index = len(choices) - 1 if _is_dangerous_safety_review(invocation.safety_review) else 0

        while True:
            choice = await self._select_prompt(
                menu_title,
                choices,
                default_index=default_index,
                approval_mode_callback=lambda: self._cycle_approval_mode_for_invocation(invocation),
                header=header,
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

    async def _request_exit_plan_approval_choice(
        self,
        invocation: ToolInvocation,
        *,
        header: AnyFormattedText | None = None,
        menu_title: str = "select an action",
    ) -> tuple[str, str]:
        # Plan review is this tool's approval. "approve + auto-edits" closes
        # the plan-approval/tool-approval gap: the user just reviewed the whole
        # plan, so per-edit approvals during execution are usually noise.
        # Feedback is collected inside the loop so an empty/canceled prompt
        # returns to the menu instead of denying with nothing actionable.
        while True:
            choice = (
                await self._select_prompt(
                    menu_title,
                    [
                        ("approve", f"approve{LABEL_SEP}execute the plan"),
                        ("approve_auto_edits", f"approve + auto edits{LABEL_SEP}switch approvals to auto edits"),
                        ("feedback", f"revise{LABEL_SEP}give feedback (multi-line: Ctrl+J)"),
                        ("cancel_to_human", f"return to user{LABEL_SEP}stay in plan mode"),
                    ],
                    default_index=0,
                    header=header,
                )
                or "cancel_to_human"
            )
            if choice != "feedback":
                return choice, ""
            try:
                feedback = (
                    await self.read_prompt(
                        "feedback ", hint=LABEL_SEP.join(("Ctrl+J newline", "Enter submit", "empty to go back"))
                    )
                ).strip()
            except (EOFError, KeyboardInterrupt):
                feedback = ""
            if feedback:
                return "feedback", feedback
            self.print_info("empty feedback — returning to the menu")

    def _switch_approval_mode_to_auto_edits(self) -> None:
        if self.session is not None:
            self.session.set_approval_mode(ApprovalMode.AUTO_EDITS)
        elif self.policy is not None:
            self.policy.approval_mode = ApprovalMode.AUTO_EDITS
        self.print_info(f"approval mode: {self.approval_mode_label()}")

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
            context_tokens=_coerce_nonnegative_int(self._status.get("context_tokens")),
            compact_at_tokens=_coerce_nonnegative_int(self._status.get("context_limit_tokens")),
            context_overflow_tokens=_coerce_nonnegative_int(self._status.get("context_overflow_tokens")),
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
        """Live region rendered ABOVE the input box: tool tail + spinner + task panel.

        The volatile execution block (tool-output tail then spinner) floats at
        the top; the pinned task panel (when there are tasks) sits at the bottom
        hugging the input box across the whole session. The spinner/tail rows
        exist only while a turn is executing; the done marker is printed to
        scrollback by _end_turn().
        """
        rows: list[list[tuple[str, str]]] = []
        if self._turn_active:
            status = get_display().status_line()
            label = status.label if status is not None else "working"
            kind = status.kind if status is not None else None
            elapsed = time.monotonic() - self._turn_started
            tail = get_display().tool_tail()
            if tail is not None:
                # The tail runs on the TOOL's clock (DisplayManager times each
                # entry into tool_output mode); the spinner below keeps the
                # turn's. Two clocks answering two different questions — how
                # long this command has run, and how long the turn has. A tail
                # exists only in tool_output mode, which is exactly when
                # status_line() reports that mode's elapsed.
                rows.extend(_tool_tail_rows(tail, status.elapsed if status is not None else elapsed))
                rows.append([])  # blank line between the tool output and the spinner row
            read_batch = get_display().read_batch_view()
            if read_batch is not None:
                rows.extend(_read_batch_rows(read_batch, elapsed))
                rows.append([])  # blank line between the read overlay and the spinner row
            web_activity = get_display().web_activity_view()
            if web_activity is not None:
                rows.extend(_web_activity_rows(web_activity, elapsed))
                rows.append([])  # blank line between the web overlay and the spinner row
            rows.append(_execution_row(label, elapsed))
            # The live region is "the next renderer" in the lazy-gap protocol:
            # it supplies its own leading blank exactly when scrollback ends
            # blank-less (tool line / text / user echo). thinking/streaming keep
            # an unconditional blank — their transcript state can lag a beat
            # behind the deferred markdown flush — but ONLY when the spinner is
            # the top live row. With an overlay (tool tail / read batch / web)
            # above it, the overlay is what abuts the transcript and commits via
            # the lazy-gap protocol, so its leading gap follows owes() alone;
            # forcing a blank there stacks a second one on the real blank a
            # streaming hide() already left in scrollback.
            has_overlay = tail is not None or read_batch is not None or web_activity is not None
            force_spinner_blank = not has_overlay and kind in ("thinking", "streaming")
            if force_spinner_blank or get_display().owes_transcript_gap():
                rows.insert(0, [])
        chip_rows = self._chip_panel_rows()
        if chip_rows:
            if rows or get_display().owes_transcript_gap():
                # The panel is its own block, like the overlays above the
                # spinner. With no rows above it, it is "the next renderer" in
                # the lazy-gap protocol: the turn marker ends blank-less right
                # above it, and gluing the panel onto it would read as part of
                # the marker.
                rows.append([])
            rows.extend(chip_rows)
        task_rows = self._task_panel_rows()
        if task_rows:
            if chip_rows:
                rows.append([])
            rows.extend(task_rows)
        if not rows:
            # Nothing to show, but the input box below is still "the next
            # renderer" in the lazy-gap protocol: when scrollback ends
            # blank-less (a screen just printed, a tool line just landed), an
            # empty region would glue the prompt onto it. One blank row is the
            # region's whole contribution then.
            return [] if not get_display().owes_transcript_gap() else [("", "")]
        fragments: list[tuple[str, str]] = []
        for index, row in enumerate(rows):
            if index:
                fragments.append(("", "\n"))
            fragments.extend(row)
        return fragments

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
            self.print_error(f"kill failed: {exc}")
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
        """The one expanded background group; nothing when none is open.

        The panel is MODAL: at most one group is expanded, and while it is
        the input box yields its rows to it (the layout filter in input_app
        reads the same state). The chips themselves are the always-on
        summary; expansion is deliberately opt-in, since a session can hold
        background work for minutes and pinning it unprompted is what made
        the old always-on subagent panel crowd the prompt.
        """
        state = self._panel_state()
        if state.expanded_chip is None:
            return []
        renderers = {"shell": self._shell_panel_rows, "subagent": self._subagent_panel_rows}
        renderer = renderers.get(state.expanded_chip)
        if renderer is None:
            return []
        return renderer(state.selected_index, state.kill_confirm_task_id)

    def _shell_panel_rows(
        self, selected_index: int = -1, confirm_task_id: str | None = None
    ) -> list[list[tuple[str, str]]]:
        """Expanded `shell` group: one pulsing row per running background command.

        Deliberately one row (not the subagent panel's two): a background command
        has no action stream to hang under a ⎿ — why it was started and how long
        it has been up is the whole of what the user can know without reading its
        output, and reading output is the model's channel (`bash_output`), not a
        side effect of glancing at a status panel. The row shows the call's
        explanation (the command as fallback): the command itself is already in
        the call block, and a row is one line wide. The › marker carries the
        panel's row selection; the selected row grows the kill-confirm hint
        while one is armed. The task id rides the trailing segments so a row
        can be matched against the model's own messages about the task.
        """
        panel = self._running_shell_rows()
        if not panel:
            return []
        name = display_tool_name("bash")
        avail = max(1, get_console().width - OUTPUT_MARGIN_COLUMNS)
        rows: list[list[tuple[str, str]]] = []
        for index, row in enumerate(panel):
            selected = index == selected_index
            hint = _KILL_CONFIRM_HINT if selected and confirm_task_id == row.task_id else ""
            head_avail = max(1, avail - 2 - len(hint))
            head = _live_head(
                name,
                row.explanation or row.command,
                [row.task_id, format_turn_duration(row.elapsed_seconds)],
                head_avail,
            )
            fragments: list[tuple[str, str]] = [
                ("class:toolbar.cursor", f"{GLYPHS['menu_cursor']} ") if selected else ("", "  "),
                # Each command breathes on its own clock, like the subagent
                # blocks below and the live tool tail.
                _pulse_bullet_fragment(row.elapsed_seconds),
                ("", " "),
                ("class:toolbar.tool.line", head),
            ]
            if hint:
                fragments.append(("class:toolbar.hint", hint))
            rows.append(fragments)
        return rows

    def _subagent_panel_rows(
        self, selected_index: int = -1, confirm_task_id: str | None = None
    ) -> list[list[tuple[str, str]]]:
        """Expanded `subagent` group: one block per running background subagent,
        shaped exactly like the live tool tail — a pulsing ● head carrying the
        elapsed and the task brief, the latest action hung under a ⎿. Lives
        across turns — the tasks outlive the turn that spawned them — so it
        renders whether or not a turn is active; blocks leave when the registry
        snapshot no longer lists them as running (finished/killed). Rendering
        is pure and unconditional; whether it is on screen at all is the
        expanded-chip decision in `_chip_panel_rows`.

        Each block self-labels, so there is no group header; the 12-hex task id
        stays off the row too — the panel's row selection (and the kill it
        arms) addresses a task positionally, the completion notice carries the
        id alongside the austere:// URI, and on the row it was crowding out
        the label, which is what tells two of them apart. Selection marks the
        ● head row; the ⎿ action line belongs to it visually and needs no
        marker of its own.

        The tool count is the calls the subagent has STARTED so far. The
        completion block's cost line counts the calls its model emitted, so a
        run cut off mid-batch (timeout, kill) can end above the number that
        stops here — the two are the same measure of progress, not an identity.
        """
        panel = self._running_subagent_rows()
        if not panel:
            return []
        name = display_tool_name("explore")
        width = get_console().width
        avail = max(1, width - OUTPUT_MARGIN_COLUMNS)
        rows: list[list[tuple[str, str]]] = []
        for index, row in enumerate(panel):
            if index:
                rows.append([])  # concurrent subagents read as separate blocks
            selected = index == selected_index
            hint = _KILL_CONFIRM_HINT if selected and confirm_task_id == row.task_id else ""
            trailing = [*_tool_count_segments(row.tool_calls), format_turn_duration(row.elapsed_seconds)]
            head = _live_head(name, row.task_brief, trailing, max(1, avail - 2 - len(hint)))
            fragments: list[tuple[str, str]] = [
                ("class:toolbar.cursor", f"{GLYPHS['menu_cursor']} ") if selected else ("", "  "),
                # Each subagent breathes on its own clock, so the pulse says
                # how long THIS one has been running, like the tool tail's.
                _pulse_bullet_fragment(row.elapsed_seconds),
                ("", " "),
                ("class:toolbar.tool.line", head),
            ]
            if hint:
                fragments.append(("class:toolbar.hint", hint))
            rows.append(fragments)
            if row.latest_action:
                action = f"{GLYPHS['sub_item']} {format_subagent_action(row.latest_action)}"
                rows.append([("", "      "), ("class:toolbar.tool.line", truncate(action, max(1, width - 6)))])
        return rows

    def _task_panel_rows(self) -> list[list[tuple[str, str]]]:
        """Pinned task list rendered above the input; empty when there are none.

        Carries the same left margin as committed transcript blocks so the panel
        aligns with the rest of the output instead of hugging the left edge.
        """
        panel = self._status.get("task_panel") or ()
        if not panel:
            return []
        margin = " " * OUTPUT_MARGIN_COLUMNS
        # Preserve the task list's natural order. Only when the roster overflows
        # the row cap do completed tasks get folded away — dropping the
        # earliest-completed ones first so the remaining tasks keep their
        # relative order and unfinished work stays visible.
        max_rows = _TASK_PANEL_MAX_ROWS
        if len(panel) <= max_rows:
            visible = list(panel)
        else:
            drop = len(panel) - max_rows
            visible = []
            for row in panel:
                if drop > 0 and row.status == "completed":
                    drop -= 1
                    continue
                visible.append(row)
            visible = visible[:max_rows]
        # margin + indent + "✓ " — where a subject starts, so it clips against
        # what is actually left of the line (the subject is model-authored and
        # uncapped, and this region does not wrap).
        subject_indent = OUTPUT_MARGIN_COLUMNS + len(_TASK_PANEL_INDENT) + _TASK_PANEL_GLYPH_CELLS + 1
        subject_room = max(1, get_console().width - subject_indent)
        rows: list[list[tuple[str, str]]] = []
        for row in visible:
            style, glyph = _TASK_PANEL_GLYPHS.get(row.status, ("class:toolbar.status", GLYPHS["pending"]))
            if row.status == "in_progress":
                subject_style = "class:toolbar.value"
            elif row.status == "completed":
                subject_style = "class:toolbar.status strike"
            else:
                subject_style = "class:toolbar.status"
            rows.append(
                [
                    ("", margin + _TASK_PANEL_INDENT),
                    (style, f"{glyph} "),
                    (subject_style, truncate(row.subject, subject_room)),
                ]
            )
        remaining = len(panel) - len(visible)
        if remaining > 0:
            rows.append([("", margin + _TASK_PANEL_INDENT), ("class:toolbar.status", f"+{remaining} more")])
        return rows

    def _bottom_toolbar(self):
        approval = self.approval_mode_label()
        mode_style = _APPROVAL_MODE_STYLE.get(approval, "class:toolbar.mode.manual")
        sep = ("class:toolbar.sep", LABEL_SEP)
        toolbar: list[tuple[str, str]] = [
            # 2-col left inset so the row aligns under the banner and never
            # touches the terminal edge (the right keeps its own gap below).
            ("", "  "),
            # Mode leads, color-coded by autonomy; the model trails in a dim
            # gray so the mode — the thing the user toggles — carries the eye.
            (mode_style, approval),
            ("", "   "),
            ("class:toolbar.model", str(self._status.get("model", ""))),
            sep,
            ("class:toolbar.model", str(self._status.get("reasoning", "default"))),
        ]
        # Live query (like approval_mode_label): plan mode persists across
        # turns, so the chip must track the session, not the last apply_status.
        if self._plan_mode_active():
            toolbar += [sep, ("class:toolbar.value", "plan")]
        # Background chips sit before the context gauge, so their width is part
        # of `used` below and the gauge's existing degradation ladder absorbs
        # the pressure. They get no ladder of their own: the whole segment is
        # ~24 columns at its widest, and it reports work the user started and
        # can still act on, which outranks a budget indicator that already
        # knows how to shrink.
        panel_state = self._panel_state()
        for key, count in self._background_chips():
            style = "class:toolbar.chip.focused" if key == panel_state.focused_chip else "class:toolbar.chip"
            toolbar += [sep, (style, count_phrase(count, key))]
        if panel_state.expanded_chip is not None:
            # The modal panel replaced the input box, so the status row is the
            # one place left to say how to drive it.
            toolbar += [sep, ("class:toolbar.hint", _PANEL_KEYS_HINT)]
        status = self._context_status()
        # No budget to measure against (headless, or before the first step):
        # bail out before the terminal-size ioctl, there is nothing to place.
        if status.compact_at_tokens <= 0:
            return toolbar
        target_width = max(0, shutil.get_terminal_size((80, 24)).columns - _CONTEXT_STATUS_RIGHT_PADDING)
        used = sum(get_cwidth(fragment) for _style, fragment in toolbar)
        # The status Window is height=1 with wrap_lines=False (see input_app),
        # so an over-long row is CLIPPED, not wrapped: a gauge that does not fit
        # would render with its percentage sheared off — a bar with no scale.
        # Degrade instead: full gauge → percentage only → drop the indicator.
        for with_gauge in (True, False):
            context = _context_status_fragments(
                status.context_tokens,
                status.compact_at_tokens,
                status.context_overflow_tokens,
                gauge=with_gauge,
            )
            gap = target_width - used - sum(get_cwidth(fragment) for _style, fragment in context)
            if gap >= _CONTEXT_STATUS_MIN_GAP:
                toolbar += [("", " " * gap), *context]
                break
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
        erase_when_done: bool = True,
        show_hint: bool = True,
        cancel_hint: str = "cancel",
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


def _spinner_frame(elapsed: float) -> str:
    return _SPINNER_FRAMES[int(elapsed / _SPINNER_PERIOD) % len(_SPINNER_FRAMES)]


def _execution_row(label: str, elapsed: float) -> list[tuple[str, str]]:
    frame = _spinner_frame(elapsed)
    sep = LABEL_SEP
    # Capitalize the leading word (working → Working) without touching the rest.
    label = label[:1].upper() + label[1:]
    text = f"{label}{sep}{format_turn_duration(elapsed)}{sep}Esc stop"
    # The turning glyph stays a dim anchor; a soft light sweeps the text beside
    # it, the same shimmer the read-only batch tally uses.
    return [
        ("class:toolbar.spinner", f"{frame} "),
        *_shimmer_fragments(text, elapsed),
    ]


# Read-batch tally shimmer: a soft light drifts left→right across the tally line
# to signal "reads in progress". Brightness is a continuous RGB interpolation
# between a dim base and a light peak, with a wide raised-cosine falloff — a
# gentle glow, not a hard bright point. The whole line stays readable at base.
# Both endpoints come from PALETTE, same as the pulse below.
_SHIMMER_SPEED = 9.0  # band travel, characters per second (float center = sub-char drift)
_SHIMMER_WIDTH = 8.0  # glow half-width in chars; larger = softer, wider falloff
_SHIMMER_TAIL = 14  # dwell past the right edge before the glow loops back
_SHIMMER_BASE_RGB = tuple(Color.parse(PALETTE["shimmer_base"]).get_truecolor())  # dim readable base
_SHIMMER_PEAK_RGB = tuple(Color.parse(PALETTE["shimmer_peak"]).get_truecolor())  # soft warm light at the glow center


def _shimmer_fragments(text: str, elapsed: float) -> list[tuple[str, str]]:
    if not text:
        return []
    center = (elapsed * _SHIMMER_SPEED) % (len(text) + _SHIMMER_TAIL)
    frags: list[tuple[str, str]] = []
    for index, char in enumerate(text):
        distance = abs(index - center)
        # Raised-cosine bell: 1 at the center, easing smoothly to 0 at ±width.
        intensity = 0.5 * (1.0 + math.cos(math.pi * distance / _SHIMMER_WIDTH)) if distance < _SHIMMER_WIDTH else 0.0
        r, g, b = (
            round(base + intensity * (peak - base))
            for base, peak in zip(_SHIMMER_BASE_RGB, _SHIMMER_PEAK_RGB, strict=True)
        )
        frags.append((f"fg:#{r:02x}{g:02x}{b:02x}", char))
    return frags


# Live command bullet: a ● that pulses (fades dim↔bright) while a command runs,
# signaling "in progress" before the transcript commits a green/red bullet on
# completion. A sine over time gives a smooth breathing glow in the tool hue.
# The crest is the theme's tool color and the trough a dimmed copy of it, so the
# pulse tracks PALETTE["tool"] instead of drifting from a hardcoded literal.
_PULSE_PERIOD = 1.1  # seconds per full dim→bright→dim breath
_PULSE_DIM = 0.45  # trough brightness as a fraction of the crest
_PULSE_PEAK_RGB = tuple(Color.parse(PALETTE["tool"]).get_truecolor())  # crest = tool hue
_PULSE_BASE_RGB = tuple(round(channel * _PULSE_DIM) for channel in _PULSE_PEAK_RGB)  # dimmed trough


def _pulse_bullet_fragment(elapsed: float) -> tuple[str, str]:
    intensity = 0.5 * (1.0 - math.cos(2.0 * math.pi * elapsed / _PULSE_PERIOD))
    r, g, b = (
        round(base + intensity * (peak - base)) for base, peak in zip(_PULSE_BASE_RGB, _PULSE_PEAK_RGB, strict=True)
    )
    return (f"fg:#{r:02x}{g:02x}{b:02x}", GLYPHS["response_prefix"])


def _read_batch_rows(view: ReadBatchView, elapsed: float) -> list[list[tuple[str, str]]]:
    # Live overlay for an in-flight read-only batch, sitting above the spinner.
    # Up to four rows: the running "2b" tally (Read 6 files · Search 3 patterns ·
    # Git 2 commands) with a light sweeping across it, the latest ≤2 ops in
    # detail under a ⎿ branch, then a "+N more" footer for older ops already
    # folded into the tally. All carry the transcript margin so they align with
    # committed blocks. Ephemeral — replaced by a one-line 2b when the batch
    # commits.
    #
    # The tally row leads with a pulsing ● (same gutter as the web/bash live
    # tail): ● + space = OUTPUT_MARGIN_COLUMNS, so the tally text still lines up
    # with the ⎿-branched op rows below. The committed 2b keeps the plain margin
    # (no bullet) — the pulse signals "reads in flight", quiet history doesn't.
    margin = " " * OUTPUT_MARGIN_COLUMNS
    sep = LABEL_SEP
    branch = GLYPHS["sub_item"]
    tally = sep.join(
        f"{read_only_tally_verb(label, past=False)} {count_phrase(count, read_only_tally_noun_key(label))}"
        for label, count in view.summary
    )
    head_gutter = [_pulse_bullet_fragment(elapsed), ("", " ")]
    rows: list[list[tuple[str, str]]] = [[*head_gutter, *_shimmer_fragments(tally, elapsed)]]
    for op in view.recent:
        rows.append([("", margin), ("class:toolbar.status", f"{branch} {op}")])
    if view.overflow > 0:
        # Align under the ⎿-branched op text (branch glyph + space = 2 cells).
        rows.append([("", margin), ("class:toolbar.status", f"  +{view.overflow} more")])
    return rows


def _web_activity_rows(view: WebActivityView, elapsed: float) -> list[list[tuple[str, str]]]:
    # Live overlay for an in-flight web_search/web_fetch: a pulsing ● (like the
    # bash live tail) plus the activity line drawn with the same left→right
    # shimmer as the read-only tally, signaling the network call is running. The
    # transcript later commits a solid green/red ● in the same gutter. Ephemeral.
    head_gutter = [_pulse_bullet_fragment(elapsed), ("", " ")]
    return [[*head_gutter, *_shimmer_fragments(view.label, elapsed)]]


def _live_head(name: str, label: str, trailing: Sequence[str], avail: int) -> str:
    """`<Name> · <label> · <trailing…>`, clipped to `avail` display cells.

    The trailing segments — the clock, the tool count, the `output` filler — are
    short and are the point of the head, so they are RESERVED: an over-long
    `label` is what gives way. Clipping the joined string from the right instead
    would drop the clock exactly when the head is crowded, and the label is
    always model-authored prose of no bounded length (a bash explanation, a
    subagent's task summary).

    Shared by the live tool tail and the expanded background groups: they show
    the same three fields and must show them the same way.
    """
    sep = LABEL_SEP
    head = sep.join([name, *trailing])
    if label:
        # 预算与裁剪同尺：room 按 rich cell_len 计，与 truncate 的度量一致——
        # 两库混用时依赖升级可能差出一个 cell。
        room = avail - cell_len(head) - cell_len(sep)
        # Newlines collapse: one line.
        clipped = truncate(" ".join(label.split()), room) if room > 0 else ""
        if clipped:
            head = sep.join([name, clipped, *trailing])
    # Backstop for a terminal too narrow for even the name and the trailing bits.
    return truncate(head, avail)


def _tool_count_segments(count: int) -> list[str]:
    """The running `N tools` head segment, or nothing at 0.

    The live tail (sync explore, counted off its output stream) and the expanded
    `subagent` group (background explore, pulled from the registry) must word the
    same running count identically — that sameness is the whole point of the two
    surfaces sharing a shape. 0 is the beat before the subagent's first tool
    call and says nothing worth a segment.
    """
    return [count_phrase(count, "tool")] if count > 0 else []


def _clamped_command_lines(command: str, max_lines: int) -> list[str]:
    # Render the running identifier line through the SAME ClampedCommand
    # primitive the committed transcript uses, at the SAME available width, with
    # the SAME line budget and via the SAME console — so it wraps and truncates
    # identically, even on a narrow terminal or with wide characters. Extracting
    # the rendered text guarantees the live→committed handoff is byte-for-byte,
    # no reflow.
    console = get_console()
    inner = max(1, console.width - _COMMITTED_COMMAND_INSET)
    options = console.options.update(width=inner, max_width=inner)
    lines = console.render_lines(ClampedCommand(command, max_lines=max_lines), options, pad=False)
    return ["".join(segment.text for segment in line).rstrip() for line in lines]


def _tool_tail_rows(tail: ToolTail, elapsed: float) -> list[list[tuple[str, str]]]:
    # Mirror the committed merged-result grammar so the live→committed handoff
    # never reflows: a pulsing ● + tool name in the head, the running command on
    # its own line (col 4, width-matched to the transcript), then output hung
    # under a ⎿ at the SAME column (col 4). The transcript later replaces the
    # pulse ● with a solid green/red bullet in place. stdout and stderr render
    # identically — no "[stderr]" marker, no distinct color.
    #
    # `elapsed` is THIS TOOL's clock, not the turn's: the question a running
    # command raises is how long IT has been going, and the spinner row below
    # already answers the other one.
    branch = GLYPHS["sub_item"]
    width = get_console().width
    # Neither an identifier line nor a head suffix (non-merged streaming tool):
    # keep the legacy `<tool> · output` head so a box whose head would otherwise
    # be the bare tool name still says what it is showing.
    said_what = bool(tail.command or tail.head_suffix)
    head = _live_head(
        display_tool_name(tail.name),
        tail.head_suffix,
        ([] if said_what else ["output"]) + _tool_count_segments(tail.tool_calls) + [format_turn_duration(elapsed)],
        max(1, width - OUTPUT_MARGIN_COLUMNS),
    )
    head_gutter = [_pulse_bullet_fragment(elapsed), ("", " ")]

    rows: list[list[tuple[str, str]]] = [[*head_gutter, ("class:toolbar.tool.line", head)]]
    if tail.command:
        # The identifier lives on its own line(s) so the ⎿ below hangs under it
        # like the committed block. The line budget comes from the renderer that
        # owns the committed block, so the two cannot disagree.
        for command_line in _clamped_command_lines(tail.command, get_renderer(tail.name).live_context_max_lines):
            rows.append([("", "    "), ("class:toolbar.tool.line", command_line)])

    # An exploration streams its sub-run's TOOL CALLS, not raw output — the only
    # live stream that does — so its lines take the same grammar the main agent
    # gives its own reads. Gated on the tool, never on the line's shape: another
    # tool's stdout may legitimately contain the same glyph.
    subagent_trail = tail.name == SUBAGENT_TOOL_NAME
    for index, line in enumerate(tail.lines):
        if subagent_trail:
            line = format_subagent_action(line)
        # Raw output is ONE block: the ⎿ connector at col 4 on its first line,
        # continuations aligned two cells in (col 6). A sub-run's lines are not
        # one block — each is a separate tool call — so each carries its own
        # connector, the shape the read overlay and the expanded `subagent`
        # group already give those very calls. Neither has a length bound, so both clip like
        # the rest of the region rather than dying at the edge.
        if subagent_trail or index == 0:
            rows.append([("", "    "), ("class:toolbar.tool.line", truncate(f"{branch} {line}", width - 4))])
        else:
            rows.append([("", "      "), ("class:toolbar.tool.line", truncate(line, width - 6))])
    return rows


def _option_id(option: dict[str, object]) -> str:
    return str(option.get("id") or "").strip()


def _option_label(option: dict[str, object]) -> str:
    label = str(option.get("label") or "").strip()
    description = str(option.get("description") or "").strip()
    if description:
        return f"{label}{LABEL_SEP}{description}"
    return label


def _answer_text(options: list[dict[str, object]], selected_ids: list[str], custom: str) -> str:
    labels = {str(option.get("id") or "").strip(): str(option.get("label") or "").strip() for option in options}
    parts = [labels.get(option_id, option_id) for option_id in selected_ids if option_id]
    if custom:
        parts.append(f"自定义：{custom}")
    return "；".join(part for part in parts if part)


def _is_bash_approval_invocation(invocation: ToolInvocation) -> bool:
    if invocation.tool_name not in {"bash", "shell"}:
        return False
    command = invocation.arguments.get("command")
    return isinstance(command, str) and bool(command.strip())


# Rows the select menu needs below the panel (title, choices, hint, blanks)
# plus a cushion — a header taller than this leaves the viewport and must fall
# back to a scrollback print so it can be reviewed by scrolling.
_APPROVAL_MENU_OVERHEAD_ROWS = 12

# Tools whose post-approval ok line suppresses the change detail because "the
# approval panel already showed it". With a transient panel that trace would
# vanish, so the reviewed panel is committed to scrollback on accept instead.
_APPROVAL_RECORD_DETAIL_TOOLS = frozenset({"write_file", "update_file", EXIT_PLAN_MODE_TOOL})


def _print_approval_panel(console: AustereConsole, panel: RenderableType, bullet_style: str | None) -> None:
    """Print the approval panel with its ● title bullet in the margin gutter."""
    if bullet_style is not None:
        console.print(panel, marker=GLYPHS["response_prefix"], marker_style=bullet_style)
    else:
        console.print(panel)


def _approval_panel_header(panel: RenderableType, bullet_style: str | None) -> AnyFormattedText | None:
    """Render the approval panel for the dynamic select region.

    Returns None when there is no dynamic region (non-tty) or the panel does
    not fit the viewport together with the menu — callers print it to
    scrollback then.
    """
    if not sys.stdin.isatty():
        return None
    console = get_console()
    with console.capture() as capture:
        _print_approval_panel(console, panel, bullet_style)
    ansi = capture.get()
    if ansi.count("\n") > console.size.height - _APPROVAL_MENU_OVERHEAD_ROWS:
        return None
    return ANSI(ansi.rstrip("\n"))


def _print_approval_decision(
    invocation: ToolInvocation,
    panel: RenderableType,
    *,
    panel_bullet_style: str | None,
    approved: bool,
    panel_in_scrollback: bool,
    revising: bool = False,
) -> None:
    """Commit the durable trace of the approval to scrollback.

    The interaction itself (panel + menu) is transient; what the transcript
    keeps is the call block — held since TOOL_CALL_STARTED — with the decision
    on its head line, and for write tools accepted off a transient panel, the
    reviewed change detail, since the post-approval result line only reports
    ok.

    `revising` (exit_plan_mode feedback) is not a real cancel: the agent will
    rewrite the plan and resubmit, so the held call block is dropped with no
    `… · canceled` trace between the two attempts.
    """
    sep = LABEL_SEP
    if not approved:
        # The TOOL_DENIED event that follows would only repeat this record.
        suppress_next_denied_trace(invocation.tool_name, invocation.arguments)
    if revising:
        discard_deferred_tool_call()
        return
    # A plain approval is silent (the call block is the record; a write's diff
    # commits below). Only a denial ("canceled") or a safety verdict the human
    # overrode is loud enough to note.
    note = Text()
    if not approved:
        note.append("canceled", style="warning")
    review = invocation.safety_review
    verdict: tuple[str, str] | None = None
    if review is not None:
        if review.unavailable:
            verdict = ("safety review unavailable", "muted")
        elif review.verdict == SafetyVerdict.DANGEROUS:
            verdict = ("dangerous", "danger")
        elif review.verdict == SafetyVerdict.UNCERTAIN:
            verdict = ("uncertain", "warning")
    if verdict is not None:
        if note.plain:
            note.append(sep, style="muted")
        note.append(verdict[0], style=verdict[1])
    if approved and invocation.tool_name in _APPROVAL_RECORD_DETAIL_TOOLS and hold_deferred_call_note(note):
        # Fast write tools: keep the block held so the completion handler prints
        # one merged line (bare call head, no "accepted" ceremony) instead of
        # two near-identical neighbors. The reviewed detail commits now.
        if not panel_in_scrollback:
            print_tool_renderable(panel, bullet_style=panel_bullet_style)
        return
    if approved and hold_execution_call(note):
        # Merged-execution tools (bash/shell): the approval panel is already
        # the reviewed record; the command stays in the live toolbar while it
        # runs and the completion prints one merged block with the decision
        # note folded into its head.
        return
    renderer = get_renderer(invocation.tool_name)
    # suppress_call tools (web_search/web_fetch) never print a generic
    # "approval · <tool>" line: a plain approval is SILENT (the result block
    # below is the whole record), and a cancel commits the tool's OWN head
    # (WebSearch · "query") led by a red ● — the same block shape as a result,
    # not an approval-flavored line. Only a surfaced safety verdict falls back
    # to the standalone line. Other tools keep their degenerate-fallback record.
    if renderer.suppress_call and verdict is None:
        if not approved:
            # The tool's own head (WebSearch · "query"), led by a red ● and
            # tagged "canceled" — the query rides the approval title suffix, so
            # no misleading result count (nothing ran).
            ctx = ToolRenderContext(name=invocation.tool_name, arguments=invocation.arguments)
            head = Text()
            head.append(display_tool_name(invocation.tool_name), style="label.tool")
            suffix = renderer.approval_title_suffix(ctx)
            if suffix:
                head.append(sep, style="muted")
                head.append(suffix, style="label.tool")
            head.append(sep, style="muted")
            head.append("canceled", style="warning")
            print_tool_renderable(head, bullet_style="danger")
        return
    silent_approve = approved and not note.plain and renderer.suppress_call
    # A canceled deferred flush leads with a red ● (the "canceled" note rides
    # the head), matching the cancel bullet on the suppress_call and standalone
    # records below.
    flush_bullet = "danger" if not approved else None
    if not flush_deferred_tool_call(note, bullet_style=flush_bullet) and not silent_approve:
        # Standalone decision record (approval requested outside the event flow):
        # a cancel is a compact record led by a red ● (the bullet says
        # "canceled", so the word is dropped); a safety verdict rides the line.
        line = Text()
        line.append("approval", style="label.tool")
        line.append(sep, style="muted")
        line.append(display_tool_name(invocation.tool_name), style="label.tool")
        bullet_style: str | None = None
        if not approved:
            bullet_style = "danger"
            if verdict is not None:
                line.append(sep, style="muted")
                line.append(verdict[0], style=verdict[1])
        elif note.plain:
            line.append(sep, style="muted")
            line.append_text(note)
        print_tool_renderable(line, bullet_style=bullet_style)
    if approved and not panel_in_scrollback and invocation.tool_name in _APPROVAL_RECORD_DETAIL_TOOLS:
        print_tool_renderable(panel, bullet_style=panel_bullet_style)


def _is_dangerous_safety_review(review: SafetyReviewResult | None) -> bool:
    return review is not None and review.verdict == SafetyVerdict.DANGEROUS


def _safety_review_line(review: SafetyReviewResult | None) -> Text | None:
    if review is None:
        return None
    line = Text()
    if review.unavailable:
        line.append("safety review unavailable", style="muted")
        if review.unavailable_reason:
            line.append(f" — {review.unavailable_reason}", style="muted")
        return line
    truncated_suffix = f"{LABEL_SEP}truncated command" if review.truncated else ""
    if review.verdict == SafetyVerdict.DANGEROUS:
        style = "danger"
        line.append(f"safety review{LABEL_SEP}DANGEROUS{truncated_suffix}", style=style)
    elif review.verdict == SafetyVerdict.UNCERTAIN:
        style = "warning"
        line.append(f"safety review{LABEL_SEP}uncertain{truncated_suffix}", style=style)
    else:
        return None
    if review.reason:
        line.append(f" — {review.reason}", style=style)
    if review.categories:
        line.append("\n")
        line.append(f"categories{LABEL_SEP}{', '.join(review.categories)}", style=style)
    if review.evidence:
        line.append("\n")
        line.append(f"evidence{LABEL_SEP}", style=style)
        line.append(review.evidence, style="muted")
    return line


def _format_bash_approval_prefix_label(pattern: str) -> str:
    pattern = " ".join(pattern.strip().split())
    if pattern.endswith(" *"):
        return pattern[:-2].strip()
    return pattern


def _run_selection_label(run: RunRow) -> str:
    summary = f"{LABEL_SEP}{run.summary[:70]}" if run.summary else ""
    return f"{run.run_id[:8]}{LABEL_SEP}{run.status}{LABEL_SEP}{_format_time(run.updated_at)}{summary}"


def _format_time(ts: float) -> str:
    if ts <= 0:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _context_status_fragments(
    context_tokens: object,
    context_limit_tokens: object,
    overflow_tokens: object = 0,
    *,
    gauge: bool = True,
) -> list[tuple[str, str]]:
    """Render the context gauge: a continuous rule whose head is 'used'.

    No standing label — the gauge plus its percentage is the whole indicator.
    The percentage takes the level's own style rather than a fixed bright
    white, so the brightest thing on the row is never a 1% reading.

    `gauge=False` returns the percentage alone, for terminals too narrow to
    fit the track (see the degradation ladder in `_bottom_toolbar`).
    """
    used = _coerce_nonnegative_int(context_tokens)
    limit = _coerce_nonnegative_int(context_limit_tokens)
    overflow = _coerce_nonnegative_int(overflow_tokens)
    if limit <= 0:
        return []
    ratio = used / limit
    level = _context_status_level(ratio, overflow)
    cells = _CONTEXT_GAUGE_CELLS
    # The reading and the track are two views of one number and must never
    # contradict each other, so both clamp on the same three branches. Rounding
    # alone breaks it at BOTH ends: 500/180_000 lights a cell but rounds to 0%,
    # and 995/1000 rounds to 100% while the track still holds a cell back.
    # "100%" is also the only signal that compaction has actually fired — an
    # amber 100% that has NOT compacted would make that unreadable.
    if not used:
        filled, pct = 0, 0
    elif ratio >= 1:
        filled, pct = cells, min(999, round(ratio * 100))
    else:
        # Ceil so any real usage lights the first cell; hold back the last cell
        # and the last percent so "nearly there" never renders as "there".
        filled = min(cells - 1, math.ceil(ratio * cells))
        pct = min(99, max(1, round(ratio * 100)))
    if not gauge:
        return [(f"class:toolbar.ctx.{level}", f"{pct}%")]
    # A full empty track at 0% is intentional — it keeps the block's width
    # constant, so the right-aligned indicator never jumps sideways as usage
    # crosses 1%. (The old code drew nothing at 0% because a row of hollow ▱
    # read as unticked checkboxes; a plain rule does not have that problem.)
    return [
        (f"class:toolbar.ctx.{level}", GLYPHS["gauge_filled"] * filled),
        ("class:toolbar.ctx.empty", GLYPHS["gauge_empty"] * (cells - filled)),
        (f"class:toolbar.ctx.{level}", f" {pct}%"),
    ]


def _context_status_level(ratio: float, overflow_tokens: int) -> str:
    # The denominator is the COMPACTION TRIGGER (token_budget *
    # compact_threshold), not the model's hard limit — 100% means "compaction
    # fires", not "context blown". So red is reserved for the point where
    # content actually starts being dropped or summarized; anything lower would
    # leave the row red through the back half of every long session and train
    # the eye to ignore it.
    #
    # `overflow_tokens > 0` is subsumed by `ratio >= 1` today: both are measured
    # against the same int(token_budget * compact_threshold), so overflow
    # implies the ratio already crossed. It stays as insurance in case those two
    # budgets ever diverge — do not "simplify" it away without re-checking that.
    if overflow_tokens > 0 or ratio >= 1:
        return "danger"
    if ratio >= 0.75:
        return "warn"
    return "calm"


def _coerce_nonnegative_int(value: object) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    return max(0, number)
