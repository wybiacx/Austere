"""Event dispatch for v2 typed events.

调用顺序：
- `on_event_v2(event)` 是 GraphEngine 的事件回调。
- 流类事件（THINKING_DELTA / TEXT_DELTA）走 DisplayManager。
- 其它事件先 `display.hide()` 提交当前 Live，再用 Rich Console 渲染。
- CONTENT 故意不渲染（参见 LLMNode：流式后还会汇总一份完整文本，重复打印会双倍）。
"""

from __future__ import annotations

import json
import os
import random
from dataclasses import dataclass
from os import path as os_path
from typing import Any
from urllib.parse import urlparse

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.segment import Segment
from rich.text import Text

from austere.app.views import SubagentNoticeTask, WakeNoticeView, WakeTaskRow
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.implementations.subagent import SUBAGENT_TOOL_CALL_MARKER
from austere.tui.console import (
    OUTPUT_MARGIN_COLUMNS,
    OutputMargin,
    get_console,
    without_output_margin,
)
from austere.tui.display import ReadBatchView, WebActivityView, get_display, reset_display_for_turn
from austere.tui.layout import (
    READ_BATCH_RECENT_OPS,
    display_tool_name,
    format_elapsed,
    info_line,
    labeled_block,
    read_only_tally_noun,
    read_only_tally_verb,
    section_rule,
    status_line,
)
from austere.tui.theme import GLYPHS
from austere.tui.tool_renderers import (
    ToolRenderContext,
    get_renderer,
    is_explore_background_spawn,
    render_explore_spawn_batch,
    render_subagent_notice,
)

_READ_ONLY_BATCH_TOOLS = frozenset(
    {
        "read_file",
        "list_directory",
        "grep",
        "rg",
        "find_files",
        "file_info",
        "git_status",
        "git_log",
        "git_diff",
        "git_show",
        "git_refs",
    }
)
_PATH_GROUP_TOOLS = frozenset({"read_file", "file_info"})
_TOOL_OUTPUT_BOX_LINES = 6
_TOOL_OUTPUT_HEADER_LINES = 2
_TOOL_OUTPUT_RAW_LINE_LIMIT = 500


@dataclass
class _ReadOnlyToolCall:
    name: str
    arguments: dict[str, Any]
    display_arguments: dict[str, Any]
    status: str = "started"


@dataclass
class _ReadOnlyTreeItem:
    root: str
    name: str
    detail: str = ""


@dataclass
class _ToolOutputWindow:
    name: str
    lines: list[tuple[str, str]]
    omitted: int = 0
    pending_stream: str = "stdout"
    pending_text: str = ""
    # The running command, sourced from the held call block at first delta so
    # the live toolbar tail can show what is executing.
    command: str = ""
    # Head-line context from the same held block (bash: the explanation).
    head_suffix: str = ""
    # Tool calls seen in this tool's own output, counted at append time and
    # never decremented — the line buffer drops old lines, the tally must not.
    tool_calls: int = 0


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
    if _explore_spawn_batch and (event.payload.get("name") != "explore" or event.kind is EventKind.TOOL_OUTPUT_DELTA):
        _flush_explore_spawn_batch()
    handler(event)


def reset_event_stream_v2() -> None:
    _reset_read_only_batch()
    _explore_spawn_batch.clear()
    _reset_tool_output_windows()
    _reset_suppressed_write_result_details()
    _reset_deferred_call_block()
    _suppressed_denied_traces.clear()
    reset_display_for_turn()


