"""Session-local tool blocks; execution identity is separate from presentation identity."""

from __future__ import annotations

import time
from dataclasses import replace

from rich.text import Text

from austere.tui import messages
from austere.tui.blocks.activity import ToolActivity
from austere.tui.console import OutputMargin, get_console
from austere.tui.layout import LABEL_SEP, count_phrase, format_turn_duration
from austere.tui.layout.animation import pulse_bullet_fragment
from austere.tui.layout.ansi import output_lines
from austere.tui.stream.commit import print_tool_renderable
from austere.tui.stream.read_batch import format_subagent_action
from austere.tui.stream.state import _RetainedTool, get_event_stream_state
from austere.tui.tools import ToolRenderContext, get_renderer


def retained_tool(ctx: ToolRenderContext) -> _RetainedTool | None:
    for record in reversed(get_event_stream_state().retained_tools.values()):
        source = record.context
        if ctx.invocation_id and source.invocation_id:
            if ctx.invocation_id == source.invocation_id:
                return record
            continue
        if ctx.tool_call_id and source.tool_call_id:
            if ctx.tool_call_id == source.tool_call_id:
                return record
            continue
        if source.name == ctx.name and (not ctx.arguments or ctx.arguments == source.arguments):
            return record
    return None


def _activity(record: _RetainedTool, elapsed: float, *, expanded=False) -> ToolActivity:
    ctx = record.context
    renderer = get_renderer(ctx.name)
    if record.pending:
        return ToolActivity(LABEL_SEP.join((renderer.label(ctx), messages.text("transcript.pending_tool"))), elapsed)
    if record.label:
        return ToolActivity(record.label, elapsed, shimmer=True)
    parts = [renderer.label(ctx)]
    suffix = renderer.live_head_suffix(ctx)
    if suffix:
        parts.append(suffix)
    if record.tool_calls:
        parts.append(count_phrase(record.tool_calls, "tool"))
    parts.append(format_turn_duration(elapsed))
    lines = record.detail_lines if expanded else record.lines
    if ctx.name == "explore":
        lines = tuple(format_subagent_action(line) for line in lines)
    return ToolActivity(
        LABEL_SEP.join(parts),
        elapsed,
        command=renderer.live_context_line(ctx),
        command_lines=None if expanded else renderer.live_context_max_lines,
        lines=lines,
        separate_lines=ctx.name == "explore",
        output_max_lines=None if expanded else (renderer.live_output_max_lines or 6),
        styled_lines=record.styled_detail_lines if expanded else record.styled_lines,
        output_max_width=renderer.output_max_width,
    )


def start_retained_tool(ctx: ToolRenderContext, *, label: str = "", pending=False) -> _RetainedTool | None:
    if get_console().transcript is None:
        return None
    existing = retained_tool(ctx)
    if existing is not None:
        if existing.pending and not pending:
            existing.pending = False
            existing.started = time.monotonic()
            _refresh(existing, content=True)
        return existing
    record = _RetainedTool(-1, ctx, time.monotonic(), label=label, pending=pending)
    style, _ = pulse_bullet_fragment(0)
    record.block_id = print_tool_renderable(_activity(record, 0), bullet_style=style.removeprefix("fg:"))
    get_event_stream_state().retained_tools[record.block_id] = record
    return record


def update_retained_tool(
    ctx: ToolRenderContext,
    lines: tuple[str, ...],
    tool_calls: int = 0,
    *,
    detail_lines=(),
    styled_lines: tuple[Text, ...] | None = None,
    styled_detail_lines: tuple[Text, ...] | None = None,
) -> None:
    record = start_retained_tool(ctx)
    if record is not None:
        record.lines, record.tool_calls = lines, tool_calls
        record.detail_lines = detail_lines
        if get_renderer(ctx.name).ansi_output:
            record.styled_lines = styled_lines if styled_lines is not None else tuple(output_lines(lines))
            record.styled_detail_lines = (
                styled_detail_lines if styled_detail_lines is not None else tuple(output_lines(detail_lines))
            )
        _refresh(record, content=True)


def _refresh(record: _RetainedTool, *, content: bool) -> None:
    store = get_console().transcript
    if store is None or record.block_id not in store.positions:
        return
    elapsed = max(0.0, time.monotonic() - record.started)
    style, glyph = pulse_bullet_fragment(elapsed)
    body = OutputMargin(
        _activity(record, elapsed),
        get_console().output_margin_columns,
        marker=glyph,
        marker_style=style.removeprefix("fg:"),
    )
    details = None
    if record.context.name in {"bash", "run_bash", "shell", "bash_output", "shell_output"}:
        details = (
            OutputMargin(
                _activity(record, elapsed, expanded=True),
                get_console().output_margin_columns,
                marker=glyph,
                marker_style=style.removeprefix("fg:"),
            ),
        )
    store.update(record.block_id, (body,), {}, details=details, content=content)


def refresh_retained_tools() -> None:
    for record in get_event_stream_state().retained_tools.values():
        _refresh(record, content=False)


def take_retained_tool(ctx: ToolRenderContext) -> int | None:
    record = retained_tool(ctx)
    if record is None:
        return None
    get_event_stream_state().retained_tools.pop(record.block_id)
    return record.block_id


def finish_retained_tools() -> None:
    # Missing terminal events must never leave an old animation running forever.
    for record in tuple(get_event_stream_state().retained_tools.values()):
        ctx = replace(record.context, status="error", result_text=messages.text("transcript.interrupted"))
        result = get_renderer(ctx.name).render_result(ctx) or Text(ctx.result_text, style="warning")
        print_tool_renderable(result, block_id=take_retained_tool(ctx), bullet_style="warning")
