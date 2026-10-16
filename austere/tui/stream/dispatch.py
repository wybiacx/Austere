"""Event dispatch for v2 typed events.

调用顺序：
- `on_event_v2(event)` 是 GraphEngine 的事件回调。
- 流类事件（THINKING_DELTA / TEXT_DELTA）走 DisplayManager。
- 其它事件先 `display.hide()` 提交当前 Live，再用 Rich Console 渲染。
- CONTENT 故意不渲染（参见 LLMNode：流式后还会汇总一份完整文本，重复打印会双倍）。

本模块只留分发入口、流式与节点/运行生命周期这三类「不属于任何一个工具」的
handler；工具生命周期在 `tool_events`，通知气泡在 `notifications`，turn 标记在
`turn`。
"""

from __future__ import annotations

from rich.text import Text

from austere.app.frontend import Event, EventKind
from austere.tui import messages
from austere.tui.blocks import block
from austere.tui.console import get_console
from austere.tui.display import get_display, reset_display_for_turn
from austere.tui.layout import LABEL_SEP, section_rule
from austere.tui.screens.replay import print_user_message
from austere.tui.stream.call_blocks import (
    _flush_interrupted_call_block,
    _flush_interrupted_read_calls,
    flush_deferred_tool_call,
)
from austere.tui.stream.commit import print_tool_renderable
from austere.tui.stream.notifications import (
    _on_background_task_killed,
    _on_background_task_notified,
    _on_reminder_notified,
    _on_subagent_task_notified,
)
from austere.tui.stream.read_batch import _flush_read_only_batch
from austere.tui.stream.retained import finish_retained_tools
from austere.tui.stream.state import get_event_stream_state
from austere.tui.stream.tool_events import (
    _flush_explore_spawn_batch,
    _on_approval_required,
    _on_policy_decided,
    _on_safety_reviewed,
    _on_tool_call_completed,
    _on_tool_call_started,
    _on_tool_denied,
    _on_tool_invocation_unknown,
    _on_tool_output_delta,
)
from austere.tui.stream.turn import _on_turn_finished


def on_event_v2(event: Event) -> None:
    handler = _HANDLERS.get(event.kind)
    if handler is None:
        return
    # Only spawns that are ADJACENT in one tool batch fold together, so anything
    # else reaching the transcript seals the batch first. Every tool audit
    # payload carries "name", so this catches the interleaving tool as well as
    # the text/lifecycle events. explore's own events keep the batch open — with
    # one exception: a spawn returns a task id without ever streaming (its sub-run
    # gets a fresh context and no parent stream sink), so an output delta means a
    # SYNC exploration is running, and waiting out its whole run before committing
    # the spawns that preceded it would strand them for minutes.
    if get_event_stream_state().explore_spawn_batch and (
        event.payload.get("name") != "explore" or event.kind is EventKind.TOOL_OUTPUT_DELTA
    ):
        _flush_explore_spawn_batch()
    handler(event)


def reset_event_stream_v2() -> None:
    get_event_stream_state().reset_turn()
    reset_display_for_turn()


def commit_pending_tool_blocks(*, turn_over: bool = False) -> None:
    """Seal every block the stream is still holding: the held call block, the
    explore spawn fold, the read-only batch.

    Anything that prints to the transcript WITHOUT going through on_event_v2 —
    replay's user prompt / approved plan / summary blocks — must call
    this first, or a held block lands below it (and, across a turn boundary,
    below the next turn's prompt).

    Commits in the order the calls ran: tool calls are sequential, so a held
    block always belongs to a call that STARTED after every buffered spawn had
    completed. The two coexist through explore's own STARTED (the one event that
    does not seal the fold), which is exactly what an unfinished batch leaves
    behind. The read batch cannot coexist with either — an explore STARTED
    flushes it, and any non-explore event seals the fold first.

    `turn_over` marks the held block as interrupted instead of committing it
    plainly (see _flush_interrupted_call_block). It rides this function, in the
    held block's own slot, so that ordering still holds: the interrupted block
    belongs BELOW the spawns that finished before its call started, and
    flushing it ahead of them would invert the transcript.
    """
    _flush_explore_spawn_batch()
    if turn_over:
        _flush_interrupted_read_calls()
        _flush_interrupted_call_block()
    else:
        flush_deferred_tool_call()
    _flush_read_only_batch()
    if turn_over:
        finish_retained_tools()
        get_event_stream_state().reviewed_writes.clear()