def commit_pending_tool_blocks(*, turn_over: bool = False) -> None:
    """Seal every block the stream is still holding: the held call block, the
    explore spawn fold, the read-only batch.

    Anything that prints to the transcript WITHOUT going through on_event_v2 —
    replay's user prompt / approved plan / summary / eviction blocks — must call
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
        _flush_interrupted_call_block()
    else:
        flush_deferred_tool_call()
    _flush_read_only_batch()


def flush_event_stream_v2() -> None:
    commit_pending_tool_blocks(turn_over=True)
    # Commit the blank owed after a trailing tool line before reset() drops
    # the tail state — otherwise the turn-done marker glues onto it.
    get_display().flush_transcript_gap()
    get_display().reset()


def _defer_call_block(ctx: ToolRenderContext) -> None:
    global _deferred_call_block, _deferred_call_note
    _deferred_call_block = ctx
    _deferred_call_note = None


def _reset_deferred_call_block() -> None:
    global _deferred_call_block, _deferred_call_note
    _deferred_call_block = None
    _deferred_call_note = None


def hold_deferred_call_note(note: Text) -> bool:
    """Attach a decision note to the held call block without printing it yet.

    Used by fast write tools whose approved call and ok result would otherwise
    be two near-identical lines: the block stays held (note attached) and the
    completion handler prints one merged line. Returns False when nothing is
    held.
    """
    global _deferred_call_note
    if _deferred_call_block is None:
        return False
    _deferred_call_note = note
    return True


def _pop_deferred_call() -> tuple[ToolRenderContext | None, Text | None]:
    global _deferred_call_block, _deferred_call_note
    ctx, note = _deferred_call_block, _deferred_call_note
    _deferred_call_block = None
    _deferred_call_note = None
    return ctx, note


def flush_deferred_tool_call(note: Text | None = None, *, bullet_style: str | None = None) -> bool:
    """Commit the call block held since TOOL_CALL_STARTED to the transcript.

    STARTED fires before policy/safety/approval resolve, so the block is held
    until the authorization outcome is known and printed once, with `note`
    (accepted/canceled/auto approved/…) appended to its head line. A note
    already attached via hold_deferred_call_note is used when no explicit note
    is passed. `bullet_style` sets a far-left ● on the head (e.g. red on a
    cancel). Returns False when nothing was held — callers print a standalone
    trace then. Tools execute sequentially, so a single slot is enough.
    """
    ctx, held_note = _pop_deferred_call()
    if ctx is None:
        return False
    if note is None:
        note = held_note
    renderable = get_renderer(ctx.name).render_call(ctx)
    if note is not None and note.plain:
        renderable = _with_head_note(renderable, note)
    _print_tool_renderable(renderable, bullet_style=bullet_style)
    return True


def _flush_interrupted_call_block() -> None:
    """Commit a call block still held at turn end, marked as interrupted.

    A held block means TOOL_CALL_STARTED arrived and no outcome ever did. Once
    the turn is over that can only be an interruption: a process-level
    interrupt (KeyboardInterrupt skips TURN_FINISHED, so this flush is the only
    signal the turn ended), a crash, or a replayed run whose recorded call was
    cut off the same way. Committing it bare would print a long-running tool's
    head as if the call had simply happened — `Explore · <task>` with nothing
    saying it never finished. The user-stop path does not reach here: the tool
    node's cancel emits a real completion, which the frontend renders as the
    tool's own ended block.

    Called only from commit_pending_tool_blocks, which owns the commit order.
    """
    if _deferred_call_block is None:
        return
    note = Text()
    if _deferred_call_note is not None and _deferred_call_note.plain:
        # Keep the authorization decision that was already attached (a safety
        # verdict); the interruption is an additional fact, not a replacement.
        note.append_text(_deferred_call_note)
        note.append(f" {GLYPHS['label_sep']} ", style="muted")
    note.append("interrupted", style="danger")
    flush_deferred_tool_call(note, bullet_style="danger")


def discard_deferred_tool_call() -> bool:
    """Drop the held call block without committing any trace to scrollback.

    Used when an approval outcome is not a real decision to record — e.g.
    exit_plan_mode `feedback`, where the agent will rewrite the plan and
    resubmit, so no `… · canceled` line should land between the attempts.
    Returns True when a block was held.
    """
    ctx, _ = _pop_deferred_call()
    return ctx is not None


def hold_execution_call(note: Text | None = None) -> bool:
    """Authorization resolved for a merged-execution tool: keep its call block
    held through the whole run instead of committing it to scrollback.

    The identifier line (command / subagent task) surfaces in the live toolbar
    while running (an early entry into tool_output mode, so even a call that is
    silent for a long time stays visible AND says what it is doing) and the
    completion handler prints ONE merged block — head with the decision `note`
    and exit code folded in, identifier, output preview. Returns False when the
    held call is not a merged-execution tool — callers flush as before.
    """
    ctx = _deferred_call_block
    if ctx is None:
        return False
    renderer = get_renderer(ctx.name)
    if not renderer.is_merged_execution(ctx):
        return False
    if note is not None and note.plain:
        hold_deferred_call_note(note)
    get_display().show_tool_output_lines(
        ctx.name,
        [],
        command=renderer.live_context_line(ctx),
        head_suffix=renderer.live_head_suffix(ctx),
    )
    return True


def _with_head_note(renderable: RenderableType, note: Text) -> RenderableType:
    """Append ` · <note>` to the head line of a call block."""
    head: Text | None = None
    if isinstance(renderable, Text):
        head = renderable
    elif isinstance(renderable, Group):
        children = list(renderable.renderables)
        if children and isinstance(children[0], Text):
            head = children[0]
    if head is not None:
        head.append(f" {GLYPHS['label_sep']} ", style="muted")
        head.append_text(note)
    return renderable


def suppress_next_denied_trace(tool_name: str, arguments: dict[str, Any]) -> None:
    """Silence the TOOL_DENIED event that follows a canceled approval.

    The decision already printed on the call head ("… · canceled"); the
    denied observation's boilerplate reason would repeat it. Denials that
    never went through the approval dialog (policy deny, headless port) are
    not registered here and still print.
    """
    _suppressed_denied_traces.add(_tool_call_key(tool_name, arguments))


def _consume_suppressed_denied_trace(name: str, arguments: Any) -> bool:
    if not isinstance(arguments, dict):
        return False
    key = _tool_call_key(name, arguments)
    if key not in _suppressed_denied_traces:
        return False
    _suppressed_denied_traces.remove(key)
    return True


def suppress_next_write_result_detail(tool_name: str, arguments: dict[str, Any]) -> None:
    """Suppress the next live result detail after a human approval.

    The approval panel already showed the full change (diff / new content /
    reviewed plan), so the completion only needs a status line — printing the
    content again would double it in the transcript.
    """
    if tool_name not in _WRITE_RESULT_SUPPRESS_TOOLS:
        return
    _suppressed_write_result_details.add(_tool_call_key(tool_name, arguments))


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
    error_type = str(event.payload.get("error_type") or "network error")
    try:
        delay_text = f"{float(delay):g}"
    except (TypeError, ValueError):
        delay_text = "soon"
    if mid_stream and scrollback_has_attempt_text:
        detail = f"stream failed mid-response; text above is from a discarded attempt — restarting in {delay_text}s"
    elif mid_stream:
        detail = f"stream failed mid-response; restarting in {delay_text}s"
    else:
        detail = f"network unstable; retrying in {delay_text}s"
    text = Text("llm", style="label")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append("retry", style="warning")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append(f"{detail} {attempt}/{max_retries} ({error_type})", style="muted")
    _print_tool_renderable(text)


def _on_llm_stream_interrupted(event: Event) -> None:
    _flush_read_only_batch()
    get_display().hide()
    message = str(event.payload.get("message") or "model stream closed before completion")
    reason = str(event.payload.get("reason") or "")
    text = Text("llm", style="label")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append("interrupted", style="warning")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append(message, style="muted")
    if reason and reason != message:
        text.append(f" ({reason})", style="muted")
    _print_tool_renderable(text)


# ── tool lifecycle ───────────────────────────────────────────────────────────


def _on_tool_call_started(event: Event) -> None:
    get_display().hide()
    ctx = ToolRenderContext.from_payload(event.payload)
    if _is_web_activity_tool(ctx.name):
        # Live shimmer while the network call runs; cleared on completion/denial.
        get_display().show_web_activity(WebActivityView(label=_web_activity_label(ctx)))
    if get_renderer(ctx.name).suppress_call:
        _flush_read_only_batch()
        return
    if _is_read_only_batch_tool(ctx.name):
        entry = _ReadOnlyToolCall(
            name=ctx.name,
            arguments=dict(ctx.arguments),
            display_arguments=dict(ctx.arguments_for_display),
        )
        _read_only_batch.append(entry)
        _refresh_read_batch_overlay()
        return
    _flush_read_only_batch()
    # STARTED fires before policy/approval resolve. Hold the call block until
    # the authorization outcome is known so it prints once, with the outcome
    # on its head line — not before an approval panel that repeats it.
    flush_deferred_tool_call()
    _defer_call_block(ctx)


def _on_tool_call_completed(event: Event) -> None:
    get_display().hide()
    ctx = ToolRenderContext.from_payload(event.payload)

    # The dispatcher lets every explore event through to keep a batch of spawns
    # open; a sync explore (or a failed spawn) is where that has to end — its
    # block would otherwise print above the spawns that ran before it.
    if not is_explore_background_spawn(ctx):
        _flush_explore_spawn_batch()

    if _is_web_activity_tool(ctx.name):
        get_display().clear_web_activity()

    if _is_read_only_batch_tool(ctx.name):
        ok = ctx.status == "ok" or ctx.status == ""
        index = _find_read_only_batch_call(ctx)
        if ok:
            if index is not None:
                _read_only_batch[index].status = "ok"
            return
        if index is not None:
            _read_only_batch.pop(index)
        _flush_read_only_batch()
        _print_tool_renderable(get_renderer(ctx.name).render_call(ctx))
        _print_tool_result(ctx)
        return

    _flush_read_only_batch()
    if _consume_suppressed_write_result_detail(ctx):
        # Approved write: the reviewed panel (committed at approval time) already
        # carries the tool, path, and diff, so the held call block would only
        # repeat the path. Drop it — the panel is the record. A failure never
        # reaches here (it falls through to the loud error block). Only the
        # degenerate path with no held block (approval outside the event flow)
        # keeps a one-line record so the operation is not lost entirely.
        held_ctx, _ = _pop_deferred_call()
        if held_ctx is None:
            path = str(ctx.arguments_for_display.get("file_path", "") or "")
            _print_tool_renderable(info_line(ctx.name, extra=path))
        return
    renderer = get_renderer(ctx.name)
    duration_ms = event.payload.get("duration_ms")
    duration = duration_ms if isinstance(duration_ms, int) and duration_ms > 0 else None
    if renderer.is_merged_execution(ctx):
        # The whole call renders as ONE block here: head (decision note + exit
        # code + duration folded in), command, output preview. The call block was
        # held through the run (or, on replay/degenerate paths, never resolved
        # its authorization) — pop it for its note and drop it; the merged
        # block supersedes it.
        _, held_note = _pop_deferred_call()
        # The streamed window is a LIVE surface only: it tails the output while
        # the command runs, but the committed preview picks its own end to keep
        # (head on success, tail on failure) out of ctx.result_text, which
        # always carries the output in full. So render from the result text on
        # both paths (one layout, no streamed/non-streamed drift) and drop the
        # window — still popping it so it cannot leak.
        _consume_streamed_tool_output(event.payload)
        _print_tool_renderable(
            renderer.render_merged_result(ctx, note=held_note, duration_ms=duration),
            bullet_style="success" if renderer.execution_ok(ctx) else "danger",
        )
        return
    # Safety net for paths without policy events (replay, direct completions):
    # the call block must reach the transcript before its result — unless the
    # result block already supersedes it. A write tool's result carries the same
    # head (Write · path) plus the diff, and live auto-approval discards its call
    # block in _on_policy_decided; replay never replays POLICY_DECIDED, so drop
    # any still-held block here too instead of printing a duplicate head.
    if renderer.result_supersedes_call:
        _reset_deferred_call_block()
    else:
        flush_deferred_tool_call()
    streamed_window = _consume_streamed_tool_output(event.payload)
    if streamed_window is not None and renderer.streamed_output_is_live_only:
        # The stream tailed the task while the call blocked; the committed
        # record is the renderer's own block (task id + status line), which the
        # raw stream cannot carry. Drop the window — popping it above already
        # kept it from leaking into a later call.
        streamed_window = None
    if streamed_window is not None:
        # Merge the completion into the output window head: the exit code and
        # duration ride the same `<tool> · output …` line, not a second
        # near-identical neighbor. A failure stays loud (error word + red
        # rule).
        exit_code = _exit_code_from_text(ctx.result_text)
        ok = ctx.status == "ok" and (exit_code is None or exit_code == 0)
        status = "ok" if ok else (ctx.status if ctx.status not in ("", "ok") else "error")
        extra_parts: list[str] = []
        if exit_code is not None:
            extra_parts.append(f"exit {exit_code}")
        if duration is not None:
            extra_parts.append(f"{duration}ms")
        extra = f" {GLYPHS['label_sep']} ".join(extra_parts)
        _print_tool_renderable(_render_tool_output_window(streamed_window, ok=ok, status=status, extra=extra))
        return
    _print_tool_result(ctx)


def _on_tool_output_delta(event: Event) -> None:
    display = get_display()
    if display.mode != "tool_output":
        display.hide()
    _flush_read_only_batch()
    payload = event.payload
    text = payload.get("text")
    if not isinstance(text, str) or not text:
        return
    key = _tool_output_key(payload)
    stream = str(payload.get("stream") or "combined")
    if stream not in {"stdout", "stderr", "combined"}:
        stream = "combined"
    name = str(payload.get("name") or "tool")
    window = _tool_output_windows.get(key)
    if window is None:
        window = _ToolOutputWindow(name=name, lines=[])
        held = _deferred_call_block
        if held is not None and held.name == name:
            # Context line for the live box, owned by the renderer: the command
            # for execution tools, the task id for the background companions,
            # the task for the exploration subagent — none of which the raw
            # stream carries, so the box would otherwise not say what is running.
            renderer = get_renderer(name)
            window.command = renderer.live_context_line(held)
            window.head_suffix = renderer.live_head_suffix(held)
        _tool_output_windows[key] = window
    window.name = name
    _append_tool_output(window, stream, text)
    display.show_tool_output_lines(
        window.name,
        _tool_output_tail_lines(window),
        command=window.command,
        head_suffix=window.head_suffix,
        tool_calls=window.tool_calls,
    )


def _tool_output_tail_lines(window: _ToolOutputWindow) -> list[tuple[str, str]]:
    """Last N (stream, line) tuples for the live toolbar tail (incl. pending).

    The budget is the renderer's when it declares one — a tool whose progress
    lines are long and low-density keeps a shorter box.
    """
    lines = list(window.lines)
    if window.pending_text:
        lines.append((window.pending_stream, window.pending_text))
    budget = get_renderer(window.name).live_output_max_lines or _TOOL_OUTPUT_BOX_LINES
    return lines[-budget:]


def _flush_explore_spawn_batch() -> None:
    """Commit the buffered background spawns: one folded block, or the plain
    head line when the batch turned out to hold a single delegation."""
    if not _explore_spawn_batch:
        return
    contexts = list(_explore_spawn_batch)
    _explore_spawn_batch.clear()
    if len(contexts) == 1:
        ctx = contexts[0]
        renderer = get_renderer(ctx.name)
        _print_tool_renderable(renderer.render_result(ctx), bullet_style=renderer.result_bullet_style(ctx))
        return
    # A spawn confirmation is in flight, not finished: the machine-view tool hue,
    # the same one a lone spawn's head takes.
    _print_tool_renderable(render_explore_spawn_batch(contexts), bullet_style="tool")


def _print_tool_result(ctx: ToolRenderContext) -> None:
    if is_explore_background_spawn(ctx):
        # Held until the batch seals — the head line cannot say "N explorations"
        # before the batch's last spawn has landed.
        _explore_spawn_batch.append(ctx)
        return
    renderer = get_renderer(ctx.name)
    renderable = renderer.render_result(ctx)
    if renderable is None:
        # quiet success paths are represented by the call line or the read-only
        # batch summary, so they do not need another result block.
        return
    _print_tool_renderable(renderable, bullet_style=renderer.result_bullet_style(ctx))


def _on_tool_denied(event: Event) -> None:
    get_display().hide()
    payload = event.payload
    name = str(payload.get("name", "") or "tool")
    if _is_web_activity_tool(name):
        get_display().clear_web_activity()
    _remove_read_only_batch_call(name, payload.get("arguments", {}))
    _flush_read_only_batch()
    # Denials that never went through an approval decision (policy deny,
    # headless deny port) still owe the transcript the call block.
    flush_deferred_tool_call()
    if _consume_suppressed_denied_trace(name, payload.get("arguments", {})):
        # A canceled approval already printed "… · canceled" on the call head.
        return
    # A renderer may claim the denial with its own block (ask_user_question
    # renders a red ● head + the reason under a ⎿ branch).
    renderer = get_renderer(name)
    denied = renderer.render_denied(ToolRenderContext.from_payload({**payload, "status": "denied"}))
    if denied is not None:
        _print_tool_renderable(denied, bullet_style="danger")
        return
    # One compact line; the boilerplate "User denied execution of tool …"
    # framing collapses to its Reason tail — the call block above already
    # carries what was denied.
    text = " ".join(str(payload.get("text", "") or "").split())
    _, _, reason = text.rpartition("Reason: ")
    _print_tool_renderable(status_line("denied", name, extra=reason or text or "(no reason)"))


def _on_tool_invocation_unknown(event: Event) -> None:
    get_display().hide()
    _flush_read_only_batch()
    payload = event.payload
    name = str(payload.get("name", "") or "tool")
    risk = str(payload.get("risk", "") or "unknown risk")
    reason = str(payload.get("reason", "") or "tool result is unknown")
    sep = f" {GLYPHS['label_sep']} "
    # Name the target: for a crashed write, which file may be partially written
    # is the audit fact that matters most. The header carries it when present.
    identifier = _unknown_call_identifier(payload.get("arguments"))
    label = display_tool_name(name)
    if identifier:
        label += f"{sep}{identifier}"
    label += f"{sep}unknown after crash{sep}{risk}"
    body = Text(
        f"{reason}. This call will not be retried automatically.",
        style="warning",
    )
    get_console().print(
        labeled_block(
            label,
            body,
            label_style="warning",
            rule_style="left_rule.warning",
        )
    )


def _on_background_task_notified(event: Event) -> None:
    """后台任务退出通知气泡：live 与回放共用（事件由注入方在通知进入模型
    历史后发射，三条投递通道同一 kind）。payload 防御性解析——事件可能来自
    旧库或异构 scope，畸形条目跳过、绝不抛。"""
    # 函数级导入，与 renderer._print_event_replay 延迟导入 events 对称：
    # events ↔ renderer 之间不建立任何模块级的环边。
    from austere.tui.renderer import print_wake_notice

    get_display().hide()
    _flush_read_only_batch()
    # 气泡是独立块：tool tail 与 text tail（回放中 trailing_blank=False 的
    # turn 标记、mid-turn 的正文流）都补一个前导空行，空 tail 不补。
    get_display().flush_transcript_gap(include_text=True)
    tasks = event.payload.get("tasks")
    rows: list[WakeTaskRow] = []
    if isinstance(tasks, list):
        for task in tasks:
            if not isinstance(task, dict):
                continue
            try:
                exit_code = int(task.get("exit_code", 0))
            except (TypeError, ValueError):
                exit_code = 0
            rows.append(
                WakeTaskRow(
                    task_id=str(task.get("task_id", "") or ""),
                    command=str(task.get("command", "") or ""),
                    exit_code=exit_code,
                    explanation=str(task.get("explanation", "") or ""),
                )
            )
    print_wake_notice(WakeNoticeView(tasks=tuple(rows)))


def _on_subagent_task_notified(event: Event) -> None:
    """子代理完成通知块:live 与回放共用,payload 防御性解析(同
    _on_background_task_notified 的纪律:畸形条目跳过、绝不抛)。每个任务
    一个 explore 风格块,● 颜色随 status。"""
    get_display().hide()
    _flush_read_only_batch()
    get_display().flush_transcript_gap(include_text=True)
    tasks = event.payload.get("tasks")
    rows: list[SubagentNoticeTask] = []
    if isinstance(tasks, list):
        for task in tasks:
            if not isinstance(task, dict):
                continue
            cost = task.get("cost")
            rows.append(
                SubagentNoticeTask(
                    task_id=str(task.get("task_id", "") or ""),
                    status=str(task.get("status", "") or ""),
                    uri=str(task.get("uri", "") or ""),
                    task=str(task.get("task", "") or ""),
                    summary=str(task.get("summary", "") or ""),
                    cost=cost if isinstance(cost, dict) else {},
                )
            )
    if not rows:
        from austere.tui.renderer import print_info

        print_info("background subagent task finished")
        return
    for row in rows:
        _print_tool_renderable(
            render_subagent_notice(row),
            bullet_style="success" if row.status == "completed" else "danger",
        )


def _on_background_task_killed(event: Event) -> None:
    """用户 kill 通知气泡:live 与回放共用(事件在 kill 通知注入模型历史后
    发射),payload 防御性解析(同 _on_background_task_notified 的纪律:
    畸形条目跳过、绝不抛)。这一行回答"模型何时得知",同时是成功 kill 在
    scrollback 里的记录——adapter 只在本气泡确定会及时到达时
    (BackgroundKillResult.notice_expected)才省掉按键时刻的回显。"""
    get_display().hide()
    _flush_read_only_batch()
    get_display().flush_transcript_gap(include_text=True)
    tasks = event.payload.get("tasks")
    printed = False
    if isinstance(tasks, list):
        for task in tasks:
            if not isinstance(task, dict):
                continue
            kind = str(task.get("kind", "") or "")
            # A shell task's explanation says why the command was started —
            # more use to the user here than the command, which scrolled past
            # with its call block. Falls back to the command (subagent notices,
            # and tasks from before the field existed).
            label = str(task.get("explanation", "") or "") or str(task.get("label", "") or "")
            uri = str(task.get("uri", "") or "")
            source = "Explore" if kind == "subagent" else display_tool_name("bash")
            # Scrollback content: wraps naturally, so the URI is never sheared
            # off the way a live-region row would clip it.
            line = Text()
            line.append("Killed by user", style="warning")
            line.append(" · ", style="muted")
            line.append(source, style="tool")
            if label:
                line.append(" · ", style="muted")
                line.append(label, style="muted")
            if uri:
                # A shell URI is a fact (the log was snapshotted before the
                # kill); a subagent URI is a settling kill's "if it completed
                # anyway" pointer — the bubble must not overclaim.
                saved = " · output saved at " if kind != "subagent" else " · answer (if any) at "
                line.append(saved, style="muted")
                line.append(uri, style="muted")
            _print_tool_renderable(line, bullet_style="danger")
            printed = True
    if not printed:
        from austere.tui.renderer import print_info

        print_info("background task killed by user")


def _unknown_call_identifier(arguments: Any) -> str:
    """A short human-facing identifier for a crashed call: the target file for
    writes, the command for shells. Empty when nothing identifying is present."""
    if not isinstance(arguments, dict):
        return ""
    file_path = arguments.get("file_path")
    if isinstance(file_path, str) and file_path:
        return file_path
    command = arguments.get("command")
    if isinstance(command, str) and command.strip():
        return " ".join(command.split())[:80]
    return ""


def _on_policy_decided(event: Event) -> None:
    decision = event.payload.get("decision", "")
    if decision == "allow":
        # Authorization resolved without approval: commit the held call block —
        # unless it belongs to a merged-execution tool, whose block stays held
        # for the single merged completion block (command lives in the toolbar
        # meanwhile), or to a tool whose result re-renders the call head
        # (bash_output/bash_kill): those stay held too, superseded at
        # completion, still flushed by the safety net if completion never comes.
        if hold_execution_call():
            return
        held = _deferred_call_block
        if held is not None and get_renderer(held.name).result_supersedes_call:
            return
        flush_deferred_tool_call()
        return
    get_display().hide()
    _flush_read_only_batch()

    name = str(event.payload.get("name", "tool"))
    if decision == "require_approval" and event.payload.get("auto_approved"):
        # Auto-approval is success under a mode the user set globally — no
        # per-call ceremony. Merged-execution tools keep their block held for
        # the merged completion; write tools drop the duplicate call head
        # entirely; everything else commits its call block silently, its
        # result carries the outcome.
        if hold_execution_call():
            return
        if get_renderer(name).result_supersedes_call:
            _reset_deferred_call_block()
        else:
            flush_deferred_tool_call()
        return
    if decision == "require_approval" and event.payload.get("pending_safety_review"):
        # A safety review runs next; a safe verdict auto-approves with no human
        # prompt, so promising "review required" here would be misleading. The
        # transient progress lives in the live spinner row; the call block
        # stays held until the outcome (safe verdict or approval decision).
        get_display().show_safety_review(name)
        return

    if decision == "require_approval":
        # The approval panel carries the call detail; the held call block is
        # committed by the adapter after the user's decision, with the
        # decision on its head line.
        return

    # deny / unknown decisions: the call is over — commit the block, then the
    # decision detail.
    flush_deferred_tool_call()
    reason = event.payload.get("reason", "") or event.payload.get("rule", "")
    label_style, rule_style, title = {
        "deny": ("danger", "left_rule.danger", "policy denied"),
    }.get(decision, ("warning", "left_rule.warning", f"policy · {decision}"))

    body = Text(str(reason) if reason else "(no reason)", style="muted")
    get_console().print(
        labeled_block(
            f"policy {GLYPHS['label_sep']} {display_tool_name(name)} {GLYPHS['label_sep']} {title}",
            body,
            label_style=label_style,
            rule_style=rule_style,
        )
    )


def _on_safety_reviewed(event: Event) -> None:
    # Any verdict ends the transient spinner status; only the safe verdict
    # resolves authorization here (it auto-approves without an approval
    # panel), so the held call block is committed with the verdict on its
    # head line. uncertain/dangerous/unavailable keep the block held for the
    # approval panel that follows.
    get_display().clear_safety_review()
    if str(event.payload.get("verdict", "")) != "safe":
        return
    get_display().hide()
    _flush_read_only_batch()
    name = str(event.payload.get("name", "") or "tool")
    model = str(event.payload.get("model", "") or "")
    sep = f" {GLYPHS['label_sep']} "
    # The reviewer actually judged this command, so surface `safe · <model>` —
    # that verdict is information, not ceremony. The "auto approved" word is
    # dropped (auto-approval under the user's mode needs no per-call label).
    note = Text()
    note.append("safe", style="success")
    if model:
        note.append(sep, style="muted")
        note.append(model, style="muted")
    if hold_execution_call(note):
        # Merged-execution tool: the verdict rides the merged completion head.
        return
    if not flush_deferred_tool_call(note):
        # No held call block (replay/degenerate paths): standalone trace.
        line = Text()
        line.append("safety", style="label.tool")
        line.append(sep, style="muted")
        line.append(display_tool_name(name), style="label.tool")
        line.append(sep, style="muted")
        line.append_text(note)
        _print_tool_renderable(line)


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
    console = get_console()
    console.print()
    console.print(section_rule("compact · summarizing"))


def _on_node_completed(event: Event) -> None:
    if event.node_id != "compact":
        return
    _flush_read_only_batch()
    get_display().hide()
    console = get_console()
    console.print(section_rule("compact · done"))
    console.print()


def _on_node_failed(event: Event) -> None:
    get_display().hide()
    _flush_read_only_batch()
    node = event.node_id or "node"
    err = str(event.payload.get("error", "") or "")
    body = Text(err or "(no error message)", style="danger")
    get_console().print(
        labeled_block(
            f"node {GLYPHS['label_sep']} {node} {GLYPHS['label_sep']} failed",
            body,
            label_style="danger",
            rule_style="left_rule.danger",
        )
    )


# ── run lifecycle ───────────────────────────────────────────────────────────


def _on_run_completed(_event: Event) -> None:
    _flush_read_only_batch()
    get_display().hide()


# Success marker word: rotated so the completion line isn't always "done".
_DONE_WORDS = ("done", "complete", "finished", "wrapped up", "all set")
_last_done_word: str | None = None


def _choose_done_word() -> str:
    """Pick a completion word, capitalized, avoiding an immediate repeat."""
    global _last_done_word
    choices = [word for word in _DONE_WORDS if word != _last_done_word]
    _last_done_word = random.choice(choices)
    return _last_done_word.capitalize()


def _background_clause(explorations: int, commands: int) -> str:
    """`2 explorations · 1 command in background`; empty when nothing runs."""
    sep = f" {GLYPHS['label_sep']} "
    parts = [
        f"{count} {noun}" if count == 1 else f"{count} {noun}s"
        for count, noun in ((explorations, "exploration"), (commands, "command"))
        if count > 0
    ]
    return f"{sep.join(parts)} in background" if parts else ""


def print_turn_finished(
    duration_ms: int,
    outcome: str,
    *,
    trailing_blank: bool = True,
    background_explorations: int = 0,
    background_commands: int = 0,
) -> None:
    """turn 完成标记：`✓ <轮换词> · Xs` / `✕ stopped|canceled|error · Xs`。

    live（adapter._end_turn）与回放（_on_turn_finished）共用一个渲染函数：
    ✓/✕ 与耗时在回放中与当时一致；成功词是装饰性轮换，每次渲染重新选取。
    `trailing_blank=False` 时不打尾部空行，只标记 blank-less 结尾，由下一个
    渲染方（pinned task panel、回放的用户块、末尾的 print_blank）供给间距。

    后台任务（子代理 / bash）还在跑时,这一轮的活并没有干完:成功路径改打中性的
    ◐ 并说明还剩什么,`✓ done` 会是谎话。失败/停止路径保留自己的 ✕ 与结局词——
    后台状态与这一轮怎么结束是两件事——只补上同一条子句。计数只有 live 有
    (adapter 从注册表现取);回放不知道当时后台还剩什么,所以不打这条子句。
    """
    # Tool blocks no longer trail a blank; supply the gap when a turn ends
    # right after one (cancel/stop paths).
    get_display().flush_transcript_gap()
    background = _background_clause(background_explorations, background_commands)
    line = Text()
    if outcome != "ok":
        line.append(f"{GLYPHS['canceled']} ", style="warning")
        line.append(outcome, style="muted")
        line.append(f" {GLYPHS['label_sep']} ", style="muted")
    elif background:
        # No completion word: the glyph and the clause below say where it stands.
        line.append(f"{GLYPHS['running']} ", style="tool")
    else:
        line.append(f"{GLYPHS['done']} ", style="success")
        line.append(_choose_done_word(), style="muted")
        line.append(f" {GLYPHS['label_sep']} ", style="muted")
    line.append(format_elapsed(duration_ms / 1000), style="muted")
    if background:
        line.append(f" {GLYPHS['label_sep']} ", style="muted")
        line.append(background, style="muted")
    console = get_console()
    with without_output_margin(console):
        console.print(line)
        if trailing_blank:
            console.print()
        else:
            get_display().note_transcript_text()


def _on_turn_finished(event: Event) -> None:
    # 只在回放路径到达这里：live 时 TerminalAdapter.on_event 拦截该事件、
    # 由 _end_turn 渲染（含 pinned task panel 的间距处理）。
    _flush_read_only_batch()
    get_display().hide()
    duration_ms = event.payload.get("duration_ms")
    # 不打尾部空行：回放中标记后面要么是自带前导空行的用户块，要么是
    # resume/rollback 打完 replay 后的 print_blank——打了就是双空行。
    print_turn_finished(
        int(duration_ms) if isinstance(duration_ms, (int, float)) else 0,
        str(event.payload.get("outcome") or "ok"),
        trailing_blank=False,
    )


_read_only_batch: list[_ReadOnlyToolCall] = []
# Background explore spawns held for the fold; sealed by the next event that is
# not one of theirs (see on_event_v2 / _on_tool_call_completed).
_explore_spawn_batch: list[ToolRenderContext] = []
# Call block held between TOOL_CALL_STARTED and the authorization outcome,
# plus the decision note attached while a write tool runs to completion.
_deferred_call_block: ToolRenderContext | None = None
_deferred_call_note: Text | None = None
_suppressed_denied_traces: set[str] = set()
_tool_output_windows: dict[str, _ToolOutputWindow] = {}
# Tools whose approval panel already displayed the full change/document, so a
# human-approved completion collapses to one line instead of repeating it:
# the write tools' diff panels, and the plan review panel (exit_plan_mode's
# ok result carries the approved plan on display_metadata["plan_document"]
# for the unreviewed path).
_WRITE_RESULT_SUPPRESS_TOOLS = frozenset({"write_file", "update_file", "exit_plan_mode"})
_suppressed_write_result_details: set[str] = set()


def _tool_call_key(name: str, arguments: dict[str, Any]) -> str:
    return json.dumps(
        {"name": name, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _reset_suppressed_write_result_details() -> None:
    _suppressed_write_result_details.clear()


def _consume_suppressed_write_result_detail(ctx: ToolRenderContext) -> bool:
    if ctx.name not in _WRITE_RESULT_SUPPRESS_TOOLS:
        return False
    key = _tool_call_key(ctx.name, ctx.arguments)
    if key not in _suppressed_write_result_details:
        return False
    _suppressed_write_result_details.remove(key)
    return ctx.status == "ok"


def _is_read_only_batch_tool(name: str) -> bool:
    return name in _READ_ONLY_BATCH_TOOLS


_WEB_ACTIVITY_TOOLS = frozenset({"web_search", "web_fetch"})


def _is_web_activity_tool(name: str) -> bool:
    return name in _WEB_ACTIVITY_TOOLS


def _web_activity_label(ctx: ToolRenderContext) -> str:
    """The live shimmer line for an in-flight web tool: `Searching · "query"` /
    `Fetching · domain`."""
    sep = f" {GLYPHS['label_sep']} "

    def clip(text: str, limit: int = 70) -> str:
        text = " ".join(text.split())
        return text if len(text) <= limit else text[: limit - 1] + "…"

    if ctx.name == "web_fetch":
        url = str(ctx.arguments.get("url", "") or "")
        return f"Fetching{sep}{clip(urlparse(url).netloc or url)}"
    query = str(ctx.arguments.get("query", "") or "")
    return f'Searching{sep}"{clip(query)}"'


def _reset_read_only_batch() -> None:
    _read_only_batch.clear()


def _reset_tool_output_windows() -> None:
    _tool_output_windows.clear()


def _flush_read_only_batch() -> None:
    # Drop the live overlay first, before the empty-batch guard: a failed/denied
    # lone read pops itself from the batch and THEN flushes, so the batch is
    # already empty here — without clearing first, its stale overlay would
    # linger after the error block is printed. clear_read_batch() is idempotent.
    get_display().clear_read_batch()
    if not _read_only_batch:
        return
    entries = list(_read_only_batch)
    _read_only_batch.clear()

    ok_entries = [entry for entry in entries if entry.status == "ok"]
    pending_entries = [entry for entry in entries if entry.status != "ok"]

    if ok_entries:
        _print_tool_renderable(_render_read_only_batch(ok_entries))
    for entry in pending_entries:
        ctx = ToolRenderContext(
            name=entry.name,
            arguments=entry.arguments,
            display_arguments=entry.display_arguments,
        )
        _print_tool_renderable(get_renderer(entry.name).render_call(ctx))


def _render_read_only_batch(entries: list[_ReadOnlyToolCall]) -> RenderableType:
    # A single "2b" summary line: one `<Label N noun>` chip per read-only tool type,
    # ordered by first appearance. Path/pattern detail lives only in the live
    # overlay while the batch runs; the committed transcript keeps just the
    # tally so a long read burst collapses to one line. git_* fold into "Git".
    # The line never wraps — overflow crops with an ellipsis. The whole line is
    # muted (past tense, e.g. `Read 6 files · Searched 3 patterns`): a committed
    # read burst is quiet history, not an active tool call, so no accent hue.
    sep = f" {GLYPHS['label_sep']} "
    line = Text(no_wrap=True, overflow="ellipsis")
    for index, (label, count) in enumerate(_read_only_tally(entries)):
        if index:
            line.append(sep, style="muted")
        phrase = read_only_tally_verb(label, past=True)
        line.append(f"{phrase} {count}{read_only_tally_noun(label, count)}", style="muted")
    return line


def _read_only_tally(entries: list[_ReadOnlyToolCall]) -> list[tuple[str, int]]:
    """`(type label, count)` for the 2b summary, in first-appearance order.

    Each tool uses its display label — git subcommands stay distinct
    (git_log → GitLog, git_diff → GitDiff); grep/rg both → "Search".
    """
    counts: dict[str, int] = {}
    for entry in entries:
        label = display_tool_name(entry.name)
        counts[label] = counts.get(label, 0) + 1
    return list(counts.items())


def _read_only_current_line(entry: _ReadOnlyToolCall) -> str:
    """Detailed one-op line for the live overlay: `Verb · root · detail`.

    The verb is present participle (`Reading · src · foo.py`) to match the live
    tally — the op is in flight while this line shows.
    """
    item = _read_only_tree_item(entry)
    sep = f" {GLYPHS['label_sep']} "
    parts = [read_only_tally_verb(display_tool_name(entry.name), past=False)]
    if item.root not in ("", ".", "git"):
        parts.append(item.root)
    if item.detail:
        parts.append(item.detail)
    return sep.join(parts)


def format_subagent_action(action: str) -> str:
    """One sub-run progress line, in the grammar the main agent gives its own reads.

    An exploration's trail is almost entirely read-only calls, and its raw form
    is `→ read_file({"file_path": "/abs/…", "offset": 1, "limit": 100})` — the
    very operation the main agent shows as `Reading · doc/ · frontend_int…`. Two
    live surfaces render that trail (the foreground exploration's output box and
    the expanded `subagent` group of a background one) and both come through here, so a
    delegated read reads like a read wherever it happens.

    Lives here, next to the batch it borrows from, rather than in the renderer
    registry: the grammar and its path shortening are this module's, and
    tool_renderers cannot import them back (events depends on it, not the
    reverse).

    Anything else passes through verbatim — a denial, a node failure, or a call
    outside the read-only vocabulary has no such grammar to take.
    """
    parsed = _parse_subagent_tool_call(action)
    if parsed is None:
        return action
    name, arguments = parsed
    if not _is_read_only_batch_tool(name):
        return action
    try:
        return _read_only_current_line(_ReadOnlyToolCall(name=name, arguments=arguments, display_arguments=arguments))
    except Exception:
        # Total by contract. These arguments are a sub-agent's raw model output
        # — TOOL_CALL_STARTED fires before the schema binds them, so a value of
        # the wrong type reaches here (`{"max_count": "many"}` → int()) — and
        # unlike the main agent's own reads, which take this line in an event
        # handler, both callers run inside a per-frame repaint. A bad value must
        # cost this line its grammar, not the whole live region every frame.
        # Nothing is swallowed silently: the fallback IS the raw line, so the
        # odd argument stays on screen.
        return action


def _parse_subagent_tool_call(action: str) -> tuple[str, dict[str, Any]] | None:
    """`→ name({json})` → `(name, arguments)`, or None when the line is not one.

    The grammar and its guarantee that the arguments parse are core's
    (SUBAGENT_TOOL_CALL_MARKER). A line that does not fit it is left to the
    caller verbatim instead of being guessed at.
    """
    if not action.startswith(SUBAGENT_TOOL_CALL_MARKER):
        return None
    name, sep, rest = action[len(SUBAGENT_TOOL_CALL_MARKER) :].partition("(")
    if not sep or not rest.endswith(")"):
        return None
    try:
        arguments = json.loads(rest[:-1])
    except ValueError:
        return None
    return (name, arguments) if isinstance(arguments, dict) else None


def _refresh_read_batch_overlay() -> None:
    """Push the running tally + latest ≤2 ops into the live overlay.

    ``recent`` is the last two calls in detail (oldest→newest); ``overflow`` is
    how many earlier calls are only counted in the tally, shown as "+N more".
    """
    recent = tuple(_read_only_current_line(entry) for entry in _read_only_batch[-READ_BATCH_RECENT_OPS:])
    get_display().show_read_batch(
        ReadBatchView(
            summary=tuple(_read_only_tally(_read_only_batch)),
            recent=recent,
            overflow=max(0, len(_read_only_batch) - len(recent)),
        )
    )


def _read_only_tree_item(entry: _ReadOnlyToolCall) -> _ReadOnlyTreeItem:
    arguments = entry.display_arguments or entry.arguments
    path = str(arguments.get("file_path") or arguments.get("path", ".") or ".")
    if entry.name in _PATH_GROUP_TOOLS:
        parent, leaf = _split_display_path(path)
        return _ReadOnlyTreeItem(root=_tree_root(parent or "."), name=entry.name, detail=leaf or path)
    if entry.name == "list_directory":
        depth = arguments.get("depth", 1)
        detail = f"depth {depth}" if depth != 1 else ""
        return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name, detail=detail)
    if entry.name == "find_files":
        include = str(arguments.get("include", "*") or "*")
        detail = include if include != "*" else ""
        return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name, detail=detail)
    if entry.name in ("grep", "rg"):
        # 保留原始名,由 display_tool_name 统一映射成 "Search"(grep/rg 同用途)。
        pattern = str(arguments.get("pattern", "") or "")
        return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name, detail=pattern)
    if entry.name == "git_status":
        return _ReadOnlyTreeItem(root="git", name="git_status")
    if entry.name == "git_log":
        ref = str(entry.arguments.get("ref", "HEAD"))
        max_count = int(entry.arguments.get("max_count", 20) or 20)
        parts: list[str] = []
        if ref != "HEAD":
            parts.append(ref)
        if max_count != 20:
            parts.append(f"n={max_count}")
        if entry.arguments.get("include_body"):
            parts.append("include_body")
        return _ReadOnlyTreeItem(root="git", name="git_log", detail=" ".join(parts) if parts else "")
    if entry.name == "git_diff":
        staged = entry.arguments.get("staged")
        from_ref = str(entry.arguments.get("from_ref", ""))
        to_ref = str(entry.arguments.get("to_ref", ""))
        path = str(entry.arguments.get("path", "") or "")

        parts: list[str] = []
        if staged:
            parts.append("--staged")
        elif from_ref:
            parts.append(f"{from_ref}..{to_ref}" if to_ref else from_ref)
        if entry.arguments.get("stat"):
            parts.append("--stat")
        if path:
            parts.append(path)

        return _ReadOnlyTreeItem(root="git", name="git_diff", detail=" ".join(parts) if parts else "")
    if entry.name == "git_show":
        ref = str(entry.arguments.get("ref", "HEAD"))
        detail = f"{ref} --stat" if entry.arguments.get("stat") else ref
        return _ReadOnlyTreeItem(root="git", name="git_show", detail=detail)
    if entry.name == "git_refs":
        ref_type = str(entry.arguments.get("ref_type", "all"))
        detail = "" if ref_type == "all" else ref_type
        return _ReadOnlyTreeItem(root="git", name="git_refs", detail=detail)
    return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name)


def _tree_root(path: str) -> str:
    if path in {"", "."}:
        return "."
    display = _shorten_display_path(path)
    if display in {"", "."}:
        return "."
    return display if display.endswith("/") else f"{display}/"


def _shorten_display_path(path: str) -> str:
    """Relativize absolute roots against cwd (workspace), then the home dir.

    Long absolute prefixes are what keep the one-line batch summary from
    fitting; paths outside both stay untouched.
    """
    if not path:
        return path
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = ""
    if cwd:
        suffix = _relative_display_suffix(path, cwd)
        if suffix is not None:
            return "." if not suffix else _normalize_display_path(suffix)
    home = os_path.expanduser("~")
    if home and home != "~":
        suffix = _relative_display_suffix(path, home)
        if suffix is not None:
            return "~" if not suffix else f"~/{_normalize_display_path(suffix)}"
    return _normalize_display_path(path)


def _relative_display_suffix(path: str, root: str) -> str | None:
    seps = _display_path_separators()
    path = _normalize_display_path(path)
    root = _rstrip_display_seps(_normalize_display_path(root), seps)
    if not root:
        return None
    if _rstrip_display_seps(path, seps) == root:
        return ""
    for sep in seps:
        prefix = root + sep
        if path.startswith(prefix):
            return path[len(prefix) :]
    return None


def _split_display_path(path: str) -> tuple[str, str]:
    """Split *path* into (parent, leaf) using the platform display separators.

    Shares the separator source with ``_shorten_display_path`` so Windows
    separators are handled consistently instead of relying on ``os.path``.
    """
    idx = max((path.rfind(sep) for sep in _display_path_separators()), default=-1)
    if idx < 0:
        return "", path
    # Keep the separator as parent for a root-anchored path (e.g. "/foo"),
    # matching os.path.split so the root is not collapsed to ".".
    return path[:idx] or path[idx], path[idx + 1 :]


def _display_path_separators() -> tuple[str, ...]:
    seps: list[str] = []
    for sep in (os.sep, os.altsep):
        if sep and sep not in seps:
            seps.append(sep)
    return tuple(seps) or ("/",)


def _rstrip_display_seps(path: str, seps: tuple[str, ...]) -> str:
    stripped = path.rstrip("".join(seps))
    return path if path and not stripped else stripped


def _normalize_display_path(path: str) -> str:
    return path.replace("\\", "/") if "\\" in _display_path_separators() else path


def _find_read_only_batch_call(ctx: ToolRenderContext) -> int | None:
    for index in range(len(_read_only_batch) - 1, -1, -1):
        entry = _read_only_batch[index]
        if entry.name == ctx.name and entry.arguments == ctx.arguments and entry.status == "started":
            return index
    return None


def _remove_read_only_batch_call(name: str, arguments: Any) -> None:
    if not isinstance(arguments, dict):
        arguments = {}
    index = _find_read_only_batch_call(ToolRenderContext(name=name, arguments=arguments))
    if index is not None:
        _read_only_batch.pop(index)


def _tool_output_key(payload: dict[str, Any]) -> str:
    invocation_id = str(payload.get("invocation_id") or "")
    if invocation_id:
        return f"invocation:{invocation_id}"
    tool_call_id = str(payload.get("tool_call_id") or "")
    if tool_call_id:
        return f"tool-call:{tool_call_id}"
    return f"name:{payload.get('name') or 'tool'}"


def _append_tool_output(window: _ToolOutputWindow, stream: str, text: str) -> None:
    if window.pending_text:
        if stream == window.pending_stream:
            text = window.pending_text + text
        else:
            _append_tool_output_line(window, window.pending_stream, window.pending_text)
        window.pending_text = ""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    parts = normalized.split("\n")
    for line in parts[:-1]:
        _append_tool_output_line(window, stream, line)
    if normalized.endswith("\n"):
        window.pending_text = ""
        window.pending_stream = stream
    else:
        window.pending_text = parts[-1]
        window.pending_stream = stream


def _append_tool_output_line(window: _ToolOutputWindow, stream: str, line: str) -> None:
    # The one place complete lines converge, so the one place to tally them.
    # The subagent's sync path has no channel to the frontend other than this
    # stream, so its live head's `N tools` is counted here from the marker the
    # renderer declares — never from a bare glyph, which another tool's stdout
    # could carry.
    marker = get_renderer(window.name).live_tool_call_marker
    if marker and line.startswith(marker):
        window.tool_calls += 1
    window.lines.append((stream, line))
    while len(window.lines) > _TOOL_OUTPUT_RAW_LINE_LIMIT:
        window.lines.pop(0)
        window.omitted += 1


def _render_tool_output_window(
    window: _ToolOutputWindow,
    *,
    ok: bool = True,
    status: str = "ok",
    extra: str = "",
) -> RenderableType:
    return _ToolOutputRenderable(window, ok=ok, status=status, extra=extra)


class _ToolOutputRenderable:
    def __init__(
        self,
        window: _ToolOutputWindow,
        *,
        ok: bool = True,
        status: str = "ok",
        extra: str = "",
    ) -> None:
        self.window = window
        self.ok = ok
        self.status = status
        self.extra = extra

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        body_budget = max(1, _TOOL_OUTPUT_BOX_LINES - _TOOL_OUTPUT_HEADER_LINES)
        body_options = _tool_output_body_options(options)
        rendered = _rendered_tool_output_tail(
            self.window,
            console,
            body_options,
            limit=body_budget,
        )
        omitted = rendered.omitted
        # Show the full output budget; the "... earlier output omitted" notice is
        # extra chrome above the tail, not one of the promised body_budget lines.
        # Keeping the notice out of the budget is what makes the head's
        # "latest N lines" match the count actually rendered.
        shown = rendered.lines

        glyph_style = "left_rule.tool" if self.ok else "left_rule.danger"
        head = _tool_output_head(self.window.name, latest=omitted, ok=self.ok, status=self.status, extra=self.extra)
        for line in console.render_lines(head, options, pad=False):
            yield from line
            yield Segment.line()
        # Everything below the head reads as one ⎿ branch: the omitted notice
        # (if any) leads, then the output tail — or "(no output yet)" when empty.
        branch_lines: list[list[Segment]] = []
        if omitted:
            branch_lines.extend(
                console.render_lines(Text("... earlier output omitted", style="muted"), body_options, pad=False)
            )
        if shown:
            branch_lines.extend(shown)
        else:
            branch_lines.extend(console.render_lines(Text("(no output yet)", style="muted"), body_options, pad=False))
        yield from _render_branch_segments(console, branch_lines, glyph_style)


def _tool_output_head(name: str, *, latest: bool, ok: bool = True, status: str = "ok", extra: str = "") -> Text:
    sep = f" {GLYPHS['label_sep']} "
    head = Text()
    head.append(display_tool_name(name), style="label.tool")
    head.append(sep, style="muted")
    head.append("output", style="label.tool")
    if latest:
        head.append(sep, style="muted")
        head.append(f"latest {_TOOL_OUTPUT_BOX_LINES - _TOOL_OUTPUT_HEADER_LINES} lines", style="muted")
    if not ok:
        # Failure stays loud even folded into the output head.
        head.append(sep, style="muted")
        head.append(status, style="danger")
    if extra:
        head.append(sep, style="muted")
        head.append(extra, style="muted")
    return head


@dataclass
class _RenderedToolOutputTail:
    lines: list[list[Segment]]
    omitted: bool


def _rendered_tool_output_tail(
    window: _ToolOutputWindow,
    console: Console,
    body_options: ConsoleOptions,
    *,
    limit: int,
) -> _RenderedToolOutputTail:
    display_lines = list(window.lines)
    if window.pending_text:
        display_lines.append((window.pending_stream, window.pending_text))

    if not display_lines:
        return _RenderedToolOutputTail(lines=[], omitted=window.omitted > 0)

    rendered_tail: list[list[Segment]] = []
    omitted = window.omitted > 0
    for index in range(len(display_lines) - 1, -1, -1):
        stream, line = display_lines[index]
        wrapped = console.render_lines(_tool_output_line_text(stream, line), body_options, pad=False)
        remaining = limit - len(rendered_tail)
        if remaining <= 0:
            omitted = True
            break
        if len(wrapped) > remaining:
            rendered_tail = wrapped[-remaining:] + rendered_tail
            omitted = True
            break
        rendered_tail = wrapped + rendered_tail
        if index > 0 and len(rendered_tail) >= limit:
            omitted = True
            break
    return _RenderedToolOutputTail(lines=rendered_tail, omitted=omitted)


def _tool_output_body_options(options: ConsoleOptions) -> ConsoleOptions:
    # Width for the ⎿ output branch only: reserve the 2-space indent plus the
    # 2-cell "⎿ " prefix.
    body_width = max(1, options.max_width - 4)
    return options.update(width=body_width, max_width=body_width)


def _tool_output_line_text(stream: str, line: str) -> Text:
    # stdout and stderr render identically — no "[stderr]" marker, no distinct
    # color. The merged (non-streamed) result already shows raw interleaved
    # output, so dropping the marker keeps streamed and committed consistent.
    return Text(line, style="body")


def _render_branch_segments(
    console: Console, lines: list[list[Segment]], glyph_style: str = "left_rule.tool"
) -> RenderResult:
    # The whole branch sits under the 2-space command indent so the ⎿ connector
    # lines up with the command's first character; the first line carries the
    # glyph, continuation lines align two more cells in.
    style = console.get_style(glyph_style)
    indent = Segment("  ")
    first_prefix = Segment(GLYPHS["sub_item"] + " ", style)
    rest_prefix = Segment("  ")
    for index, line in enumerate(lines):
        yield indent
        yield first_prefix if index == 0 else rest_prefix
        yield from line
        yield Segment.line()


def _consume_streamed_tool_output(payload: dict[str, Any]) -> _ToolOutputWindow | None:
    key = _tool_output_key(payload)
    return _tool_output_windows.pop(key, None)


def _exit_code_from_text(text: str) -> int | None:
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith("[exit code: ") and stripped.endswith("]"):
            value = stripped.removeprefix("[exit code: ").removesuffix("]")
            try:
                return int(value)
            except ValueError:
                return None
    return None


def _print_tool_renderable(renderable: RenderableType, *, bullet_style: str | None = None) -> None:
    console = get_console()
    if get_display().transcript_gap_before_tool(_is_compact_tool_renderable(renderable)):
        console.print()
    if bullet_style is not None:
        # A ● bullet in the far-left gutter of the first line (the head): green
        # on a successful command, red on a failure — a scannable exit signal.
        with without_output_margin(console):
            console.print(
                OutputMargin(
                    renderable,
                    OUTPUT_MARGIN_COLUMNS,
                    marker=GLYPHS["response_prefix"],
                    marker_style=bullet_style,
                )
            )
        return
    console.print(renderable)


def _is_compact_tool_renderable(renderable: RenderableType) -> bool:
    """Single-line summaries (the read-only 2b line, git one-liners, and groups
    of such lines) pack against each other; anything with a body keeps its
    breathing room."""
    if isinstance(renderable, Text):
        return "\n" not in renderable.plain
    if isinstance(renderable, Group):
        return all(isinstance(child, Text) and "\n" not in child.plain for child in renderable.renderables)
    return False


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
}
