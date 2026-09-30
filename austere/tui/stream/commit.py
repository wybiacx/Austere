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


def print_tool_renderable(
    renderable: RenderableType,
    *,
    bullet_style: str | None = None,
    block_id: int | None = None,
    details: RenderableType | None = None,
) -> int | None:
    console = get_console()
    # 带 ● 的 renderable 一律按块计（D10：● 标一个事件），哪怕它只有一行——
    # 后台 spawn 确认 `● Explore · … · background` 就是这样一行，它与紧随其后的
    # 只读 2b 行本是两次行为，紧排会读成同一块的两行。
    compact = bullet_style is None and _is_compact_tool_renderable(renderable)
    if block_id is None:
        if get_display().transcript_gap_before_tool(compact):
            console.print()
    elif console.transcript is not None and console.transcript.body_count:
        # Updating an earlier call must not change the spacing owed by newer output.
        if console.transcript.blocks[console.transcript.body_count - 1].id == block_id:
            get_display().transcript_gap_before_tool(compact)
    return console.print(
        renderable,
        block_id=block_id,
        details=details,
        marker=GLYPHS["response_prefix"] if bullet_style is not None else None,
        marker_style=bullet_style,
    )


def _is_compact_tool_renderable(renderable: RenderableType) -> bool:
    """Single-line summaries (the read-only 2b line, git one-liners, and groups
    of such lines) pack against each other; anything with a body keeps its
    breathing room."""
    if isinstance(renderable, Text):
        return "\n" not in renderable.plain
    if isinstance(renderable, Group):
        return all(isinstance(child, Text) and "\n" not in child.plain for child in renderable.renderables)
    return False
