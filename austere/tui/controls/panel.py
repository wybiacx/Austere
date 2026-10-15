"""展开的后台任务分组：带边框的停靠面板与它的视口（D48）。

面板不是 `ModalHost` 模态（契约「后台任务面板」）：它取代输入框的位置，状态栏
保留。这里只管「怎么放」——视图由 `live/panels.py` 按任务数据组装，行在给定
宽度下生成（右对齐的元信息与整行高亮都要知道宽度）。

视口按**块**滚动：一个任务是一块（subagent 带一行 `⎿` 最近动作），选中块总是
完整可见，被挤出去的块数写进底边的状态说明（`↑ N more` / `↓ N more`）。不靠
Window 跟随光标：光标只能指一行，块的第二行会被切掉。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from prompt_toolkit.application.current import get_app
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.containers import Container, Window
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.layout.dimension import Dimension

from austere.tui import messages
from austere.tui.controls.frame import LegendItem, framed
from austere.tui.layout import LABEL_SEP
from austere.tui.theme import GLYPHS

# Body rows the panel prefers and may take. A short list still gets three rows
# so the frame does not hug one task, and the cap (a third of the terminal) is
# never below three — below that a subagent block plus its neighbour no longer
# fit.
_MIN_BODY_ROWS = 3
# One blank row kept under the last task while the content fits, so the rows
# do not sit on the legend border.
_BOTTOM_PAD_ROWS = 1


@dataclass(frozen=True)
class PanelBlock:
    """One task: its row(s), all built at the body width."""

    rows: tuple[StyleAndTextTuples, ...]


@dataclass(frozen=True)
class PanelView:
    title: StyleAndTextTuples
    legend: tuple[LegendItem, ...]
    # Rows depend on the width (right-aligned meta, full-row highlight), so the
    # view carries a builder rather than prebuilt rows.
    blocks: Callable[[int], Sequence[PanelBlock]]
    selected: int
    # Rows pinned above the scrolling blocks (a detail page's command and task
    # id stay put while its output tail scrolls under them).
    header: Callable[[int], Sequence[StyleAndTextTuples]] | None = None
    # A detail page may take half the terminal instead of a third.
    tall: bool = False


def visible_blocks(
    blocks: Sequence[PanelBlock], selected: int, height: int
) -> tuple[list[StyleAndTextTuples], int, int]:
    """The rows that fit `height`, the selected block always whole.

    Returns `(rows, blocks hidden above, blocks hidden below)`. Only whole
    blocks are shown, except when the selected block alone is taller than the
    viewport — then it is cut at the bottom, its head row first.
    """
    if not blocks or height <= 0:
        return [], 0, 0
    selected = max(0, min(selected, len(blocks) - 1))
    start = 0
    while start < selected and sum(len(block.rows) for block in blocks[start : selected + 1]) > height:
        start += 1
    rows: list[StyleAndTextTuples] = []
    end = start
    for block in blocks[start:]:
        if rows and len(rows) + len(block.rows) > height:
            break
        rows.extend(block.rows)
        end += 1
    return rows[:height], start, len(blocks) - end


def overflow_note(above: int, below: int) -> str:
    parts = []
    if above:
        parts.append(messages.text("live.panel.more_above", count=above, arrow=GLYPHS["arrow_up"]))
    if below:
        parts.append(messages.text("live.panel.more_below", count=below, arrow=GLYPHS["arrow_down"]))
    return LABEL_SEP.join(parts)


def panel_body_rows(*, tall: bool = False) -> int:
    rows = get_app().output.get_size().rows
    return max(_MIN_BODY_ROWS, rows // 2 if tall else rows // 3)


class _PanelBody(UIControl):
    """Renders the viewport and remembers what it pushed out, so the frame's
    bottom border (drawn after the body in the same pass) can say so."""

    def __init__(self, view: Callable[[], PanelView | None]) -> None:
        self._view = view
        self.note = ""

    def _parts(self, width: int) -> tuple[list[StyleAndTextTuples], Sequence[PanelBlock], int]:
        view = self._view()
        if view is None:
            return [], (), 0
        header = list(view.header(width)) if view.header is not None else []
        return header, view.blocks(width), view.selected

    def preferred_height(self, width, max_available_height, wrap_lines, get_line_prefix) -> int:
        # The Window's max (panel_body_rows) clips this, so the pad row is the
        # first thing to go once the content reaches the cap.
        header, blocks, _selected = self._parts(width)
        content = len(header) + sum(len(block.rows) for block in blocks)
        return max(_MIN_BODY_ROWS, content + _BOTTOM_PAD_ROWS)

    def create_content(self, width: int, height: int | None) -> UIContent:
        header, blocks, selected = self._parts(width)
        room = (height or len(header) + len(blocks)) - len(header)
        body, above, below = visible_blocks(blocks, selected, max(0, room))
        rows = (header + body)[: height or None]
        self.note = overflow_note(above, below)
        return UIContent(get_line=lambda index: rows[index] if index < len(rows) else [], line_count=max(1, len(rows)))

    def is_focusable(self) -> bool:
        return False


def background_panel(view: Callable[[], PanelView | None]) -> Container:
    """The framed panel for whichever group `view` reports open."""
    body = _PanelBody(view)

    def title() -> StyleAndTextTuples:
        current = view()
        return current.title if current is not None else []

    def legend() -> tuple[LegendItem, ...]:
        current = view()
        return current.legend if current is not None else ()

    def body_height() -> Dimension:
        current = view()
        return Dimension(min=1, max=panel_body_rows(tall=current is not None and current.tall))

    return framed(
        Window(
            body,
            height=body_height,
            dont_extend_height=True,
            always_hide_cursor=True,
            style="class:bottom-toolbar",
        ),
        title=title,
        legend=legend,
        note=lambda: body.note,
    )


__all__ = ["PanelBlock", "PanelView", "background_panel", "overflow_note", "panel_body_rows", "visible_blocks"]
