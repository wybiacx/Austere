"""subagent 域：explore 合并块、后台 spawn 折叠、完成通知与成本条。

`SubagentKillRenderer` 复用 execution 域的私有基类
`BackgroundTaskCompanionRenderer`（两者严格同构，见类 docstring）——这是一处
有意的跨模块私有名导入。
"""

from __future__ import annotations

from rich.console import Group, RenderableType
from rich.text import Text

from austere.app.output_details import ToolOutputReference
from austere.app.views import SubagentNoticeTask
from austere.core.tools.implementations.subagent import (
    SUBAGENT_TOOL_CALL_MARKER,
    TASK_BRIEF_LIMIT,
)
from austere.tui import messages
from austere.tui.blocks import ClampedRenderable, block, branch_row
from austere.tui.blocks.execution_details import ExecutionDetails
from austere.tui.layout import LABEL_SEP, READ_BATCH_RECENT_OPS, compact, count_phrase, format_turn_duration
from austere.tui.tools.base import ToolRenderContext, ToolRenderer, tool_head
from austere.tui.tools.registry import get_renderer, register
from austere.tui.tools.renderers.execution import BackgroundTaskCompanionRenderer

_EXPLORE_ERROR_PREVIEW_LINES = 2


def _completion_body(status: str, meta: object, text: str) -> RenderableType:
    if status == "completed":
        return Text(messages.text("tools.subagent.completed"), style="muted")
    status_key = {
        "partial": "tools.subagent.partial",
        "timeout": "tools.subagent.timed_out",
    }.get(status, "tools.subagent.failed")
    body = Text(messages.text(status_key), style="danger")
    reason = meta.get("failure_reason") if isinstance(meta, dict) else None
    if not isinstance(reason, str) or not reason.strip():
        # Older recordings lead with the failure reason, then partial findings.
        reason = next((line for line in text.splitlines() if line.strip()), "")
    if reason.strip():
        body.append(LABEL_SEP, style="muted")
        body.append(reason, style="body")
    return ClampedRenderable(body, max_lines=_EXPLORE_ERROR_PREVIEW_LINES)


