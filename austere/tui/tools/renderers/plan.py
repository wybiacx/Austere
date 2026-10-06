"""plan 域：enter/write/update/exit_plan_mode 的块渲染。"""

from __future__ import annotations

from pathlib import PurePath

from rich.text import Text

from austere.core.tools.implementations.plan_mode import PLAN_URI_PREFIX
from austere.tui import messages
from austere.tui.blocks import block, result_block
from austere.tui.layout import LABEL_SEP, compact, display_tool_name, info_line, status_line
from austere.tui.markdown import CompactMarkdown
from austere.tui.theme import GLYPHS
from austere.tui.tools.base import ToolRenderer, tool_head
from austere.tui.tools.registry import register


class EnterPlanModeRenderer(ToolRenderer):
    name = "enter_plan_mode"
    # One merged block (bash/web style): a ● head + the task under a ⎿ branch.
    # The call block is suppressed so entering plan mode reads as a single
    # `● EnterPlanMode / ⎿ <task>` block instead of a head plus a marker line.
    suppress_call = True

    def result_bullet_style(self, ctx):
        return "success" if ctx.status == "ok" else "danger"

    def render_call(self, ctx):
        task = compact(str(ctx.arguments.get("task", "") or ""), 80)
        return tool_head("enter_plan_mode", task)

    def render_result(self, ctx):
        if ctx.status != "ok":
            return result_block("enter_plan_mode", ctx.status or "error", ctx.result_text, kind="error")
        if ctx.display_metadata.get("plan_entry") == "already_active":
            return info_line("enter_plan_mode", extra=messages.text("tools.plan.already_active"))
        task = compact(str(ctx.arguments.get("task", "") or ""))
        head = info_line("enter_plan_mode")
        if not task:
            return head
        return block(head, Text(task, style="muted"))


def _plan_uri_from_result(result_text: str | None) -> str:
    # The plan tools' ok text carries the target URI ("wrote austere://plans/
    # plan-x.md (12 chars)"); fall back to the namespace prefix if absent.
    for token in (result_text or "").split():
        if token.startswith(PLAN_URI_PREFIX):
            return token
    return PLAN_URI_PREFIX


class WritePlanRenderer(ToolRenderer):
    """Plan drafting succeeds silently: the call block names the target file and
    the review surface is the exit_plan_mode approval panel. The revision diff
    still rides display_diff into persistence (audit, other frontends), but
    re-rendering it here would just repeat what the panel shows."""

    name = "write_plan"

    def render_call(self, ctx):
        # The call head shows the agent-chosen name when present, else the
        # namespace prefix — the specific URI is not echoed on success.
        name = str(ctx.arguments.get("name", "") or "")
        return tool_head(self.name, name or PLAN_URI_PREFIX)

    def render_result(self, ctx):
        if ctx.status != "ok":
            return result_block(self.name, ctx.status or "error", ctx.result_text, kind="error")
        return None


class UpdatePlanRenderer(WritePlanRenderer):
    name = "update_plan"


class ExitPlanModeRenderer(ToolRenderer):
    """The plan lives in the plan file; the exit call carries no text. The
    approval panel is the review surface — it renders the file's current
    content from the preview channel — and the timeline call block stays a
    one-line head so the plan body is never dumped twice. The ok result
    carries the approved plan on display_metadata["plan_document"]: after a
    human approval, events suppression collapses the result to one line (the
    panel already showed it); on the unreviewed path (auto approval never
    opens a panel) rendering it here is the user's only view of what was
    approved."""

    name = "exit_plan_mode"

    def render_call(self, ctx):
        return tool_head("exit_plan_mode", messages.text("tools.plan.ready_for_review"))

    def render_approval_detail(self, ctx):
        preview = ctx.preview
        if preview is None or preview.tool != "exit_plan_mode" or preview.kind == "error":
            error = preview.error if preview is not None else ""
            error = error or messages.text("tools.plan.preview_unavailable")
            return Text.assemble(
                (GLYPHS["warning"], "danger"), " ", (messages.text("tools.plan.preview_error", error=error), "body")
            )
        header = Text(f"{messages.text('tools.plan.file_label')}{LABEL_SEP}{preview.path}", style="muted")
        empty = messages.text("tools.plan.empty")
        return block(header, CompactMarkdown(preview.content or empty), form="bare")

    def render_approval_title(self, ctx):
        # The ● is supplied by the approval panel's far-left gutter so the title
        # text stays aligned with the detail body instead of shifting right.
        head = Text()
        head.append(display_tool_name("exit_plan_mode"), style="approval.head")
        head.append(f"{LABEL_SEP}{messages.text('tools.plan.review')}", style="approval.head")
        path = ctx.preview.path if ctx.preview is not None else ""
        if path:
            uri = f"{PLAN_URI_PREFIX}{PurePath(path).name}"
            head.append(f"{LABEL_SEP}{uri}", style="approval.head")
        return head

    def approval_title_bullet_style(self, ctx):
        return "approval.head"

    def render_result(self, ctx):
        if ctx.status == "ok":
            approved = f"{messages.text('tools.plan.approved')}{LABEL_SEP}{messages.text('tools.plan.executing')}"
            head = info_line("exit_plan_mode", extra=approved)
            plan_document = ctx.display_metadata.get("plan_document")
            if not isinstance(plan_document, str) or not plan_document.strip():
                return head
            uri = _plan_uri_from_result(ctx.result_text)
            header = Text(f"{messages.text('tools.plan.file_label')}{LABEL_SEP}{uri}", style="muted")
            return block(
                head,
                block(header, CompactMarkdown(plan_document), form="bare"),
                form="rule",
            )
        if ctx.status == "denied":
            return status_line("denied", "exit_plan_mode", extra=messages.text("tools.plan.not_approved"))
        return result_block("exit_plan_mode", ctx.status or "error", ctx.result_text, kind="error")


register(EnterPlanModeRenderer())
register(WritePlanRenderer())
register(UpdatePlanRenderer())
register(ExitPlanModeRenderer())
