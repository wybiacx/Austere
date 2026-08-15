"""块进 scrollback 的唯一出口。

每一个 transcript 块——工具块、只读 2b 行、通知气泡、审批决策记录——都经这里落盘，
所以块间空行的惰性协议（`DisplayManager.transcript_gap_before_tool`）与 gutter 的
● 标记也只在这里施加一次。
"""

from __future__ import annotations

from rich.console import Group, RenderableType
from rich.text import Text

from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.theme import GLYPHS


def print_tool_renderable(renderable: RenderableType, *, bullet_style: str | None = None) -> None:
    console = get_console()
    if get_display().transcript_gap_before_tool(_is_compact_tool_renderable(renderable)):
        console.print()
    if bullet_style is not None:
        # A ● bullet in the far-left gutter of the first line (the head): green
        # on a successful command, red on a failure — a scannable exit signal.
        console.print(renderable, marker=GLYPHS["response_prefix"], marker_style=bullet_style)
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