class ExploreRenderer(ToolRenderer):
    """一次委托一个完成块：任务标签、调用数与耗时，异常另附简短原因。

    调查正文、答案 URI 和完整计量留在模型结果与持久化记录中；运行中进度仍由
    live 面展示。`task_summary` 是人类可读标签，不是子代理的结果摘要。
    """

    name = "explore"
    result_supersedes_call = True
    merged_execution = True
    # The trail is one line per sub-run tool call, rendered in the main agent's
    # own read grammar — so it takes the main agent's own budget for the same
    # thing. The head already carries the running total; more lines below it
    # only repeat the prefix and push the prompt down.
    live_output_max_lines = READ_BATCH_RECENT_OPS
    # The sync path's only progress signal is this trail; counting it gives the
    # live head the same `N tools` the background panel pulls from the registry.
    live_tool_call_marker = SUBAGENT_TOOL_CALL_MARKER

    def is_merged_execution(self, ctx: ToolRenderContext) -> bool:
        # Background spawn (the default) returns a task id immediately: a
        # normal small block, progress lives in the `subagent` chip's group and
        # the conclusion arrives as a SUBAGENT_TASK_NOTIFIED block. Only the
        # sync path holds its call for the single merged completion.
        #
        # Judge by the RESULT metadata when present — it says what actually
        # ran. Arguments alone misclassify replays of runs saved before the
        # background feature (no run_in_background key, yet the call ran
        # sync) and registry-less sync fallbacks. At the live hold point
        # (POLICY_DECIDED precedes the result) an omitted key is ambiguous:
        # whether it means "background default" depends on the wiring
        # (registry present or not), which the renderer cannot see. Resolve
        # ambiguity toward HOLDING — a held block is reversible: the
        # completion either renders the merged block (sync run, live box
        # meanwhile) or, via result_supersedes_call, drops the held block a
        # beat later for the compact spawn confirmation.
        metadata = ctx.display_metadata
        if isinstance(metadata.get("subagent_background"), dict):
            return False
        if isinstance(metadata.get("subagent"), dict):
            return True
        return not bool(ctx.arguments.get("run_in_background", False))

    def _label(self, ctx: ToolRenderContext) -> str:
        """The exploration's name on every human-facing surface.

        `task_summary` is required, so the fallback exists for ONE case:
        replaying a run saved before the argument existed. Those calls have no
        summary and no longer render the task either, so without it a historical
        block would not say a word about what it explored.

        Capped at the registry's limit VALUE (`TASK_BRIEF_LIMIT`, the single
        literal) but not its measure: this side counts cells (D15) while
        core pre-cuts the registry's stored brief in characters,
        so a CJK summary can read shorter here than on the background panel
        row — a registered residual (the core-side cut is outside the TUI
        convergence). The head is a wrapping Text in the transcript, so an
        uncapped fallback — the first line of a task, which is often the
        whole spec — would wrap into a paragraph.
        """
        args = ctx.arguments_for_display
        summary = str(args.get("task_summary", "") or "")
        if not summary.strip():
            summary = str(args.get("task", "") or "").strip().split("\n")[0]
        label = compact(summary, TASK_BRIEF_LIMIT)
        return label

    def live_head_suffix(self, ctx):
        # Same string the committed heads carry, from the same builder — bash's
        # explanation and this are the same slot on the same grammar.
        return self._label(ctx)

    def execution_ok(self, ctx: ToolRenderContext) -> bool:
        """Whether the delegation reads as a success. Unlike the execution
        tools there is no exit code — a partial/timeout reflux is already
        encoded in the tool status."""
        return ctx.status == "ok" or ctx.status == ""

    def result_bullet_style(self, ctx):
        # Every other explore block carries a ● (the sync merged completion and
        # the background completion notice both get one from the events layer);
        # without this the background spawn confirmation — the DEFAULT path in
        # the tty CLI — would be the one explore block sitting 2 columns left of
        # its neighbors. The committed spawn is a neutral historical record;
        # the live panel owns running state, and completion owns the outcome.
        if not self.execution_ok(ctx):
            return "danger"
        if isinstance(ctx.display_metadata.get("subagent_background"), dict):
            return "muted"
        return "success"

    def _head(self, ctx: ToolRenderContext) -> Text:
        # `Explore · <summary>`, the same position and style bash gives its
        # explanation (execution_call_head) — one grammar for both.
        head = tool_head(self.name)
        label = self._label(ctx)
        if label:
            head.append(LABEL_SEP, style="muted")
            head.append(label, style="label.tool")
        return head

    def render_call(self, ctx):
        # Degraded paths only (denial, crash flush): the merged completion block
        # supersedes this one, so it never doubles up on the normal path.
        return self._head(ctx)

    def render_result(self, ctx):
        spawn = ctx.display_metadata.get("subagent_background")
        if isinstance(spawn, dict) and (ctx.status == "ok" or ctx.status == ""):
            # Background spawn confirmation: one head line. The result prose is
            # model-facing; the completion notice later reports status and cost.
            head = self._head(ctx)
            sep = LABEL_SEP
            task_id = str(spawn.get("task_id", "") or "")
            head.append(sep, style="muted")
            background = messages.text("tools.subagent.background")
            label = messages.text("tools.subagent.task_id", task_id=task_id) if task_id else background
            head.append(label, style="muted")
            if task_id:
                head.append(sep, style="muted")
                head.append(background, style="muted")
            return head
        return self.render_merged_result(ctx)

    def render_merged_result(
        self,
        ctx: ToolRenderContext,
        *,
        note: Text | None = None,
        duration_ms: int | None = None,
    ) -> RenderableType:
        """The same compact completion record for live output and replay."""
        ok = self.execution_ok(ctx)
        meta = ctx.display_metadata.get("subagent")
        head = self._head(ctx)
        sep = LABEL_SEP
        if note is not None and note.plain:
            head.append(sep, style="muted")
            head.append_text(note)
        status = "completed"
        if not ok:
            status = meta.get("status") if isinstance(meta, dict) else None
            if status not in ("partial", "timeout", "error"):
                status = ctx.status if ctx.status not in ("", "ok") else "error"
        cost = self._cost_summary(ctx, duration_ms=duration_ms)
        if cost:
            head.append(sep, style="muted")
            head.append(cost, style="muted")
        body = _completion_body(status, meta, ctx.result_text)
        return block(head, body, rule_style="left_rule.tool" if ok else "left_rule.danger")

    def render_details(self, ctx, *, note=None, duration_ms=None):
        if isinstance(ctx.display_metadata.get("subagent_background"), dict):
            return None
        meta = ctx.display_metadata.get("subagent")
        fallback = {"uri": meta.get("uri")} if isinstance(meta, dict) else None
        return ExecutionDetails(
            self.render_merged_result(ctx, note=note, duration_ms=duration_ms),
            str(ctx.arguments.get("task") or ""),
            ctx.result_text,
            ctx.output_reference() or ctx.output_reference(fallback),
            body_format="markdown",
            truncated=bool(ctx.output.get("context_truncated") or ctx.output.get("source_truncated")),
            error=str(ctx.output.get("persist_error") or ""),
        )

    @staticmethod
    def _cost_summary(ctx: ToolRenderContext, *, duration_ms: int | None = None) -> str:
        meta = ctx.display_metadata.get("subagent")
        return subagent_cost_summary(meta, fallback_duration_ms=duration_ms)


