"""工具实时输出窗口：累积、环形裁剪、live 尾巴与提交块。

窗口是**装配期**的东西：TOOL_OUTPUT_DELTA 往里追加行，live 工具尾巴读它的最后
N 行，完成时它或者被渲染成提交块（非 merged 工具），或者被丢弃（merged 工具从
`ctx.result_text` 重新渲染，一套版式，无流式/非流式漂移）。
"""

from __future__ import annotations

from typing import Any

from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.text import Text

from austere.tui import messages
from austere.tui.blocks import ClampedOutput, block, branch_row_body_options
from austere.tui.layout import LABEL_SEP, count_phrase, display_tool_name
from austere.tui.layout.ansi import OutputDecoder, output_lines
from austere.tui.stream.state import _ToolOutputWindow, get_event_stream_state
from austere.tui.tools import get_renderer

_TOOL_OUTPUT_BOX_LINES = 6
_TOOL_OUTPUT_HEADER_LINES = 2
_TOOL_OUTPUT_RAW_LINE_LIMIT = 500


def _tool_output_key(payload: dict[str, Any]) -> str:
    invocation_id = str(payload.get("invocation_id") or "")
    if invocation_id:
        return f"invocation:{invocation_id}"
    tool_call_id = str(payload.get("tool_call_id") or "")
    if tool_call_id:
        return f"tool-call:{tool_call_id}"
    return f"name:{payload.get('name') or 'tool'}"


def _append_tool_output(window: _ToolOutputWindow, stream: str, text: str) -> None:
    ansi = get_renderer(window.name).ansi_output
    if window.pending_text and stream != window.pending_stream:
        _append_tool_output_line(window, window.pending_text, window.pending_styled if ansi else None)
        window.pending_text = ""
        window.pending_styled = Text()
    window.pending_stream = stream
    decoder = None
    if ansi:
        if stream not in window.decoders:
            window.decoders[stream] = OutputDecoder()
        decoder = window.decoders[stream]

    parts = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for index, part in enumerate(parts):
        window.pending_text += part
        if decoder is not None:
            window.pending_styled.append_text(decoder.feed(part))
        if index < len(parts) - 1:
            _append_tool_output_line(window, window.pending_text, window.pending_styled if ansi else None)
            window.pending_text = ""
            window.pending_styled = Text()


def _note_tool_output_omission(window: _ToolOutputWindow, omitted_lines: int) -> None:
    """Account for a delta whose head the producer dropped.

    The unterminated line cannot be continued across the gap, so it is closed
    as is; the dropped span counts at least one line even without a newline.
    """
    if window.pending_text:
        ansi = get_renderer(window.name).ansi_output
        _append_tool_output_line(window, window.pending_text, window.pending_styled if ansi else None)
        window.pending_text = ""
        window.pending_styled = Text()
    window.omitted += max(1, omitted_lines)


def _append_tool_output_line(window: _ToolOutputWindow, line: str, styled: Text | None = None) -> None:
    # The one place complete lines converge, so the one place to tally them.
    # The subagent's sync path has no channel to the frontend other than this
    # stream, so its live head's `N tools` is counted here from the marker the
    # renderer declares — never from a bare glyph, which another tool's stdout
    # could carry.
    marker = get_renderer(window.name).live_tool_call_marker
    if marker and line.startswith(marker):
        window.tool_calls += 1
    window.lines.append(line)
    if styled is not None:
        window.styled_lines.append(styled)
    while len(window.lines) > _TOOL_OUTPUT_RAW_LINE_LIMIT:
        window.lines.pop(0)
        if window.styled_lines:
            window.styled_lines.pop(0)
        window.omitted += 1


def _tool_output_tail_lines(window: _ToolOutputWindow) -> list[str]:
    """Last N lines for the live toolbar tail (incl. the unterminated one).

    The budget is the renderer's when it declares one — a tool whose progress
    lines are long and low-density keeps a shorter box.
    """
    lines = _tool_output_window_lines(window)
    budget = get_renderer(window.name).live_output_max_lines or _TOOL_OUTPUT_BOX_LINES
    return lines[-budget:]


def _tool_output_window_lines(window: _ToolOutputWindow) -> list[str]:
    """The window's buffered lines, incl. the unterminated tail.

    Lines, not one rejoined text: the buffer's line boundaries are the ones the
    stream drew (`\\n` only), and handing them over intact is what keeps the
    clamp from re-splitting them (see `ClampedOutput`).

    stdout and stderr render identically — no `[stderr]` marker, no distinct
    colour. The merged (non-streamed) result already shows raw interleaved
    output, so dropping the marker keeps streamed and committed consistent."""
    lines = list(window.lines)
    if window.pending_text:
        lines.append(window.pending_text)
    return lines


def _tool_output_styled_lines(window: _ToolOutputWindow) -> tuple[Text, ...] | None:
    if not get_renderer(window.name).ansi_output:
        return None
    # A directly constructed window may contain historical lines, not deltas.
    if not window.decoders:
        return tuple(output_lines(_tool_output_window_lines(window)))
    lines = tuple(window.styled_lines)
    if window.pending_text:
        lines = (*lines, window.pending_styled.copy())
    return lines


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
        glyph_style = "left_rule.tool" if self.ok else "left_rule.danger"
        lines = _tool_output_window_lines(self.window)
        if not lines:
            head = _tool_output_head(self.window.name, latest=False, ok=self.ok, status=self.status, extra=self.extra)
            empty = Text(messages.text("stream.tool_output.empty"), style="muted")
            yield block(head, empty, rule_style=glyph_style)
            return

        # The running box shows the LAST lines (what just happened), through the
        # same clamp every committed block uses — including its ring-buffer
        # losses, so the footer counts everything the reader cannot see, not
        # just what this render dropped.
        body = ClampedOutput(
            _tool_output_styled_lines(self.window) or lines,
            max_lines=body_budget,
            tail=True,
            extra_omitted=self.window.omitted,
        )
        omitted = body.omitted_count(console, branch_row_body_options(options))
        head = _tool_output_head(self.window.name, latest=omitted > 0, ok=self.ok, status=self.status, extra=self.extra)
        yield block(head, body, rule_style=glyph_style)


def _tool_output_head(name: str, *, latest: bool, ok: bool = True, status: str = "ok", extra: str = "") -> Text:
    sep = LABEL_SEP
    head = Text()
    head.append(display_tool_name(name), style="label.tool")
    head.append(sep, style="muted")
    head.append(messages.text("stream.tool_output.label"), style="label.tool")
    if latest:
        head.append(sep, style="muted")
        shown = _TOOL_OUTPUT_BOX_LINES - _TOOL_OUTPUT_HEADER_LINES
        latest_label = messages.text("stream.tool_output.latest", lines=count_phrase(shown, "line"))
        head.append(latest_label, style="muted")
    if not ok:
        # Failure stays loud even folded into the output head.
        head.append(sep, style="muted")
        head.append(status, style="danger")
    if extra:
        head.append(sep, style="muted")
        head.append(extra, style="muted")
    return head


def _consume_streamed_tool_output(payload: dict[str, Any]) -> _ToolOutputWindow | None:
    key = _tool_output_key(payload)
    return get_event_stream_state().tool_output_windows.pop(key, None)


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
