"""左竖条 / 树枝 / 分节线等布局原语——left-rule + indent 语法，无盒式面板。"""

from __future__ import annotations

from collections.abc import Iterable

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.rule import Rule
from rich.segment import Segment
from rich.table import Table
from rich.text import Text

from austere.tui.theme import GLYPHS


def left_ruled(
    body: RenderableType | str,
    *,
    rule_style: str = "left_rule",
    indent: int = 1,
) -> RenderableType:
    """左侧 1 字符竖条 + 缩进，作为分组语法。

    渲染规则：
      │  body row 1
      │  body row 2
    """
    if isinstance(body, str):
        body = Text.from_markup(body) if "[" in body else Text(body)

    return LeftRuled(body, rule_style=rule_style, indent=indent)


class LeftRuled:
    """Prefix every rendered body line with the same left rule glyph."""

    def __init__(
        self,
        body: RenderableType,
        *,
        rule_style: str = "left_rule",
        indent: int = 1,
    ) -> None:
        self.body = body
        self.rule_style = rule_style
        self.indent = max(0, indent)

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        body_width = max(1, options.max_width - 1 - self.indent)
        body_options = options.update(width=body_width, max_width=body_width)
        lines = console.render_lines(self.body, body_options, pad=False)
        if not lines:
            lines = [[]]

        rule_style = console.get_style(self.rule_style)
        spacer = Segment(" " * self.indent)
        for line in lines:
            yield Segment(GLYPHS["left_rule"], rule_style)
            yield spacer
            yield from line
            yield Segment.line()


BRANCH_PREFIX_WIDTH = 2
"""Columns the `⎿ ` connector occupies (and the matching continuation indent)."""


def branch_body_options(options: ConsoleOptions, *, indent: int = 0) -> ConsoleOptions:
    """The options a `BranchRuled` body is rendered at.

    `BranchRuled` uses this itself, so a caller that has to MEASURE a branch
    body before rendering it (the streamed output box decides its head from the
    same walk that produces its footer) gets the width from one source instead
    of re-deriving `- prefix - indent` on its own.
    """
    width = max(1, options.max_width - BRANCH_PREFIX_WIDTH - indent)
    return options.update(width=width, max_width=width)


def branch_ruled(
    body: RenderableType | str,
    *,
    glyph_style: str = "left_rule.tool",
    indent: int = 0,
) -> RenderableType:
    """命令→输出的树枝式分组:首行挂 `⎿ `，后续行 2 空格对齐。

    渲染样:
      ⎿ output row 1
        output row 2
    """
    if isinstance(body, str):
        body = Text.from_markup(body) if "[" in body else Text(body)
    return BranchRuled(body, glyph_style=glyph_style, indent=indent)


class BranchRuled:
    """Hang a body under a single `⎿` connector, aligning continuation lines.

    The first rendered line gets the `⎿ ` glyph; every later line gets a
    matching two-cell indent so the whole block reads as one branch off the
    line above it (a command's output, a result's detail).

    `indent` shifts the whole branch right without padding the lines out to the
    right edge — the difference from wrapping in `Padding`, which fills. That
    trailing whitespace is invisible on a terminal but makes a block's width
    follow the terminal's, so this is the only route left: every ⎿ branch is
    built by `blocks.result._branch_row` at a fixed two-cell indent (D20).
    """

    def __init__(self, body: RenderableType, *, glyph_style: str = "left_rule.tool", indent: int = 0) -> None:
        self.body = body
        self.glyph_style = glyph_style
        self.indent = max(0, indent)

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        body_options = branch_body_options(options, indent=self.indent)
        lines = console.render_lines(self.body, body_options, pad=False)
        if not lines:
            lines = [[]]

        glyph_style = console.get_style(self.glyph_style)
        indent = Segment(" " * self.indent) if self.indent else None
        first_prefix = Segment(GLYPHS["sub_item"] + " ", glyph_style)
        rest_prefix = Segment(" " * BRANCH_PREFIX_WIDTH)
        for index, line in enumerate(lines):
            if indent is not None:
                yield indent
            yield first_prefix if index == 0 else rest_prefix
            yield from line
            yield Segment.line()


def section_rule(label: str = "") -> RenderableType:
    """灰色细横线作为段落分隔。可选左上角标签。"""
    if not label:
        return Rule(style="rule", characters=GLYPHS["section_rule"])
    return Rule(
        Text(label, style="label"),
        style="rule",
        align="left",
        characters=GLYPHS["section_rule"],
    )


def labeled_block(
    label: str,
    body: RenderableType | str,
    *,
    label_style: str = "label",
    rule_style: str = "left_rule",
) -> RenderableType:
    """微标签 + 左竖条 body，工具调用主用此原语。

    渲染样：
      read_file
      │  path: austere.core/runtime/event.py
    """
    head = Text(label, style=label_style)
    return Group(head, left_ruled(body, rule_style=rule_style))


def key_value_lines(
    pairs: Iterable[tuple[str, str]],
    *,
    key_style: str = "tool.arg_key",
    val_style: str = "tool.arg_val",
) -> RenderableType:
    """工具参数的 key: value 多行展示，横向 2 字符 padding 让 key/value 呼吸。"""
    table = Table.grid(padding=(0, 2))
    table.add_column(style=key_style, no_wrap=True)
    table.add_column(style=val_style)
    for key, value in pairs:
        table.add_row(f"{key}:", value)
    return table
