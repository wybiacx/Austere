"""回放条目的块打印器，以及现场/回放共用的用户消息回显。

事件回放的驱动不在这里：它要把录制事件喂回事件流，而事件流又要打这里的
通知/回显块，两边互为依赖。驱动住在 `austere/tui/replay.py`（编排层），
本模块只负责「一条回放条目长什么样」，不认识事件流。
"""

from __future__ import annotations

from rich.console import Console, ConsoleOptions, RenderResult
from rich.padding import Padding
from rich.segment import Segment
from rich.text import Text

from austere.tui import messages
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.layout import section_rule
from austere.tui.markdown import CJKText, CompactMarkdown
from austere.tui.theme import GLYPHS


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


def print_replayed_user_prompt(content: str, *, steer: bool = False) -> None:
    # Match the live echo: a background-highlighted block (no rule wrapper),
    # separated from the surrounding replay output by the lazy-gap protocol —
    # which `print_user_message` now enters on its own, live and replay alike.
    print_user_message(content, label=messages.text("stream.steer.label") if steer else "")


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
