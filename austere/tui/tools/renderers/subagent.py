"""subagent 域：explore 合并块、后台 spawn 折叠、完成通知与成本条。

`SubagentKillRenderer` 复用 execution 域的私有基类
`BackgroundTaskCompanionRenderer`（两者严格同构，见类 docstring）——这是一处
有意的跨模块私有名导入。
"""

from __future__ import annotations

from rich.console import Group, RenderableType
from rich.padding import Padding
from rich.text import Text

from austere.app.views import SubagentNoticeTask
from austere.core.tools.implementations.subagent import (
    SUBAGENT_TOOL_CALL_MARKER,
    TASK_BRIEF_LIMIT,
)
from austere.tui import messages
from austere.tui.blocks import ClampedOutput, ClampedRenderable, branch_row
from austere.tui.layout import LABEL_SEP, READ_BATCH_RECENT_OPS, compact, count_phrase, format_turn_duration
from austere.tui.markdown import CompactMarkdown
from austere.tui.tools.base import ToolRenderContext, ToolRenderer, tool_head
from austere.tui.tools.registry import get_renderer, register
from austere.tui.tools.renderers.execution import BackgroundTaskCompanionRenderer

# Exploration subagent merged-block conclusion preview, matched to the live
# progress box's budget so the block keeps the same footprint before and after
# it lands. A delegation's whole point is that its raw material never enters the
# transcript; the conclusion is a summary already, and the full text stays in
# the tool journal and the model's context.
_EXPLORE_RESULT_PREVIEW_LINES = 5