class SubagentKillRenderer(BackgroundTaskCompanionRenderer):
    """停止后台探索子 agent —— bash_kill 的同族,共用后台伴生工具的块语法。

    两者严格同构:同一个 `task_id` 参数、同一条「一行状态消息」结果,所以共用
    同一个基类而不是自成一格。没有它就落到 generic renderer,那是这个语法体系
    里唯一一块把参数摊成 `│ key: value` 表格、把同一个 task id 在 call 与
    result 两块里各打一遍、且头行不带 ● 因而比左右邻居左移两列的块。
    """

    name = "subagent_kill"


def is_explore_background_spawn(ctx: ToolRenderContext) -> bool:
    """Whether this explore result is a background spawn confirmation.

    events.py batches these so the spawns of ONE tool batch fold into one block:
    a batch of parallel delegations is a single act, and one head line per spawn
    turns it into a wall of near-identical lines.
    """
    return (
        ctx.name == "explore"
        and ctx.status in ("", "ok")
        and isinstance(ctx.display_metadata.get("subagent_background"), dict)
    )


def render_explore_spawn_batch(contexts: list[ToolRenderContext]) -> RenderableType:
    """One block for a batch of background spawns: a counted head with each
    delegation hung under its own ⎿.

    The head drops the per-task detail (the summaries differ, so no shared one
    exists) and the rows drop the tool name and the `background` word (the head
    said both). A lone spawn never reaches here — it keeps the single head line
    that carries its summary and task id inline.
    """
    renderer = get_renderer("explore")
    sep = LABEL_SEP
    head = tool_head("explore")
    head.append(sep, style="muted")
    head.append(count_phrase(len(contexts), "exploration"), style="muted")
    head.append(sep, style="muted")
    head.append(messages.text("tools.subagent.background"), style="muted")
    rows: list[RenderableType] = [head]
    for ctx in contexts:
        spawn = ctx.display_metadata.get("subagent_background")
        task_id = str(spawn.get("task_id", "") or "") if isinstance(spawn, dict) else ""
        # 折叠行没有工具名打头，摘要用正文色；带工具名的头行仍用
        # label.tool 的浅中性灰，元信息继续使用 muted。
        row = Text(renderer._label(ctx), style="body")
        if task_id:
            row.append(sep, style="muted")
            row.append(messages.text("tools.subagent.task_id", task_id=task_id), style="muted")
        rows.append(branch_row(row))
    return Group(*rows)


def render_subagent_notice(task: SubagentNoticeTask) -> RenderableType:
    """后台完成通知与同步完成块共享字段预算，不重复展示调查正文。"""
    ok = task.status == "completed"
    head = tool_head("explore")
    sep = LABEL_SEP
    if task.task:
        # 与同步块同位同样式:摘要紧跟工具名。`task` 字段装的一直是注册表
        # spawn 时算好的 brief(现在即 task_summary),不是委托原文。
        head.append(sep, style="muted")
        head.append(task.task, style="label.tool")
    cost = subagent_cost_summary(task.cost)
    if cost:
        head.append(sep, style="muted")
        head.append(cost, style="muted")
    body = _completion_body(task.status, task.cost, task.summary)
    return block(head, body, rule_style="left_rule.tool" if ok else "left_rule.danger")


def render_subagent_notice_details(task: SubagentNoticeTask, *, run_id: str) -> ExecutionDetails:
    reference = (
        ToolOutputReference(run_id, task.uri) if run_id and task.uri and task.answer_persisted is not False else None
    )
    head = render_subagent_notice(task)
    if task.answer_persisted is False:
        head = Group(head, branch_row(Text(messages.text("transcript.details.inline_unsaved"), style="warning")))
    return ExecutionDetails(
        head,
        "",
        task.summary,
        reference,
        body_format="markdown",
        truncated=task.summary_truncated is not False,
    )


def subagent_cost_summary(meta: object, *, fallback_duration_ms: int | None = None) -> str:
    """委托成本条:同步合并块与后台完成通知块共用同一形状
    (outcome_cost_metadata 的 dict)。"""
    if not isinstance(meta, dict):
        meta = {}
    parts: list[str] = []
    tool_calls = meta.get("tool_calls")
    if isinstance(tool_calls, int) and tool_calls >= 0:
        parts.append(count_phrase(tool_calls, "tool"))
    # A sub-run is turn-scale, so it feeds format_duration whole seconds
    # (`41s` / `1m 27s`) like the turn marker does (D16) — the millisecond
    # tier belongs to the execution tools' footers. The
    # call's wall time is the fallback when the outcome carried no metering
    # (a spawn that failed before producing an outcome).
    duration = meta.get("duration_ms")
    if not isinstance(duration, int) or duration <= 0:
        duration = fallback_duration_ms if isinstance(fallback_duration_ms, int) and fallback_duration_ms > 0 else None
    if duration is not None:
        parts.append(format_turn_duration(duration / 1000))
    return LABEL_SEP.join(parts)


register(ExploreRenderer())
register(SubagentKillRenderer())
