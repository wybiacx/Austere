"""「头行 + 截断正文 + 省略脚注」结果块与 capped 代码块。

`block` / `branch_row` 是块装配的唯一构造点：头行、连接符
（`│` 竖条 / `⎿` 分支 / 无）、块内空行与缩进只在这里拼一次，工具 renderer、
screens 与事件流都从这里取，不再各自手写 `Group(head, Text(""), left_ruled(…))`
或 `Padding(branch_ruled(…), (0,0,0,2))`。

正文钳制交给 `blocks/clamp.py` 的两个渲染体，预算单位一律视觉行（D18）；
`⎿` 分支恒为 2 列缩进且不补行尾空白（D20）。
"""

from __future__ import annotations

from typing import Literal, get_args

from rich.console import ConsoleOptions, Group, RenderableType
from rich.syntax import Syntax
from rich.text import Text

from austere.tui.blocks.clamp import ClampedOutput, ClampedRenderable
from austere.tui.layout import branch_body_options, branch_ruled, info_line, left_ruled, status_line
from austere.tui.theme import syntax_theme

_RESULT_PREVIEW_LINES = 12

# How much source `capped_code` highlights beyond its cap. With `word_wrap`
# off a source line renders as exactly one visual line, so the cap alone would
# already fill the budget; the factor is slack for a body that renders taller
# than its source, bought at a cost that stays a multiple of the cap.
_SYNTAX_PREFIX_HEADROOM = 4

BlockForm = Literal["branch", "rule", "rule_flush", "bare", "flush"]


# `⎿` 分支的缩进（D20）：两列，与 bash 块命令行的缩进同宽，所以连接符落在
# 命令的首字符下方。没有命令行的块（web/plan/子代理通知）同样缩进——分支挂在
# 头行之下这件事，不该因为块里恰好有没有命令而换个形状。
_BRANCH_INDENT = 2


def branch_row(body: RenderableType, *, rule_style: str = "left_rule.tool") -> RenderableType:
    """`⎿ ` 分支体的唯一构造点：恒 2 列缩进，行尾不补白。

    不补白是 `BranchRuled` 自身 indent 的性质（`Padding` 那条路会把每行补到
    右边界）；行尾空白在终端上不可见，却让「块的宽度」随终端宽度变化，也让
    逐字节比对读不出真实内容。"""
    return branch_ruled(body, glyph_style=rule_style, indent=_BRANCH_INDENT)


def branch_row_body_options(options: ConsoleOptions) -> ConsoleOptions:
    """量测 `branch_row` 的正文将拿到的宽度。

    给「渲染前必须先量」的调用方（流式输出窗口要用同一次行走同时决定头行的
    `latest N lines` 与脚注计数）。缩进值与连接符宽度各只有一处来源——自己
    抄一份 `- 4` 的话，D20 改缩进时头行与脚注会静默错位。"""
    return branch_body_options(options, indent=_BRANCH_INDENT)


def block(
    head: RenderableType,
    body: RenderableType | None = None,
    *,
    form: BlockForm = "branch",
    rule_style: str = "left_rule.tool",
) -> RenderableType:
    """头行 + 可选正文体的唯一装配点。

    五种体形态，两条轴（挂什么连接符 / 头行后隔不隔空行）：`branch` 把正文挂在
    `⎿` 下（紧贴头行，命令→输出语法）；`rule` 隔一个空行再挂 `│` 竖条（参数表、
    diff、写入预览）；`rule_flush` 是 `│` 竖条的紧贴变体（事件流的通知块——
    node failed / policy denied / 崩溃后未知调用，正文常只有一行，多一个空行
    会让一条通知读成一个完整的块）；`bare` 隔一个空行但不加竖条（审批面板的
    细节体——面板自己已经是边界）；`flush` 既不加竖条也不隔空行（停靠审批框内
    的写入说明紧贴代码 / diff——框是边界，说明行是代码的标签，D53）。
    `body=None` 时块退化成一行头。

    `branch` 与 `rule` 两种形态并存是裁决（D20）：`│` 是附属于块的结构体，
    `⎿` 是从头行长出来的输出，两者语义不同，不并轨。`rule_flush` 与 `rule`
    只差一个空行，合并会改画面，因此作为第四种形态保留而不是折进 `rule`
    （它此前是 `layout/rules.labeled_block`，一份住在更低层的 head+body
    第二实现）。
    """
    if form not in get_args(BlockForm):
        raise ValueError(f"unknown block form: {form!r}")
    if body is None:
        return head
    if form == "branch":
        return Group(head, branch_row(body, rule_style=rule_style))
    if form == "rule":
        return Group(head, Text(""), left_ruled(body, rule_style=rule_style))
    if form == "rule_flush":
        return Group(head, left_ruled(body, rule_style=rule_style))
    if form == "flush":
        return Group(head, body)
    return Group(head, Text(""), body)