def flush_event_stream_v2() -> None:
    commit_pending_tool_blocks(turn_over=True)
    # Buffered text must settle its leading gap before the tail state is cleared.
    get_display().hide()
    # Commit the blank owed after a trailing tool line before reset() drops
    # the tail state — otherwise the turn-done marker glues onto it.
    get_display().flush_transcript_gap()
    get_display().reset()


# ── streaming ────────────────────────────────────────────────────────────────


def _on_text_delta(event: Event) -> None:
    text = event.payload.get("text", "")
    if not text:
        return
    _flush_read_only_batch()
    display = get_display()
    if event.node_id == "compact":
        # Compact output is internal context state. Keep the status rules visible,
        # but do not leak the generated summary into the user's transcript.
        return
    display.feed_markdown(text)


def _on_thinking_delta(_event: Event) -> None:
    # Reasoning text is deliberately not shown (too noisy, and some providers
    # never emit it); the status row's "thinking · Ns" is the progress signal.
    # Deliberately does NOT flush the read-only batch: hidden reasoning must not
    # seal it, so consecutive read steps fold into one committed 2b line. The
    # live overlay (if a batch is open) stays visible above the thinking spinner.
    get_display().show_thinking()


def _on_llm_retrying(event: Event) -> None:
    _flush_read_only_batch()
    mid_stream = event.payload.get("phase") == "mid_stream_after_delta"
    scrollback_has_attempt_text = False
    if mid_stream:
        # The retry layer discarded the partial attempt: drop the unflushed
        # stream tail instead of committing it as if it were final output.
        # Text already flushed into scrollback cannot be unprinted — the
        # notice wording owns up to it instead of claiming a full discard.
        scrollback_has_attempt_text = get_display().discard_stream()
    get_display().hide()
    delay = event.payload.get("delay_seconds")
    attempt = event.payload.get("attempt")
    max_retries = event.payload.get("max_retries")
    error_type = str(event.payload.get("error_type") or messages.text("stream.llm.retry.network_error"))
    try:
        delay_text = f"{float(delay):g}"
    except (TypeError, ValueError):
        delay_text = messages.text("stream.llm.retry.delay_soon")
    if mid_stream and scrollback_has_attempt_text:
        key = "stream.llm.retry.mid_stream_partial"
    elif mid_stream:
        key = "stream.llm.retry.mid_stream"
    else:
        key = "stream.llm.retry.unstable"
    detail = messages.text(key, delay=delay_text)
    text = Text("llm", style="label")
    text.append(LABEL_SEP, style="muted")
    text.append(messages.text("stream.llm.retry.label"), style="warning")
    text.append(LABEL_SEP, style="muted")
    text.append(f"{detail} {attempt}/{max_retries} ({error_type})", style="muted")
    print_tool_renderable(text)


def _on_llm_stream_interrupted(event: Event) -> None:
    _flush_read_only_batch()
    get_display().hide()
    message = (
        messages.text("stream.llm.parameter_rejection")
        if event.payload.get("request_rejection")
        else str(event.payload.get("message") or messages.text("stream.llm.interrupted.message"))
    )
    reason = str(event.payload.get("reason") or "")
    text = Text("llm", style="label")
    text.append(LABEL_SEP, style="muted")
    text.append(messages.text("stream.llm.interrupted.label"), style="warning")
    text.append(LABEL_SEP, style="muted")
    text.append(message, style="muted")
    if reason and reason != message:
        text.append(f" ({reason})", style="muted")
    print_tool_renderable(text)


# ── node lifecycle ───────────────────────────────────────────────────────────


