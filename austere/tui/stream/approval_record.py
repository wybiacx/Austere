"""审批决策在聊天记录里留下的痕迹，live 与回放共用（D51）。

审批面板本身是瞬态的；聊天记录保留的是从 TOOL_CALL_STARTED 起被扣住的调用块，
决策写在它的头行上（`… · canceled`、`… · dangerous`）。live 时由审批面板
（`approval.py`）在用户作出决定的那一刻调用 `apply_approval_decision`；回放没有
面板，由调用自己的结局事件补上同一份记录：拒绝结果的原因是「用户取消审批」，
或安全审查留下的结论还没被面板认领。两边走同一段代码，记录才不会分叉。
"""

from __future__ import annotations

from collections.abc import Callable
from copy import copy
from typing import Any

from rich.text import Text

from austere.app.frontend import EXIT_PLAN_MODE_TOOL
from austere.tui import messages
from austere.tui.console import OutputMargin, get_console
from austere.tui.layout import LABEL_SEP, display_tool_name
from austere.tui.stream.call_blocks import (
    _tool_call_key,
    flush_deferred_tool_call,
    hold_deferred_call_note,
    hold_execution_call,
    record_read_only_approval,
    suppress_next_denied_trace,
)
from austere.tui.stream.commit import print_tool_renderable
from austere.tui.stream.retained import take_retained_tool
from austere.tui.stream.state import _ReviewedWrite, get_event_stream_state
from austere.tui.theme import GLYPHS
from austere.tui.tools import ToolRenderContext, get_renderer

# Tools whose approval panel IS the record of what was reviewed (the result
# line only reports ok): the reviewed detail is committed with the decision.
RECORD_DETAIL_TOOLS = frozenset({"write_file", "update_file", EXIT_PLAN_MODE_TOOL})

# Safety verdicts loud enough to note on the call head, with their wording and
# style. A safe verdict resolves authorization itself (tool_events).
_VERDICTS = {
    "unavailable": ("approval.safety.unavailable", "muted"),
    "dangerous": ("approval.safety.verdict.dangerous", "danger"),
    "uncertain": ("approval.safety.verdict.uncertain", "warning"),
}


def remember_reviewed_write(ctx: ToolRenderContext, block_id: int | None) -> None:
    store = get_console().transcript
    if ctx.name in {"write_file", "update_file"} and store is not None and block_id is not None:
        get_event_stream_state().reviewed_writes.append(_ReviewedWrite(ctx, store, block_id))


def finish_reviewed_write(ctx: ToolRenderContext) -> bool | None:
    """Consume a reviewed record: True if updated, False if lost, None if absent."""
    records = get_event_stream_state().reviewed_writes
    for index, record in enumerate(records):
        source = record.context
        if source.name != ctx.name or (source.run_id and ctx.run_id and source.run_id != ctx.run_id):
            continue
        if source.tool_call_id and ctx.tool_call_id:
            if source.tool_call_id != ctx.tool_call_id:
                continue
        elif source.arguments != ctx.arguments:
            continue
        records.pop(index)
        store = record.store
        if store is not get_console().transcript or record.block_id not in store.positions:
            return False
        previous = store.blocks[store.positions[record.block_id]]
        style = get_renderer(ctx.name).result_bullet_style(ctx)

        def marked(objects, marker_style):
            result = []
            for obj in objects:
                # Never mutate the old block: selection snapshots may still own it.
                if isinstance(obj, OutputMargin):
                    obj = copy(obj)
                    obj.marker = GLYPHS["response_prefix"]
                    obj.marker_style = marker_style
                result.append(obj)
            return tuple(result)

        details = marked(previous.details, style) if previous.details is not None else None
        store.update(record.block_id, marked(previous.objects, style), previous.options, details=details)
        return True
    return None


def _verdict_key(tool_call_id: str, name: str, command: str) -> str:
    # SAFETY_REVIEWED and the call's own events all carry the model's call id;
    # name + command is only the fallback for a port that leaves it empty.
    return f"id:{tool_call_id}" if tool_call_id else f"cmd:{name}:{command}"


def _command(arguments: Any) -> str:
    return str(arguments.get("command", "")) if isinstance(arguments, dict) else ""


def loud_verdict(payload: dict[str, Any]) -> str | None:
    """The verdict word a SAFETY_REVIEWED payload leaves on the record, if any."""
    if payload.get("unavailable"):
        return "unavailable"
    verdict = str(payload.get("verdict", "") or "")
    return verdict if verdict in _VERDICTS else None


