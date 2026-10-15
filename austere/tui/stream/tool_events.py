"""工具生命周期的事件 handler。

一次调用在 transcript 上的完整生命：STARTED 起一个 held call block（或折进只读
批次、或进 explore spawn 折叠），POLICY_DECIDED / SAFETY_REVIEWED 决定这个块带着
什么结局落盘，COMPLETED 打结果块（merged 工具则把调用与结果并成一块）。
"""

from __future__ import annotations

from typing import Any

from rich.text import Text

from austere.app.frontend import BASH_APPROVAL_CANCEL_REASON, Event
from austere.tui import messages
from austere.tui.blocks import block
from austere.tui.console import get_console
from austere.tui.display import WebActivityView, get_display
from austere.tui.layout import (
    LABEL_SEP,
    compact,
    count_phrase,
    display_tool_name,
    format_duration,
    info_line,
    status_line,
)
from austere.tui.stream.approval_record import (
    apply_approval_decision,
    is_denial_recorded,
    remember_safety_verdict,
    take_safety_verdict,
)
from austere.tui.stream.call_blocks import (
    _consume_suppressed_denied_trace,
    _consume_suppressed_write_result_detail,
    _defer_call_block,
    _pop_deferred_call,
    _reset_deferred_call_block,
    flush_deferred_tool_call,
    hold_execution_call,
    record_read_only_approval,
)
from austere.tui.stream.commit import print_tool_renderable
from austere.tui.stream.read_batch import (
    _find_read_only_batch_call,
    _flush_read_only_batch,
    _refresh_read_batch_overlay,
    _remove_read_only_batch_call,
    finish_single_read,
    is_read_only_batch_tool,
)
from austere.tui.stream.retained import retained_tool, start_retained_tool, take_retained_tool, update_retained_tool
from austere.tui.stream.state import _ReadOnlyToolCall, _ToolOutputWindow, get_event_stream_state
from austere.tui.stream.tool_output import (
    _append_tool_output,
    _consume_streamed_tool_output,
    _exit_code_from_text,
    _note_tool_output_omission,
    _render_tool_output_window,
    _tool_output_key,
    _tool_output_styled_lines,
    _tool_output_tail_lines,
    _tool_output_window_lines,
)
from austere.tui.tools import (
    ToolRenderContext,
    get_renderer,
    is_explore_background_spawn,
    render_explore_spawn_batch,
    url_domain,
)

_WEB_ACTIVITY_TOOLS = frozenset({"web_search", "web_fetch"})


def _is_web_activity_tool(name: str) -> bool:
    return name in _WEB_ACTIVITY_TOOLS


def _web_activity_verb(action: str) -> str:
    """`fetch` → `Fetching`。现在分词取词形表（`messages.en.wordforms.TENSES`），
    与只读批次浮层的进行时同一份数据——同一个词不该在两张表里各存一份。"""
    forms = messages.tense_forms(action)
    return forms[0] if forms is not None else action


def _web_activity_label(ctx: ToolRenderContext) -> str:
    """The live shimmer line for an in-flight web tool: `Searching · "query"` /
    `Fetching · domain`."""
    sep = LABEL_SEP

    if ctx.name == "web_fetch":
        url = str(ctx.arguments.get("url", "") or "")
        label = f"{_web_activity_verb('fetch')}{sep}{compact(url_domain(url), 70)}"
        query = str(ctx.arguments.get("query", "") or "")
        return f'{label}{sep}"{compact(query, 70)}"' if query else label
    query = str(ctx.arguments.get("query", "") or "")
    return f'{_web_activity_verb("search")}{sep}"{compact(query, 70)}"'


