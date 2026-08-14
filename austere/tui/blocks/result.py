"""「头行 + 截断正文 + 省略脚注」结果块与 capped 代码块。

`_block` / `_branch_row` 是块装配的唯一构造点（阶段 8A）：头行、连接符
（`│` 竖条 / `⎿` 分支 / 无）、块内空行与缩进只在这里拼一次，工具 renderer、
screens 与事件流都从这里取，不再各自手写 `Group(head, Text(""), left_ruled(…))`
或 `Padding(branch_ruled(…), (0,0,0,2))`。

台账 S4 的另一半——正文钳制的预算单位（12 源行 / 4 视觉行 / 6−2 视觉行）与
脚注措辞——是值差异，合一必然改外观，归阶段 8B；本文件的 `_result_block`
与 `_capped_code` 暂各自保留其源行预算。
"""

from __future__ import annotations

from typing import Literal, get_args

from rich.console import Group, RenderableType
from rich.padding import Padding
from rich.syntax import Syntax
from rich.text import Text

from austere.tui.layout import branch_ruled, info_line, left_ruled, omitted_more_note, status_line

_RESULT_PREVIEW_LINES = 12

BlockForm = Literal["branch", "rule", "bare"]


def _branch_row(
    body: RenderableType,
    *,
    rule_style: str = "left_rule.tool",
    indent: int = 0,
    fill: bool = True,
) -> RenderableType:
    """`⎿ ` 分支体的唯一构造点。

    `indent` 把整条分支右移，让 `⎿` 与上一行的缩进正文（bash 块的命令行）对
    齐。`fill=True` 经 `Padding` 实现，副作用是每行补空格到右边界；
    `fill=False` 走 `BranchRuled` 自身的 indent，不补。两条路线并存是因为
    committed 块与流式输出窗口现在分别是这两种行尾形态，逐字节等价不能二选
    一——统一归阶段 8B。
    """
    if indent and not fill:
        return branch_ruled(body, glyph_style=rule_style, indent=indent)
    row = branch_ruled(body, glyph_style=rule_style)
    return Padding(row, (0, 0, 0, indent)) if indent else row


def _block(
    head: RenderableType,
    body: RenderableType | None = None,
    *,
    form: BlockForm = "branch",
    rule_style: str = "left_rule.tool",
    indent: int = 0,
    fill: bool = True,
) -> RenderableType:
    """头行 + 可选正文体的唯一装配点。

    三种体形态：`branch` 把正文挂在 `⎿` 下（紧贴头行，命令→输出语法）；
    `rule` 隔一个空行再挂 `│` 竖条（参数表、diff、写入预览）；`bare` 隔一个
    空行但不加竖条（审批面板的细节体——面板自己已经是边界）。`body=None`
    时块退化成一行头。

    `indent` / `fill` 只对 `branch` 成立（它们是分支体的缩进路线），另两种
    形态传入即报错——静默接受一个不生效的参数，调用方会以为自己控制了缩进。
    """
    if form not in get_args(BlockForm):
        raise ValueError(f"unknown block form: {form!r}")
    if form != "branch" and (indent or not fill):
        raise ValueError(f"indent/fill only apply to the branch form, not {form!r}")
    if body is None:
        return head
    if form == "branch":
        return Group(head, _branch_row(body, rule_style=rule_style, indent=indent, fill=fill))
    if form == "rule":
        return Group(head, Text(""), left_ruled(body, rule_style=rule_style))
    return Group(head, Text(""), body)


def _result_block(
    name: str,
    status: str,
    text: str,
    *,
    extra: str = "",
    kind: str = "ok",
    lang: str | None = None,
    branch: bool = False,
    max_lines: int | None = None,
) -> RenderableType | None:
    """Keeps the FIRST preview lines, with a `… N more line(s)` footer below.

    `branch=True` hangs the body under a single ⎿ connector (no │ rail, no
    blank line) so the bash-family background companions match the execution
    tool's command → output grammar. `max_lines` overrides the default preview
    budget (background task output stays short like the execution preview)."""
    head = info_line(name, extra=extra) if kind == "ok" else status_line(status, name, extra=extra)
    body_lines = (text or "").splitlines() or [""]
    limit = max_lines if max_lines is not None else _RESULT_PREVIEW_LINES
    preview = body_lines[:limit]
    omitted = len(body_lines) - len(preview)

    rule_style = {
        "ok": "left_rule.tool",
        "error": "left_rule.danger",
    }.get(kind, "left_rule.tool")

    if not preview or all(not line.strip() for line in preview):
        # Success with no output is silent (like a shell); an error head still
        # shows so a failure is never swallowed.
        return None if kind == "ok" else head

    body_text = "\n".join(preview)
    if lang and kind == "ok":
        body: RenderableType = Syntax(
            body_text,
            lang,
            theme="ansi_dark",
            background_color="default",
            line_numbers=False,
            word_wrap=False,
        )
    else:
        text_style = "body" if kind == "ok" else "danger"
        body = Text(body_text, style=text_style)

    parts: list[RenderableType] = [body]
    if omitted > 0:
        parts.append(Text(omitted_more_note(omitted), style="muted"))

    return _block(head, Group(*parts), form="branch" if branch else "rule", rule_style=rule_style)


def _capped_code(text: str, lang: str, cap: int | None = None) -> RenderableType:
    lines = text.splitlines()
    shown_lines = lines if cap is None else lines[:cap]
    code = Syntax(
        "\n".join(shown_lines),
        lang,
        theme="ansi_dark",
        background_color="default",
        line_numbers=True,
        word_wrap=False,
    )
    omitted = len(lines) - len(shown_lines)
    if omitted > 0:
        return Group(code, Text(omitted_more_note(omitted), style="muted"))
    return code