class ExploreRenderer(ToolRenderer):
    """派生只读探索子 agent —— 一次调用一个合并块,与 bash 同语法。

    explore 本来就是「跑很久、流进度、产出一段文本」的工具:`task_summary` 占 bash
    的 explanation 位(头行、紧跟工具名),结论挂 ⎿,子 run 成本
    (model/steps/tools/tokens/cache/时长,来自 display_metadata["subagent"])占头部的
    exit/耗时位——委托成本必须对用户可见
    (doc/notes/implemented/2026-07-24-subagent_design.md §9 结论 2 的计量
    失真教训),失败与超时的部分回流同样带价签。进度行只是运行期表面,结论由这个
    块承载。

    `task` 原文不占展示位:它是写给子 agent 的规格文(路径、约束、什么不在范围
    内),截成一行后只剩残片。它留在工具日志与审批面板里,人面上由摘要代表。

    结论正文按 markdown 渲染:它是子 agent 写给人看的散文(带 file:line 锚点、
    Open questions 小节),与正文流、exit_plan_mode 的计划书同族,而不是机器输出。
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
        # its neighbors. A spawn has only STARTED, so it takes the machine-view
        # tool hue: green would claim the exploration already finished well.
        if not self.execution_ok(ctx):
            return "danger"
        if isinstance(ctx.display_metadata.get("subagent_background"), dict):
            return "tool"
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
            # Background spawn confirmation: one head line. The promise prose in
            # the result text is model-facing; the reader gets the conclusion
            # later as the completion-notice block.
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
        """One block for the whole delegation: head (summary + cost folded in)
        and the conclusion. The single completion path — live and replay alike."""
        ok = self.execution_ok(ctx)
        head = self._head(ctx)
        sep = LABEL_SEP
        if note is not None and note.plain:
            head.append(sep, style="muted")
            head.append_text(note)
        if not ok:
            # Failure stays loud even folded into the merged head.
            head.append(sep, style="muted")
            head.append(ctx.status if ctx.status not in ("", "ok") else "error", style="danger")
        cost = self._cost_summary(ctx, duration_ms=duration_ms)
        if cost:
            head.append(sep, style="muted")
            head.append(cost, style="muted")

        rows: list[RenderableType] = [head]
        body = self._conclusion_body(ctx, ok=ok)
        if body is not None:
            glyph_style = "left_rule.tool" if ok else "left_rule.danger"
            rows.append(branch_row(body, rule_style=glyph_style))
        # 同步落盘的答案 URI(austere://subagent/…)——与后台完成通知的 URI 行
        # 同款式;replay 经持久化的 display_metadata 自动生效。
        meta = ctx.display_metadata.get("subagent")
        uri = str(meta.get("uri", "") or "") if isinstance(meta, dict) else ""
        if uri:
            rows.append(Padding(Text(uri, style="muted"), (0, 0, 0, 4)))
        return Group(*rows)

    @staticmethod
    def _conclusion_body(ctx: ToolRenderContext, *, ok: bool) -> RenderableType | None:
        text = ctx.result_text or ""
        if not any(line.strip() for line in text.splitlines()):
            return None
        if not ok:
            # Head-first, never tail: a partial/timeout reflux LEADS with its
            # reason ("[subagent did not finish: …]"), the opposite of a failed
            # command's trailing traceback. The body stays `body`-colored (D28);
            # the head and the `left_rule.danger` rail carry the failure.
            return ClampedOutput(text, max_lines=_EXPLORE_RESULT_PREVIEW_LINES)
        return ClampedRenderable(CompactMarkdown(text), max_lines=_EXPLORE_RESULT_PREVIEW_LINES)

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
        # 摘要取正文色,只在这里:折叠行没有工具名打头(头行说过了),整行就是
        # 内容本身,tool 蓝会把「标签」语气加到一行纯内容上。带工具名的头行
        # (_head / 完成通知)仍是 `Explore · <摘要>` 一整段 label.tool。
        row = Text(renderer._label(ctx), style="body")
        if task_id:
            row.append(sep, style="muted")
            row.append(messages.text("tools.subagent.task_id", task_id=task_id), style="muted")
        rows.append(branch_row(row))
    return Group(*rows)


def render_subagent_notice(task: SubagentNoticeTask) -> RenderableType:
    """后台子代理完成通知块:与同步合并块同语法(头行摘要 + 成本条 +
    ⎿ 结论摘要),外加一行 austere://subagent/ URI 指向全文。"""
    ok = task.status == "completed"
    head = tool_head("explore")
    sep = LABEL_SEP
    if task.task:
        # 与同步块同位同样式:摘要紧跟工具名。`task` 字段装的一直是注册表
        # spawn 时算好的 brief(现在即 task_summary),不是委托原文。
        head.append(sep, style="muted")
        head.append(task.task, style="label.tool")
    if task.task_id:
        head.append(sep, style="muted")
        head.append(messages.text("tools.subagent.task_id", task_id=task.task_id), style="muted")
    if not ok:
        head.append(sep, style="muted")
        head.append(task.status or "error", style="danger")
    cost = subagent_cost_summary(task.cost)
    if cost:
        head.append(sep, style="muted")
        head.append(cost, style="muted")
    rows: list[RenderableType] = [head]
    summary = task.summary.strip()
    if summary:
        glyph_style = "left_rule.tool" if ok else "left_rule.danger"
        body: RenderableType = (
            ClampedRenderable(CompactMarkdown(summary), max_lines=_EXPLORE_RESULT_PREVIEW_LINES)
            if ok
            # 失败摘要以 reason 开头,head-first 与同步路径一致;正文恒 body
            # (D28),失败由头行与 `left_rule.danger` 轨道承载。
            else ClampedOutput(summary, max_lines=_EXPLORE_RESULT_PREVIEW_LINES)
        )
        rows.append(branch_row(body, rule_style=glyph_style))
    if task.uri:
        rows.append(Padding(Text(task.uri, style="muted"), (0, 0, 0, 4)))
    return Group(*rows)


def subagent_cost_summary(meta: object, *, fallback_duration_ms: int | None = None) -> str:
    """委托成本条:同步合并块与后台完成通知块共用同一形状
    (outcome_cost_metadata 的 dict)。"""
    if not isinstance(meta, dict):
        meta = {}
    parts: list[str] = []
    model = str(meta.get("model") or "")
    if model:
        parts.append(model)
    steps = meta.get("steps")
    if isinstance(steps, int) and steps > 0:
        parts.append(count_phrase(steps, "step"))
    tool_calls = meta.get("tool_calls")
    if isinstance(tool_calls, int) and tool_calls > 0:
        parts.append(count_phrase(tool_calls, "tool"))
    usage = meta.get("usage")
    if isinstance(usage, dict):
        total = usage.get("total_tokens")
        if isinstance(total, int) and total > 0:
            parts.append(count_phrase(total, "token", grouped=True))
        rate = usage.get("cache_hit_rate")
        if isinstance(rate, (int, float)):
            parts.append(messages.text("tools.subagent.cache_hit", rate=rate))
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
