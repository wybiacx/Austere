"""v2 layout primitives — left-rule + indent grammar, no boxed panels.

所有 events / tool renderer 通过这里取布局原语，禁止在调用方手画 `╭─` `▎` 等。
"""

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
      ▎  body row 1
      ▎  body row 2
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


def microlabel(
    label: str,
    *,
    style: str = "label",
    suffix: str = "",
) -> Text:
    """小写微标签，例：`tool · read_file` / `compact · summarizing`。

    主题 design rule：禁止 UPPERCASE 大喊。
    """
    text = Text(label, style=style)
    if suffix:
        text.append(f" {GLYPHS['label_sep']} ", style="muted")
        text.append(suffix, style=style)
    return text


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
      tool · read_file
      ▎  path: austere.core/runtime/event.py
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


def status_line(status: str, name: str, *, extra: str = "") -> Text:
    """工具完成后的单行汇总，例：`tool · read_file · ok`。"""
    text = Text()
    text.append("tool", style="label.tool")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append(name, style="label.tool")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    style_map = {
        "ok": "success",
        "denied": "warning",
    }
    text.append(status, style=style_map.get(status, "danger"))
    if extra:
        text.append(f" {GLYPHS['label_sep']} ", style="muted")
        text.append(extra, style="muted")
    return text


def info_line(name: str, *, extra: str = "") -> Text:
    """成功回显：`tool · name [· extra]`，不打状态词。

    Unix 命令行哲学：正常运行不喊「ok」，call block 已表明 agent 做了什么，
    成功结果只呈现内容本身。错误/denied 仍走 `status_line` 保留响亮状态词。
    """
    text = Text()
    text.append("tool", style="label.tool")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append(name, style="label.tool")
    if extra:
        text.append(f" {GLYPHS['label_sep']} ", style="muted")
        text.append(extra, style="muted")
    return text