def _on_tool_call_started(event: Event) -> None:
    get_display().hide()
    ctx = ToolRenderContext.from_payload({**event.payload, "run_id": event.run_id})
    if _is_web_activity_tool(ctx.name):
        # Live shimmer while the network call runs; cleared on completion/denial.
        _flush_read_only_batch()
        label = _web_activity_label(ctx)
        get_display().show_web_activity(WebActivityView(label=label))
        start_retained_tool(ctx, label=label)
    if get_renderer(ctx.name).suppress_call:
        _flush_read_only_batch()
        return
    if is_read_only_batch_tool(ctx.name):
        entry = _ReadOnlyToolCall(
            name=ctx.name,
            arguments=dict(ctx.arguments),
            display_arguments=dict(ctx.arguments_for_display),
        )
        get_event_stream_state().read_only_batch.append(entry)
        _refresh_read_batch_overlay()
        return
    _flush_read_only_batch()
    # STARTED fires before policy/approval resolve. Hold the call block until
    # the authorization outcome is known so it prints once, with the outcome
    # on its head line — not before an approval panel that repeats it.
    flush_deferred_tool_call()
    _defer_call_block(ctx)
    renderer = get_renderer(ctx.name)
    if (
        renderer.is_merged_execution(ctx) and (ctx.name != "explore" or ctx.arguments.get("run_in_background") is False)
    ) or ctx.name in {"bash_output", "shell_output", "bash_kill", "shell_kill"}:
        start_retained_tool(ctx, pending=True)


def _on_approval_required(event: Event) -> None:
    ctx = ToolRenderContext.from_payload({**event.payload, "run_id": event.run_id})
    if not is_read_only_batch_tool(ctx.name):
        return
    index = _find_read_only_batch_call(ctx)
    if index is None:
        return
    get_event_stream_state().read_only_batch[index].approval_requested = True


