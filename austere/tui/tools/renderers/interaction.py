"""interaction 域：ask_user_question 的问答块。"""

from __future__ import annotations

from rich.console import Group
from rich.text import Text

from austere.tui.layout import branch_ruled, info_line
from austere.tui.tools.base import (
    ToolRenderContext,
    ToolRenderer,
    _compact_text,
    _is_error_result,
    _safe_error_block,
)
from austere.tui.tools.registry import register


class AskUserQuestionRenderer(ToolRenderer):
    """The live wizard is erased once answered, so the transcript keeps the
    durable record: a ● head with every question and its answer hung under a
    single ⎿ branch (one connector, continuation lines just indented)."""

    name = "ask_user_question"
    suppress_call = True

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("ask_user_question", ctx, branch=True)
        rows = _ask_question_answer_rows(ctx)
        if not rows:
            return info_line("ask_user_question", extra="answered")
        body = Text()
        for index, (title, answer) in enumerate(rows):
            if index:
                body.append("\n")
            body.append(title, style="muted")
            body.append("：")
            body.append(_compact_text(answer, 120), style="body")
        return Group(info_line("ask_user_question"), branch_ruled(body, glyph_style="left_rule.tool"))

    def result_bullet_style(self, ctx):
        return "danger" if _is_error_result(ctx) else "success"

    def render_denied(self, ctx):
        # Canceled question: same shape as a success/error block — a red ● head
        # with the denial reason on its own ⎿ line.
        text = " ".join((ctx.result_text or "").split()) or "user question canceled"
        return Group(
            info_line("ask_user_question"),
            branch_ruled(Text(text, style="danger"), glyph_style="left_rule.danger"),
        )


def _ask_question_answer_rows(ctx: ToolRenderContext) -> list[tuple[str, str]]:
    """Pair each answered question's title with its answer for the ⎿ branch.

    Titles come from the invocation arguments (`question`/`text`, keyed by the
    same id the tool result uses — explicit `id` or the positional `q<n>`);
    answers come from the tool result's `- <id>: <text>` lines."""
    titles: dict[str, str] = {}
    questions = ctx.arguments.get("questions")
    if isinstance(questions, list):
        for index, question in enumerate(questions, start=1):
            if not isinstance(question, dict):
                continue
            qid = str(question.get("id") or f"q{index}")
            titles[qid] = str(question.get("question") or question.get("text") or "").strip() or qid
    rows: list[tuple[str, str]] = []
    for line in (ctx.result_text or "").splitlines():
        if line.startswith("- ") and ":" in line:
            qid, answer = line[2:].split(":", 1)
            rows.append((titles.get(qid.strip(), qid.strip()), answer.strip()))
    return rows


register(AskUserQuestionRenderer())
