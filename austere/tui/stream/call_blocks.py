"""Held call block 的持有 / 提交 / 丢弃，以及两个抑制集。

TOOL_CALL_STARTED 在 policy / safety / approval 解析之前就到，所以调用块要一直
held 到授权结局已知，才带着结局打一次。工具是顺序执行的，一个槽位就够。

抑制集是同一件事的另一面：结局已经在别处打过了（审批面板、调用头上的
`… · canceled`），随后的 DENIED / 结果详情就不该再重复一遍。
"""

from __future__ import annotations

import json
from typing import Any

from rich.console import Group, RenderableType
from rich.text import Text

from austere.tui import messages
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP
from austere.tui.stream.commit import print_tool_renderable
from austere.tui.stream.read_batch import _find_read_only_batch_call, _finish_read_only_batch_call
from austere.tui.stream.retained import start_retained_tool, take_retained_tool
from austere.tui.stream.state import get_event_stream_state
from austere.tui.tools import ToolRenderContext, get_renderer

# Tools whose approval panel already displayed the full change/document, so a
# human-approved completion collapses to one line instead of repeating it:
# the write tools' diff panels, and the plan review panel (exit_plan_mode's
# ok result carries the approved plan on display_metadata["plan_document"]
# for the unreviewed path).
_WRITE_RESULT_SUPPRESS_TOOLS = frozenset({"write_file", "update_file", "exit_plan_mode"})


def _defer_call_block(ctx: ToolRenderContext) -> None:
    state = get_event_stream_state()
    state.deferred_call_block = ctx
    state.deferred_call_note = None


def _reset_deferred_call_block() -> None:
    state = get_event_stream_state()
    state.deferred_call_block = None
    state.deferred_call_note = None


def hold_deferred_call_note(note: Text) -> bool:
    """Attach a decision note to the held call block without printing it yet.

    Used by fast write tools whose approved call and ok result would otherwise
    be two near-identical lines: the block stays held (note attached) and the
    completion handler prints one merged line. Returns False when nothing is
    held.
    """
    state = get_event_stream_state()
    if state.deferred_call_block is None:
        return False
    state.deferred_call_note = note
    return True


def record_read_only_approval(ctx: ToolRenderContext, *, approved: bool, note: Text) -> bool:
    index = _find_read_only_batch_call(ctx)
    if index is None:
        return False
    if approved:
        return True
    entry = get_event_stream_state().read_only_batch[index]
    ctx = ToolRenderContext(
        name=entry.name,
        arguments=entry.arguments,
        display_arguments=entry.display_arguments,
        status=ctx.status,
    )
    return _finish_read_only_batch_call(
        ctx, _with_head_note(get_renderer(ctx.name).render_call(ctx), note), bullet_style="danger"
    )


def _flush_interrupted_read_calls() -> None:
    # No completion follows a turn boundary. An approval request must not make
    # an unfinished read look successful, even when replay has no UI callback.
    for entry in list(get_event_stream_state().read_only_batch):
        if entry.approval_requested and entry.status == "started":
            record_read_only_approval(
                ToolRenderContext(
                    name=entry.name,
                    arguments=entry.arguments,
                    display_arguments=entry.display_arguments,
                    status="interrupted",
                ),
                approved=False,
                note=Text(messages.text("transcript.interrupted"), style="danger"),
            )


def _pop_deferred_call() -> tuple[ToolRenderContext | None, Text | None]:
    state = get_event_stream_state()
    ctx, note = state.deferred_call_block, state.deferred_call_note
    state.deferred_call_block = None
    state.deferred_call_note = None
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
    print_tool_renderable(renderable, bullet_style=bullet_style, block_id=take_retained_tool(ctx))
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
    state = get_event_stream_state()
    if state.deferred_call_block is None:
        return
    note = Text()
    if state.deferred_call_note is not None and state.deferred_call_note.plain:
        # Keep the authorization decision that was already attached (a safety
        # verdict); the interruption is an additional fact, not a replacement.
        note.append_text(state.deferred_call_note)
        note.append(LABEL_SEP, style="muted")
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
    ctx = get_event_stream_state().deferred_call_block
    if ctx is None:
        return False
    renderer = get_renderer(ctx.name)
    if not renderer.is_merged_execution(ctx):
        return False
    if note is not None and note.plain:
        hold_deferred_call_note(note)
    if ctx.name != "explore" or ctx.arguments.get("run_in_background") is False:
        start_retained_tool(ctx)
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
        head.append(LABEL_SEP, style="muted")
        head.append_text(note)
    return renderable


def suppress_next_denied_trace(tool_name: str, arguments: dict[str, Any]) -> None:
    """Silence the TOOL_DENIED event that follows a canceled approval.

    The decision already printed on the call head ("… · canceled"); the
    denied observation's boilerplate reason would repeat it. Denials that
    never went through the approval dialog (policy deny, headless port) are
    not registered here and still print.
    """
    get_event_stream_state().suppressed_denied_traces.add(_tool_call_key(tool_name, arguments))


def _consume_suppressed_denied_trace(name: str, arguments: Any) -> bool:
    if not isinstance(arguments, dict):
        return False
    suppressed = get_event_stream_state().suppressed_denied_traces
    key = _tool_call_key(name, arguments)
    if key not in suppressed:
        return False
    suppressed.remove(key)
    return True


def suppress_next_write_result_detail(tool_name: str, arguments: dict[str, Any]) -> None:
    """Suppress the next live result detail after a human approval.

    The approval panel already showed the full change (diff / new content /
    reviewed plan), so the completion only needs a status line — printing the
    content again would double it in the transcript.
    """
    if tool_name not in _WRITE_RESULT_SUPPRESS_TOOLS:
        return
    get_event_stream_state().suppressed_write_result_details.add(_tool_call_key(tool_name, arguments))


def _consume_suppressed_write_result_detail(ctx: ToolRenderContext) -> bool:
    if ctx.name not in _WRITE_RESULT_SUPPRESS_TOOLS:
        return False
    suppressed = get_event_stream_state().suppressed_write_result_details
    key = _tool_call_key(ctx.name, ctx.arguments)
    if key not in suppressed:
        return False
    suppressed.remove(key)
    return ctx.status == "ok"


def _tool_call_key(name: str, arguments: dict[str, Any]) -> str:
    return json.dumps(
        {"name": name, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