def remember_safety_verdict(payload: dict[str, Any]) -> None:
    """Hold a loud verdict until the approval decision records it."""
    verdict = loud_verdict(payload)
    if verdict is not None:
        key = _verdict_key(
            str(payload.get("tool_call_id", "") or ""),
            str(payload.get("name", "") or ""),
            str(payload.get("command", "") or ""),
        )
        get_event_stream_state().pending_safety_verdicts[key] = verdict


def take_safety_verdict(name: str, arguments: Any, tool_call_id: str = "") -> str | None:
    """The verdict held for this call, claimed (no other record may use it)."""
    key = _verdict_key(tool_call_id, name, _command(arguments))
    return get_event_stream_state().pending_safety_verdicts.pop(key, None)


def is_denial_recorded(name: str, arguments: Any) -> bool:
    """Whether an approval panel already recorded this call's cancel."""
    if not isinstance(arguments, dict):
        return False
    return _tool_call_key(name, arguments) in get_event_stream_state().suppressed_denied_traces


def approval_note(*, approved: bool, verdict: str | None) -> Text:
    """`canceled`, the verdict, or both (`canceled · dangerous`); empty for a
    plain approval, which is silent — the call block is the record."""
    note = Text()
    if not approved:
        note.append(messages.text("approval.note.canceled"), style="warning")
    if verdict in _VERDICTS:
        key, style = _VERDICTS[verdict]
        if note.plain:
            note.append(LABEL_SEP, style="muted")
        note.append(messages.text(key), style=style)
    return note


def apply_approval_decision(
    name: str,
    arguments: dict[str, Any],
    *,
    approved: bool,
    verdict: str | None,
    tool_call_id: str = "",
    run_id: str = "",
    suppress_denial: bool = True,
    print_record_detail: Callable[[], None] | None = None,
) -> None:
    """Commit the durable trace of an approval decision.

    `suppress_denial` silences the TOOL_DENIED event that follows a live
    cancel (it would only repeat the record); a replay records the cancel
    while handling that very event and passes False. `print_record_detail`
    commits the reviewed detail of an approved write — the live panel has it,
    a replay draws the result's own detail instead.
    """
    sep = LABEL_SEP
    take_safety_verdict(name, arguments, tool_call_id)
    if not approved and suppress_denial:
        suppress_next_denied_trace(name, arguments)
    note = approval_note(approved=approved, verdict=verdict)
    if approved and name in RECORD_DETAIL_TOOLS and hold_deferred_call_note(note):
        # Fast write tools: keep the block held so the completion handler prints
        # one merged line (bare call head, no "accepted" ceremony) instead of
        # two near-identical neighbors. The reviewed detail commits now.
        if print_record_detail is not None:
            print_record_detail()
        return
    if record_read_only_approval(
        ToolRenderContext(name=name, arguments=arguments, status="denied" if not approved else ""),
        approved=approved,
        note=note,
    ):
        return
    if approved and hold_execution_call(note):
        # Merged-execution tools (bash/shell): the command stays in the live
        # toolbar while it runs and the completion prints one merged block
        # with the decision note folded into its head.
        return
    renderer = get_renderer(name)
    # suppress_call tools (web_search/web_fetch) never print a generic
    # "approval · <tool>" line: a plain approval is SILENT (the result block
    # below is the whole record), and a cancel commits the tool's OWN head
    # (WebSearch · "query") led by a red ● — the same block shape as a result,
    # not an approval-flavored line. Only a surfaced safety verdict falls back
    # to the standalone line. Other tools keep their degenerate-fallback record.
    if renderer.suppress_call and verdict is None:
        if not approved:
            ctx = ToolRenderContext(name=name, arguments=arguments, tool_call_id=tool_call_id, run_id=run_id)
            head = Text()
            head.append(display_tool_name(name), style="label.tool")
            suffix = renderer.approval_title_suffix(ctx)
            if suffix:
                head.append(sep, style="muted")
                head.append(suffix, style="label.tool")
            head.append(sep, style="muted")
            head.append(messages.text("approval.note.canceled"), style="warning")
            print_tool_renderable(head, bullet_style="danger", block_id=take_retained_tool(ctx))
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
        line.append(display_tool_name(name), style="label.tool")
        bullet_style: str | None = None
        if not approved:
            bullet_style = "danger"
            if verdict in _VERDICTS:
                key, style = _VERDICTS[verdict]
                line.append(sep, style="muted")
                line.append(messages.text(key), style=style)
        elif note.plain:
            line.append(sep, style="muted")
            line.append_text(note)
        print_tool_renderable(line, bullet_style=bullet_style)
    if approved and name in RECORD_DETAIL_TOOLS and print_record_detail is not None:
        print_record_detail()