def _on_node_started(event: Event) -> None:
    # Node boundaries deliberately do NOT seal the read-only batch. A ReAct round
    # is llm→tools, so sealing at llm-start / tools-completion would split a
    # multi-round read burst into one 2b line per round (the double `Git 1 command`
    # bug). Genuine boundaries seal instead — visible text (_on_text_delta), a
    # non-read tool (_on_tool_call_started), turn end (RUN_PAUSED/COMPLETED) —
    # plus the compact summary here, which prints its own rule and must not
    # straddle a pending batch.
    if event.node_id != "compact":
        return
    _flush_read_only_batch()
    get_display().hide()
    get_display().begin_screen()
    get_console().print(section_rule(f"compact{LABEL_SEP}{messages.text('stream.node.compact.summarizing')}"))


def _on_node_completed(event: Event) -> None:
    if event.node_id != "compact":
        return
    _flush_read_only_batch()
    get_display().hide()
    get_console().print(section_rule(f"compact{LABEL_SEP}{messages.text('stream.node.compact.done')}"))
    get_display().end_screen()


def _on_node_failed(event: Event) -> None:
    get_display().hide()
    _flush_interrupted_read_calls()
    _flush_read_only_batch()
    node = event.node_id or "node"
    err = str(event.payload.get("error", "") or "")
    body = Text(err or messages.text("stream.node.no_error_message"), style="body")
    head = Text.assemble(
        (f"node{LABEL_SEP}{node}", "label.tool"),
        (LABEL_SEP, "muted"),
        (messages.text("stream.node.failed"), "danger"),
    )
    get_console().print(block(head, body, form="rule_flush", rule_style="left_rule.danger"))


# ── run lifecycle ───────────────────────────────────────────────────────────


def _on_run_completed(_event: Event) -> None:
    _flush_interrupted_read_calls()
    _flush_read_only_batch()
    get_display().hide()


def _on_user_steered(event: Event) -> None:
    # Live only: replay renders the steer from its history message instead
    # (views._events_for_replay drops this event).
    text = event.payload.get("text")
    if not isinstance(text, str) or not text:
        return
    get_display().hide()
    commit_pending_tool_blocks()
    print_user_message(text, label=messages.text("stream.steer.label"))


# 注意：EventKind.CONTENT 不在此映射中。v2 LLMNode 在流式输出 TEXT_DELTA 之后
# 还会 emit CONTENT 携带完整文本作为汇总事件，TUI 已通过 TEXT_DELTA 渲染过，
# 再次渲染会重复。
_HANDLERS = {
    EventKind.TEXT_DELTA: _on_text_delta,
    EventKind.THINKING_DELTA: _on_thinking_delta,
    EventKind.LLM_RETRYING: _on_llm_retrying,
    EventKind.LLM_STREAM_INTERRUPTED: _on_llm_stream_interrupted,
    EventKind.TOOL_CALL_STARTED: _on_tool_call_started,
    EventKind.TOOL_CALL_COMPLETED: _on_tool_call_completed,
    EventKind.TOOL_OUTPUT_DELTA: _on_tool_output_delta,
    EventKind.TOOL_DENIED: _on_tool_denied,
    EventKind.TOOL_INVOCATION_UNKNOWN: _on_tool_invocation_unknown,
    EventKind.APPROVAL_REQUIRED: _on_approval_required,
    EventKind.POLICY_DECIDED: _on_policy_decided,
    EventKind.SAFETY_REVIEWED: _on_safety_reviewed,
    EventKind.NODE_STARTED: _on_node_started,
    EventKind.NODE_COMPLETED: _on_node_completed,
    EventKind.NODE_FAILED: _on_node_failed,
    EventKind.RUN_PAUSED: _on_run_completed,
    EventKind.RUN_COMPLETED: _on_run_completed,
    EventKind.TURN_FINISHED: _on_turn_finished,
    EventKind.BACKGROUND_TASK_NOTIFIED: _on_background_task_notified,
    EventKind.SUBAGENT_TASK_NOTIFIED: _on_subagent_task_notified,
    EventKind.BACKGROUND_TASK_KILLED: _on_background_task_killed,
    EventKind.REMINDER_DUE: _on_reminder_notified,
    EventKind.REMINDER_INVALIDATED: _on_reminder_notified,
    EventKind.USER_STEERED: _on_user_steered,
}