def _on_tool_call_completed(event: Event) -> None:
    get_display().hide()
    ctx = ToolRenderContext.from_payload({**event.payload, "run_id": event.run_id})
    verdict = take_safety_verdict(ctx.name, ctx.arguments, ctx.tool_call_id)
    if verdict is not None:
        # The loud verdict was never claimed by an approval panel (a replay
        # has none): the call ran, so the human approved it over the verdict.
        apply_approval_decision(
            ctx.name,
            dict(ctx.arguments),
            approved=True,
            verdict=verdict,
            tool_call_id=ctx.tool_call_id,
            run_id=event.run_id,
        )

    # The dispatcher lets every explore event through to keep a batch of spawns
    # open; a sync explore (or a failed spawn) is where that has to end — its
    # block would otherwise print above the spawns that ran before it.
    if not is_explore_background_spawn(ctx):
        _flush_explore_spawn_batch()

    if _is_web_activity_tool(ctx.name):
        get_display().clear_web_activity()

    if is_read_only_batch_tool(ctx.name):
        ok = ctx.status == "ok" or ctx.status == ""
        index = _find_read_only_batch_call(ctx)
        batch = get_event_stream_state().read_only_batch
        if (not ok or isinstance(ctx.display_metadata.get("image"), dict)) and finish_single_read(
            ctx, include_call=not ok
        ):
            return
        if ok:
            if isinstance(ctx.display_metadata.get("image"), dict):
                # An image read leaves the quiet batch: the aggregate
                # "Read N files" line would hide that a multi-MB image just
                # entered the context, and the renderer's info line (format,
                # dimensions, size) is the live counterpart of what replay
                # already shows.
                if index is not None:
                    batch.pop(index)
                _flush_read_only_batch()
                _print_tool_result(ctx)
                return
            if index is not None:
                batch[index].status = "ok"
                _refresh_read_batch_overlay()
            return
        if index is not None:
            batch.pop(index)
        _flush_read_only_batch()
        print_tool_renderable(get_renderer(ctx.name).render_call(ctx))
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
            print_tool_renderable(info_line(ctx.name, extra=path))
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
        # carries the returned text (large results also reference a saved file).
        # Render the summary from that result text on
        # both paths (one layout, no streamed/non-streamed drift) and drop the
        # window — still popping it so it cannot leak.
        _consume_streamed_tool_output(event.payload)
        print_tool_renderable(
            renderer.render_merged_result(ctx, note=held_note, duration_ms=duration),
            bullet_style="success" if renderer.execution_ok(ctx) else "danger",
            block_id=take_retained_tool(ctx),
            details=renderer.render_details(ctx, note=held_note, duration_ms=duration),
        )
        return
    # Safety net for paths without policy events (replay, direct completions):
    # the call block must reach the transcript before its result — unless the
    # result block already supersedes it. A write tool's result carries the same
    # head (Write · path) plus the diff, and live auto-approval discards its call
    # block in _on_policy_decided; replay never replays POLICY_DECIDED, so drop
    # any still-held block here too instead of printing a duplicate head.
    if renderer.result_supersedes_call or retained_tool(ctx) is not None:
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
            extra_parts.append(messages.text("tools.result.exit_code", code=exit_code))
        if duration is not None:
            extra_parts.append(format_duration(duration))
        extra = LABEL_SEP.join(extra_parts)
        print_tool_renderable(
            _render_tool_output_window(streamed_window, ok=ok, status=status, extra=extra),
            block_id=take_retained_tool(ctx),
        )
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
    state = get_event_stream_state()
    window = state.tool_output_windows.get(key)
    if window is None:
        window = _ToolOutputWindow(name=name, lines=[])
        held = state.deferred_call_block
        if held is not None and held.name == name:
            # Context line for the live box, owned by the renderer: the command
            # for execution tools, the task id for the background companions,
            # the task for the exploration subagent — none of which the raw
            # stream carries, so the box would otherwise not say what is running.
            renderer = get_renderer(name)
            window.command = renderer.live_context_line(held)
            window.head_suffix = renderer.live_head_suffix(held)
        state.tool_output_windows[key] = window
    window.name = name
    omitted_chars = payload.get("omitted_chars")
    if isinstance(omitted_chars, int) and omitted_chars > 0:
        omitted_lines = payload.get("omitted_lines")
        _note_tool_output_omission(window, omitted_lines if isinstance(omitted_lines, int) else 0)
    _append_tool_output(window, stream, text)
    tail = tuple(_tool_output_tail_lines(window))
    styled = _tool_output_styled_lines(window)
    styled_tail = styled[-len(tail) :] if styled is not None and tail else styled
    display.show_tool_output_lines(
        window.name,
        tail,
        command=window.command,
        head_suffix=window.head_suffix,
        tool_calls=window.tool_calls,
        styled_lines=styled_tail,
    )
    detail_lines = tuple(_tool_output_window_lines(window))
    if window.omitted:
        notice = messages.text("transcript.details.earlier", lines=count_phrase(window.omitted, "line"))
        detail_lines = (notice, *detail_lines)
        if styled is not None:
            styled = (Text(notice), *styled)
    update_retained_tool(
        ToolRenderContext.from_payload(payload),
        tail,
        window.tool_calls,
        detail_lines=detail_lines,
        styled_lines=styled_tail,
        styled_detail_lines=styled,
    )


def _flush_explore_spawn_batch() -> None:
    """Commit the buffered background spawns: one folded block, or the plain
    head line when the batch turned out to hold a single delegation."""
    batch = get_event_stream_state().explore_spawn_batch
    if not batch:
        return
    contexts = list(batch)
    batch.clear()
    if len(contexts) == 1:
        ctx = contexts[0]
        renderer = get_renderer(ctx.name)
        print_tool_renderable(renderer.render_result(ctx), bullet_style=renderer.result_bullet_style(ctx))
        return
    # Green like a lone spawn: every spawn in the batch succeeded (a failed one
    # never enters the batch), and the bullet reports the calls, not the work.
    print_tool_renderable(render_explore_spawn_batch(contexts), bullet_style="success")


