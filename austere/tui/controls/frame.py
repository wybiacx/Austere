"""停靠交互面板的统一圆角边框（D47）。

后台任务面板、审批、选择器、问答向导与子输入都是「同一时刻只有一个、浮在聊天
之上、等用户操作」的界面，边框把可操作区域与聊天历史分开。transcript 与工具
渲染不加框——那是 `layout/` 的「no boxed panels」，两条规则以「事件流 vs 交互
面板」为界。

形态：

    ╭─ 标题 · 细节 ──────────────────────╮
    │ 主体                               │
    ╰─ ↓ 2 more ─────── ↑↓ select · esc ─╯

- 顶边承载标题，底边承载图例（右）与一条可选的状态说明（左，如滚动提示）。
- `mode="title"`：只画一条通栏标题线，主体不加两侧边框，底边退为一行无边框
  图例。全屏计划审批固定用它；终端窄于 `_MIN_BOX_COLUMNS` 或矮于
  `_MIN_BOX_ROWS` 时 `box` 自动降为它——小屏先保证操作区可见（同 D43/D45）。
  矮于 `_MIN_TITLE_ROWS` 时连标题线与图例行也让出来（`none`），只留主体。
- 图例按条目降级：始终保留最后一条（调用方约定把 Esc 那条放在最后），从倒数
  第二条往前丢；仍放不下才截断。
- 标题放不下时，首段（名称）先缩到只剩省略号，把宽度留给其后的状态与确认提示；
  仍放不下才从尾部截断。

顶边与底边是自绘的 `UIControl`：它们在 `create_content` 拿到真实宽度，不靠
终端尺寸去猜框有多宽。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Literal

from prompt_toolkit.application.current import get_app
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.containers import ConditionalContainer, Container, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.utils import get_cwidth

from austere.tui.layout import LABEL_SEP, truncate
from austere.tui.theme import GLYPHS

FrameMode = Literal["box", "title", "none"]
# How an over-wide title gives way: `lead` shrinks the first fragment (a name)
# so the details after it stay readable; `tail` keeps the lead and clips from
# the end (an approval title, whose lead is the tool and whose tail a path).
TitleFit = Literal["lead", "tail"]
# A legend item is either plain text (all quiet) or `(keys, action)`, whose key
# names read brighter than the action they trigger.
LegendItem = str | tuple[str, str]
TitleSource = str | StyleAndTextTuples | Callable[[], str | StyleAndTextTuples]

# Below these the side borders cost more than they give: 4 columns and 2 rows
# taken from a surface that is already fighting for its action rows.
_MIN_BOX_COLUMNS = 40
_MIN_BOX_ROWS = 10
# Below this even the title rule and the legend row would leave no room for
# the actions themselves: the frame steps aside entirely.
_MIN_TITLE_ROWS = 4
#: Columns a `box` frame takes from its body: a border and a padding cell on
#: each side. Bodies that prefold text (the wizard) fold at width minus this.
FRAME_INSET = 4
_H = GLYPHS["section_rule"]


def _resolve(value):
    return value() if callable(value) else value


def _title_fragments(title: str | StyleAndTextTuples) -> StyleAndTextTuples:
    if isinstance(title, str):
        return [("class:frame.title", title)] if title else []
    return list(title)


def _fragments_width(fragments: StyleAndTextTuples) -> int:
    return sum(get_cwidth(text) for _style, text, *_rest in fragments)


def _clip_fragments(fragments: StyleAndTextTuples, width: int) -> StyleAndTextTuples:
    """Clip fragments to `width` cells; the cut fragment ends in an ellipsis."""
    clipped: StyleAndTextTuples = []
    room = width
    for style, text, *_rest in fragments:
        cells = get_cwidth(text)
        if cells <= room:
            clipped.append((style, text))
            room -= cells
            continue
        if room > 0:
            clipped.append((style, truncate(text, room)))
        break
    return clipped


def _fit_title(fragments: StyleAndTextTuples, width: int) -> StyleAndTextTuples:
    """Clip a title to `width` cells. The lead fragment (the name) gives way
    first, down to its ellipsis, so the details after it — a state, an armed
    confirmation — stay readable; only then are they clipped from the end."""
    if len(fragments) < 2 or _fragments_width(fragments) <= width:
        return _clip_fragments(fragments, width)
    (style, text, *_rest), details = fragments[0], fragments[1:]
    lead = truncate(text, max(1, width - _fragments_width(details)))
    return _clip_fragments([(style, lead), *details], width)


def legend_fragments(items: Sequence[LegendItem]) -> StyleAndTextTuples:
    fragments: StyleAndTextTuples = []
    for index, item in enumerate(items):
        if index:
            fragments.append(("class:frame.legend", LABEL_SEP))
        if isinstance(item, tuple):
            keys, action = item
            fragments.append(("class:frame.legend.key", keys))
            if action:
                fragments.append(("class:frame.legend", f" {action}"))
        else:
            fragments.append(("class:frame.legend", item))
    return fragments


def fit_legend(items: Sequence[LegendItem], width: int) -> StyleAndTextTuples:
    """The legend that fits `width` cells: whole items dropped from the
    second-to-last backwards (the last one — Esc by convention — stays), and
    only then the survivor clipped."""
    kept = list(items)
    while len(kept) > 1 and _fragments_width(legend_fragments(kept)) > width:
        del kept[-2]
    fragments = legend_fragments(kept)
    if _fragments_width(fragments) > width:
        fragments = _clip_fragments(fragments, width)
    return fragments


def top_border(
    width: int,
    title: str | StyleAndTextTuples,
    *,
    mode: FrameMode,
    border: str,
    title_fit: TitleFit = "lead",
) -> StyleAndTextTuples:
    """`╭─ title ───╮` (box) or `── title ─────` (title mode), exactly `width` cells."""
    if width <= 0:
        return []
    corners = mode == "box"
    left = (GLYPHS["frame_top_left"] + _H) if corners else (_H * 2)
    right = GLYPHS["frame_top_right"] if corners else ""
    fragments: StyleAndTextTuples = [(border, left)]
    room = width - get_cwidth(left) - get_cwidth(right)
    title_fragments = _title_fragments(title)
    if title_fragments and room > 2:
        fit = _fit_title if title_fit == "lead" else _clip_fragments
        clipped = fit(title_fragments, room - 2)
        fragments += [(border, " "), *clipped, (border, " ")]
    fill = width - _fragments_width(fragments) - get_cwidth(right)
    fragments.append((border, _H * max(0, fill)))
    if right:
        fragments.append((border, right))
    return _clip_fragments(fragments, width)


def bottom_border(
    width: int, legend: Sequence[LegendItem], note: str, *, mode: FrameMode, border: str
) -> StyleAndTextTuples:
    """`╰─ note ──── legend ─╯` (box) or `  note · legend` (title mode).

    Box: the note sits left on the border, the legend right. Title mode has no
    border to sit on, so the line reads like the menus' old hint row: indented
    two cells, note then legend, left-aligned.
    """
    if width <= 0:
        return []
    note_room = max(0, width // 3)
    if mode != "box":
        fragments: StyleAndTextTuples = [("", "  ")]
        if note:
            fragments.append(("class:frame.note", truncate(note, note_room)))
            if legend:
                fragments.append(("class:frame.legend", LABEL_SEP))
        fragments += fit_legend(legend, width - _fragments_width(fragments)) if legend else []
        return _clip_fragments(fragments, width)
    left = GLYPHS["frame_bottom_left"] + _H
    right = _H + GLYPHS["frame_bottom_right"]
    room = width - get_cwidth(left) - get_cwidth(right)
    note_part: StyleAndTextTuples = []
    if note and room > 6:
        note_part = [(border, " "), ("class:frame.note", truncate(note, note_room)), (border, " ")]
    legend_room = room - _fragments_width(note_part) - 2
    legend_part: StyleAndTextTuples = []
    if legend and legend_room > 0:
        legend_part = [(border, " "), *fit_legend(legend, legend_room), (border, " ")]
    fill = room - _fragments_width(note_part) - _fragments_width(legend_part)
    fragments = [(border, left), *note_part, (border, _H * max(0, fill)), *legend_part, (border, right)]
    return _clip_fragments(fragments, width)


class _BorderLine(UIControl):
    """One border row, drawn at the width it is actually given."""

    def __init__(self, render: Callable[[int], StyleAndTextTuples]) -> None:
        self._render = render

    def create_content(self, width: int, height: int | None) -> UIContent:
        fragments = self._render(width)
        return UIContent(get_line=lambda _index: fragments, line_count=1)

    def preferred_height(self, width, max_available_height, wrap_lines, get_line_prefix) -> int:
        return 1

    def is_focusable(self) -> bool:
        return False


def frame_mode(requested: FrameMode | Callable[[], FrameMode] = "box") -> FrameMode:
    """The mode a frame actually draws in: `box` steps down to `title` on a
    terminal too small to spare the border, and any frame steps aside
    (`none`) on one too short to spare even the title and legend rows."""
    mode = _resolve(requested)
    size = get_app().output.get_size()
    if size.rows < _MIN_TITLE_ROWS:
        return "none"
    if mode == "box" and (size.columns < _MIN_BOX_COLUMNS or size.rows < _MIN_BOX_ROWS):
        return "title"
    return mode


def framed(
    body: Container,
    *,
    title: TitleSource = "",
    legend: Sequence[LegendItem] | Callable[[], Sequence[LegendItem]] = (),
    note: str | Callable[[], str] = "",
    border_style: str | Callable[[], str] = "class:frame.border",
    mode: FrameMode | Callable[[], FrameMode] = "box",
    title_fit: TitleFit = "lead",
) -> Container:
    """Wrap `body` in the docked-panel frame. Every argument may be a callable
    so live surfaces (a group switch, a page counter, an armed confirmation)
    restyle the frame without rebuilding the layout."""

    def current_mode() -> FrameMode:
        return frame_mode(mode)

    def top(width: int) -> StyleAndTextTuples:
        return top_border(
            width, _resolve(title), mode=current_mode(), border=_resolve(border_style), title_fit=title_fit
        )

    def bottom(width: int) -> StyleAndTextTuples:
        return bottom_border(
            width, list(_resolve(legend)), _resolve(note), mode=current_mode(), border=_resolve(border_style)
        )

    boxed = Condition(lambda: current_mode() == "box")
    has_top = Condition(lambda: current_mode() != "none")
    has_bottom = Condition(
        lambda: (
            current_mode() == "box" or (current_mode() == "title" and (bool(_resolve(legend)) or bool(_resolve(note))))
        )
    )

    def side() -> Window:
        return Window(
            width=1,
            char=GLYPHS["frame_side"],
            style=lambda: _resolve(border_style),
            dont_extend_width=True,
        )

    pad = Window(width=1, dont_extend_width=True)
    middle = VSplit(
        [
            ConditionalContainer(VSplit([side(), pad]), boxed),
            body,
            ConditionalContainer(VSplit([Window(width=1, dont_extend_width=True), side()]), boxed),
        ]
    )
    return HSplit(
        [
            ConditionalContainer(Window(_BorderLine(top), height=1, dont_extend_height=True), has_top),
            middle,
            ConditionalContainer(Window(_BorderLine(bottom), height=1, dont_extend_height=True), has_bottom),
        ]
    )


__all__ = [
    "FRAME_INSET",
    "FrameMode",
    "LegendItem",
    "TitleFit",
    "bottom_border",
    "fit_legend",
    "frame_mode",
    "framed",
    "legend_fragments",
    "top_border",
]
