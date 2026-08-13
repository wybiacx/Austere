"""「头行 + 截断正文 + 省略脚注」结果块与 capped 代码块。

台账 S4 记录此概念存在多份实现：本文件的 `_result_block`（12 源行预算）与
`_capped_code`（源行预算、带行号 Syntax，第四份）是其中两份；另两份在
execution/subagent 的 `render_merged_result`（视觉行预算，经 blocks.clamp）
与 events.py 的流式输出窗口。阶段 8 在本文件合一。
"""

from __future__ import annotations

from rich.console import Group, RenderableType
from rich.syntax import Syntax
from rich.text import Text

from austere.tui.layout import ELLIPSIS, branch_ruled, info_line, left_ruled, status_line

_RESULT_PREVIEW_LINES = 12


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
        parts.append(Text(f"{ELLIPSIS} {omitted} more line(s)", style="muted"))

    if branch:
        return Group(head, branch_ruled(Group(*parts), glyph_style=rule_style))
    return Group(head, Text(""), left_ruled(Group(*parts), rule_style=rule_style))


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
        return Group(code, Text(f"{ELLIPSIS} {omitted} more line(s)", style="muted"))
    return code