def _print_tool_result(ctx: ToolRenderContext) -> None:
    if is_explore_background_spawn(ctx):
        # Held until the batch seals — the head line cannot say "N explorations"
        # before the batch's last spawn has landed.
        get_event_stream_state().explore_spawn_batch.append(ctx)
        return
    renderer = get_renderer(ctx.name)
    renderable = renderer.render_result(ctx)
    if renderable is None:
        # quiet success paths are represented by the call line or the read-only
        # batch summary, so they do not need another result block.
        return
    print_tool_renderable(
        renderable,
        bullet_style=renderer.result_bullet_style(ctx),
        block_id=take_retained_tool(ctx),
        details=renderer.render_details(ctx),
    )


def _has_call_on_screen(ctx: ToolRenderContext) -> bool:
    """Whether this call's STARTED left a block an approval note can ride."""
    held = get_event_stream_state().deferred_call_block
    return (
        (held is not None and held.name == ctx.name)
        or _find_read_only_batch_call(ctx) is not None
        or retained_tool(ctx) is not None
    )


def _on_tool_denied(event: Event) -> None:
    get_display().hide()
    payload = event.payload
    name = str(payload.get("name", "") or "tool")
    if _is_web_activity_tool(name):
        get_display().clear_web_activity()
    ctx = ToolRenderContext.from_payload({**payload, "status": "denied"})
    index = _find_read_only_batch_call(ctx)
    if index is not None and get_event_stream_state().read_only_batch[index].approval_requested:
        # Replay has the request and denial, but not the transient UI callback.
        text = " ".join(str(payload.get("text", "") or "").split())
        _, _, reason = text.rpartition("Reason: ")
        canceled = reason == BASH_APPROVAL_CANCEL_REASON
        key = "approval.note.canceled" if canceled else "stream.tool.denied"
        note = Text(messages.text(key), style="warning")
        if not canceled:
            note.append(LABEL_SEP + (reason or text or messages.text("stream.tool.no_reason")), style="muted")
        record_read_only_approval(ctx, approved=False, note=note)
        return
    text = " ".join(str(payload.get("text", "") or "").split())
    arguments = payload.get("arguments", {})
    recorded_here = (
        text.rpartition("Reason: ")[2] == BASH_APPROVAL_CANCEL_REASON
        and not is_denial_recorded(name, arguments)
        and _has_call_on_screen(ctx)
    )
    if recorded_here:
        # An approval cancel no panel recorded (replay): write the same record
        # the panel writes, then retire the denial exactly as live does below.
        # The record is a note on the call's own block, so a denial with no
        # call before it keeps the plain denial line instead.
        apply_approval_decision(
            name,
            arguments if isinstance(arguments, dict) else {},
            approved=False,
            verdict=take_safety_verdict(name, arguments, str(payload.get("tool_call_id", "") or "")),
            tool_call_id=str(payload.get("tool_call_id", "") or ""),
            run_id=event.run_id,
        )
    if (
        not recorded_here
        and is_read_only_batch_tool(name)
        and finish_single_read(
            ToolRenderContext.from_payload({**payload, "status": "denied"}),
            include_call=True,
        )
    ):
        return
    _remove_read_only_batch_call(name, payload.get("arguments", {}))
    _flush_read_only_batch()
    if _consume_suppressed_denied_trace(name, payload.get("arguments", {})):
        # The decision record exists already, but suppression must also retire
        # a still-live block from a separate approval recording path.
        stale_id = take_retained_tool(ToolRenderContext.from_payload(payload))
        if stale_id is not None and get_console().transcript is not None:
            get_console().transcript.remove({stale_id})
        return
    ctx = ToolRenderContext.from_payload({**payload, "status": "denied"})
    retained_id = take_retained_tool(ctx)
    if retained_id is not None:
        _reset_deferred_call_block()
        result = get_renderer(name).render_result(ctx) or get_renderer(name).render_call(ctx)
        print_tool_renderable(result, block_id=retained_id, bullet_style="danger")
        return
    text = " ".join(str(payload.get("text", "") or "").split())
    _, _, reason = text.rpartition("Reason: ")
    # Denials without an approval request still owe their ordinary call block.
    flush_deferred_tool_call()
    # A renderer may claim the denial with its own block (ask_user_question
    # renders a red ● head + the reason under a ⎿ branch).
    renderer = get_renderer(name)
    denied = renderer.render_denied(ToolRenderContext.from_payload({**payload, "status": "denied"}))
    if denied is not None:
        print_tool_renderable(denied, bullet_style="danger")
        return
    # One compact line; the boilerplate "User denied execution of tool …"
    # framing collapses to its Reason tail — the call block above already
    # carries what was denied.
    fallback = messages.text("stream.tool.no_reason")
    print_tool_renderable(status_line("denied", name, extra=reason or text or fallback))


