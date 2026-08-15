"""回放条目的块打印器与内存回放，以及现场/回放共用的用户消息回显。

事件回放的驱动不在这里：它要把录制事件喂回事件流，而事件流又要打这里的
通知/回显块，两边互为依赖。驱动住在 `austere/tui/replay.py`（编排层），
本模块只负责「一条回放条目长什么样」，不认识事件流。
"""

from __future__ import annotations

from rich.console import Console, ConsoleOptions, RenderResult
from rich.padding import Padding
from rich.segment import Segment
from rich.text import Text

from austere.app.views import (
    ReplayApprovedPlan,
    ReplayEviction,
    ReplayMessage,
    ReplaySummary,
    ReplayToolResult,
    ReplayView,
)
from austere.tui import messages
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP, display_tool_name, section_rule
from austere.tui.markdown import CJKText, CompactMarkdown
from austere.tui.theme import GLYPHS
from austere.tui.tools import ToolRenderContext, get_renderer


class _UserMessageLine:
    """Render one source line as CJK-aware, full-width highlighted rows."""

    def __init__(self, text: CJKText) -> None:
        self.text = text

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        style = console.get_style("user_message")
        lines = console.render_lines(self.text, options, pad=False)
        for line in lines:
            cell_width = sum(segment.cell_length for segment in line)
            yield from line
            if cell_width < options.max_width:
                yield Segment(" " * (options.max_width - cell_width), style)
            yield Segment.line()


def print_user_message(text: str, *, label: str = "") -> None:
    """Echo a user message into the transcript with the full-width highlight.

    Shared by the live prompt echo (adapter) and resume/replay so both render
    identically — a background-highlighted block, never rule-wrapped.

    The echo is a screen-level block in the lazy-gap protocol: it settles the
    blank the transcript owes on the way in and hands a new debt back on the way
    out. Taking the gap here is load-bearing — the debt a slash screen or the
    banner leaves behind is settled by the NEXT committed print, and the echo is
    it. The live region's blank cannot stand in: it is drawn inside the
    prompt_toolkit application, which `patch_stdout` erases before writing to
    scrollback, so it never lands there.
    """
    display = get_display()
    display.begin_screen()
    console = get_console()
    for index, line_text in enumerate(text.split("\n")):
        line = CJKText(style="user_message")
        if index == 0:
            line.append(f"{GLYPHS['prompt_prefix']} ", style="user_message.prompt")
            if label:
                line.append(f"{label} ", style="muted")
        else:
            line.append("  ")
            if label:
                line.append(" " * (len(label) + 1))
        line.append(line_text, style="user_input")
        # 顶格：整行背景高亮要覆盖到左 gutter，margin 列必须在高亮 span 内。
        console.print(_UserMessageLine(line), margin=False)
    display.end_screen()


def print_replayed_user_prompt(content: str) -> None:
    # Match the live echo: a background-highlighted block (no rule wrapper),
    # separated from the surrounding replay output by the lazy-gap protocol —
    # which `print_user_message` now enters on its own, live and replay alike.
    print_user_message(content)


def print_replayed_approved_plan(plan_text: str) -> None:
    console = get_console()
    get_display().begin_screen()
    console.print(section_rule(messages.text("screens.title.approved_plan")))
    # 跨节复用 `tools.*`：回放的空计划与 exit_plan_mode 审批面板的空计划是同一句
    # 兜底，两处必须一起变。改 `tools.plan.empty` 会牵动本屏。
    empty = messages.text("tools.plan.empty")
    console.print(Padding(CompactMarkdown(plan_text or empty), (0, 0, 0, 2)))
    console.print(section_rule())
    get_display().end_screen()


def print_replayed_summary(summary_text: str) -> None:
    console = get_console()
    get_display().begin_screen()
    console.print(Text("summary", style="muted"))
    console.print(Padding(CompactMarkdown(summary_text), (0, 0, 0, 2)))
    get_display().end_screen()


def print_replayed_eviction(text: str) -> None:
    console = get_console()
    get_display().begin_screen()
    console.print(Text(text, style="muted"))
    get_display().end_screen()


def print_memory_replay(view: ReplayView) -> None:
    console = get_console()
    if not view.entries:
        return
    get_display().begin_screen()
    console.print(section_rule(messages.text("screens.title.replay")))
    for entry in view.entries:
        if isinstance(entry, ReplayMessage):
            if entry.role == "user" and entry.text:
                print_replayed_user_prompt(entry.text)
            elif entry.role == "assistant":
                if entry.text or entry.tool_names:
                    get_display().begin_screen()
                    console.print(Text("assistant", style="body"))
                if entry.text:
                    console.print(Padding(CompactMarkdown(entry.text), (0, 0, 0, 2)))
                if entry.tool_names:
                    console.print(
                        Padding(
                            Text(
                                messages.text(
                                    "screens.replay.tool_calls",
                                    names=", ".join(display_tool_name(n) for n in entry.tool_names),
                                ),
                                style="muted",
                            ),
                            (0, 0, 0, 2),
                        )
                    )
                if entry.text or entry.tool_names:
                    get_display().end_screen()
        elif isinstance(entry, ReplayApprovedPlan):
            print_replayed_approved_plan(entry.text)
        elif isinstance(entry, ReplayToolResult):
            status_line = _replay_tool_status_line(entry)
            renderer = get_renderer(entry.tool_name)
            result = renderer.render_result(
                ToolRenderContext(
                    name=entry.tool_name,
                    arguments=entry.arguments,
                    display_arguments=entry.display_arguments,
                    status=entry.status,
                    result_text=entry.text,
                    display_diff=entry.display_diff,
                    display_metadata=entry.display_metadata,
                )
            )
            # Render first, open the entry only if it has something to show: a
            # quiet success (read_file & co. return None) must not book a
            # separating blank for a block that never prints.
            if status_line or result is not None:
                get_display().begin_screen()
                if status_line:
                    console.print(Padding(status_line, (0, 0, 0, 2)))
                if result is not None:
                    console.print(Padding(result, (0, 0, 0, 2)))
                get_display().end_screen()
        elif isinstance(entry, ReplaySummary):
            print_replayed_summary(entry.text)
        elif isinstance(entry, ReplayEviction):
            print_replayed_eviction(entry.text)
    get_display().begin_screen()
    console.print(section_rule())
    get_display().end_screen()


def _replay_tool_status_line(entry: ReplayToolResult) -> Text | None:
    if not (entry.status_detail or entry.provider or entry.risk):
        return None
    meta: list[str] = []
    status = entry.status_detail or entry.status
    # Success stays silent of the status word (Unix philosophy): the journal
    # marks a successful call "completed" and the result "ok" — hide both, and
    # surface only a genuine problem (error/failed/denied/canceled/
    # unknown_after_crash). provider/risk meta still print when present.
    if status and status not in ("ok", "completed"):
        meta.append(status)
    if entry.provider:
        meta.append(f"provider={entry.provider}")
    if entry.risk:
        meta.append(f"risk={entry.risk}")
    if not meta:
        return None
    # Mirror the live tool-line grammar so replay matches: the tool name carries
    # the slate-blue `label.tool` hue, separators and metadata stay muted.
    sep = LABEL_SEP
    line = Text()
    line.append(display_tool_name(entry.tool_name), style="label.tool")
    for item in meta:
        line.append(sep, style="muted")
        line.append(item, style="muted")
    return line