def labeled_block(
    label: str,
    body: RenderableType,
    *,
    label_style: str = "label",
    rule_style: str = "left_rule",
) -> RenderableType:
    """微标签 + 紧贴的左竖条 body，事件流通知块用此形态。

    渲染样：
      node · gate · failed
      │  <error>
    """
    return block(Text(label, style=label_style), body, form="rule_flush", rule_style=rule_style)


def result_block(
    name: str,
    status: str,
    text: str,
    *,
    extra: str = "",
    kind: str = "ok",
    lang: str | None = None,
    branch: bool = False,
    max_lines: int | None = None,
    ansi_output: bool = False,
) -> RenderableType | None:
    """Keeps the FIRST preview lines, with a `… N more lines` footer below.

    `branch=True` hangs the body under a single ⎿ connector (no │ rail, no
    blank line) so the bash-family background companions match the execution
    tool's command → output grammar. `max_lines` overrides the default preview
    budget (background task output stays short like the execution preview)."""
    head = info_line(name, extra=extra) if kind == "ok" else status_line(status, name, extra=extra)
    body_text = text or ""
    limit = max_lines if max_lines is not None else _RESULT_PREVIEW_LINES

    rule_style = {
        "ok": "left_rule.tool",
        "error": "left_rule.danger",
    }.get(kind, "left_rule.tool")

    if not any(line.strip() for line in body_text.splitlines()):
        # Success with no output is silent (like a shell); an error head still
        # shows so a failure is never swallowed.
        return None if kind == "ok" else head

    # Two clamp routes, one budget unit (D18, visual lines). Highlighted output
    # has to be rendered whole — the lexer's state does not survive a slice —
    # while plain text may be a tool's unbounded dump, so it goes line by line.
    if lang and kind == "ok":
        body: RenderableType = ClampedRenderable(
            Syntax(
                body_text,
                lang,
                theme=syntax_theme(),
                background_color="default",
                line_numbers=False,
                word_wrap=False,
            ),
            max_lines=limit,
        )
    else:
        # 正文恒 body（D28）：失败已由头行与 `left_rule.danger` 轨道各说一遍，
        # 第三遍的代价是最该读的诊断文字最难读。
        body = ClampedOutput(body_text, max_lines=limit, ansi_output=ansi_output)

    return block(head, body, form="branch" if branch else "rule", rule_style=rule_style)


def capped_code(text: str, lang: str, cap: int | None = None) -> RenderableType:
    """Line-numbered source preview, clamped to `cap` VISUAL lines (D18).

    `cap=None` renders the whole thing — the approval panel shows what is about
    to be written in full.

    With a cap, only a bounded PREFIX is highlighted. The clamp still counts
    visual lines, but handing the whole body to `Syntax` first made the cost of
    a 10-line preview scale with the file: an auto-approved `write_file` carries
    the model's entire content, and 5k lines cost ~200ms of lexing to show 10.
    The prefix keeps headroom above the cap (a body may render taller than its
    source), and the source lines cut here stay in the footer's count.
    """
    # Normalize away a trailing newline: Syntax would render it as one more
    # numbered (blank) line, and the visual-line clamp cannot drop it — the line
    # carries a line NUMBER, so it does not read as empty.
    lines = text.splitlines()
    shown = lines if cap is None else lines[: cap * _SYNTAX_PREFIX_HEADROOM]
    code = Syntax(
        "\n".join(shown),
        lang,
        theme=syntax_theme(),
        background_color="default",
        line_numbers=True,
        word_wrap=False,
    )
    if cap is None:
        return code
    return ClampedRenderable(code, max_lines=cap, extra_omitted=len(lines) - len(shown))