def _on_tool_invocation_unknown(event: Event) -> None:
    get_display().hide()
    _flush_read_only_batch()
    payload = event.payload
    name = str(payload.get("name", "") or "tool")
    risk = str(payload.get("risk", "") or messages.text("stream.tool.unknown_risk"))
    reason = str(payload.get("reason", "") or messages.text("stream.tool.unknown_result"))
    sep = LABEL_SEP
    # Name the target: for a crashed write, which file may be partially written
    # is the audit fact that matters most. The header carries it when present.
    identifier = _unknown_call_identifier(payload.get("arguments"))
    head = Text(display_tool_name(name), style="label.tool")
    if identifier:
        head.append(f"{sep}{identifier}", style="label.tool")
    head.append(sep, style="muted")
    head.append(f"{messages.text('stream.tool.unknown_after_crash')}{sep}{risk}", style="warning")
    body = Text(messages.text("stream.tool.no_retry", reason=reason), style="body")
    get_console().print(block(head, body, form="rule_flush", rule_style="left_rule.warning"))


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
        held = get_event_stream_state().deferred_call_block
        if held is not None and get_renderer(held.name).result_supersedes_call:
            if held.name in {"bash_output", "shell_output", "bash_kill", "shell_kill"}:
                start_retained_tool(held)
            return
        flush_deferred_tool_call()
        return
    get_display().hide()
    name = str(event.payload.get("name", "tool"))
    # Approval is an execution gate, not a boundary for the read-only batch.
    if decision != "require_approval" or not is_read_only_batch_tool(name):
        _flush_read_only_batch()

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
        "deny": ("danger", "left_rule.danger", messages.text("stream.tool.policy_denied")),
    }.get(decision, ("warning", "left_rule.warning", f"policy{LABEL_SEP}{decision}"))

    body = Text(str(reason) if reason else messages.text("stream.tool.no_reason"), style="body")
    head = Text.assemble(
        (f"policy{LABEL_SEP}{display_tool_name(name)}", "label.tool"),
        (LABEL_SEP, "muted"),
        (title, label_style),
    )
    get_console().print(block(head, body, form="rule_flush", rule_style=rule_style))


def _on_safety_reviewed(event: Event) -> None:
    # Any verdict ends the transient spinner status; only the safe verdict
    # resolves authorization here (it auto-approves without an approval
    # panel), so the held call block is committed with the verdict on its
    # head line. uncertain/dangerous/unavailable keep the block held for the
    # approval panel that follows.
    get_display().clear_safety_review()
    if str(event.payload.get("verdict", "")) != "safe":
        remember_safety_verdict(event.payload)
        return
    get_display().hide()
    _flush_read_only_batch()
    name = str(event.payload.get("name", "") or "tool")
    sep = LABEL_SEP
    # The reviewer actually judged this command, so surface the `safe`
    # verdict — that is information, not ceremony. The reviewer model stays in
    # the durable event for audit but is kept off the transcript, and the
    # "auto approved" word is dropped (auto-approval under the user's mode
    # needs no per-call label).
    note = Text()
    note.append("safe", style="success")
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
        print_tool_renderable(line)
