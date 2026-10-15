"""View-model projections for REPL screens.

These dataclasses are the app-to-frontend contract for static slash-command
screens. They keep terminal renderers from reaching into live runtime,
history, provider, or persistence objects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from austere.app.attachments import user_prompt_text
from austere.core.context import ContextUsageSnapshot, HistoryItemKind, HistoryStore, compact_trigger_tokens
from austere.core.llm import LLMMessage, TextBlock, llm_message_text
from austere.core.persistence import InMemoryRunStore, RunCheckpoint, RunCheckpointRecord
from austere.core.runtime import RollbackPreview

if TYPE_CHECKING:
    from austere.app.model_selection import ModelChoice, ModelSelection
    from austere.app.runtime import AgentRuntimeV2

RECENT_RUNS_LIMIT = 5
RollbackScope = Literal["conversation", "all"]


@dataclass(frozen=True)
class ModelRow:
    provider: str
    model: str
    model_name: str
    current: bool = False


@dataclass(frozen=True)
class ModelsView:
    models: tuple[ModelRow, ...] = ()
    reasoning: str = "default"
    issue: str = ""


@dataclass(frozen=True)
class ReasoningOptionsView:
    model: ModelRow | None = None
    options: tuple[str, ...] = ()
    selected: str = "default"
    default_reasoning: str = "default"
    accepts_native: bool = False
    source: str = ""
    disabled_reason: str = ""
    issue: str = ""
    error_type: str = ""


@dataclass(frozen=True)
class ModelSwitchView:
    code: str = ""
    model: str = ""
    reasoning: str = "default"
    error_type: str = ""
    vision_unknown: bool = False
    provider: str = ""
    operation: Literal["model", "effort"] = "model"
    options: tuple[str, ...] = ()
    reasoning_unverified: bool = False
    reasoning_menu_shown: bool = False
    effort_repair: bool = False


@dataclass(frozen=True)
class HistoryItemView:
    index: int
    kind: str
    role: str = ""
    text: str = ""
    tool_names: tuple[str, ...] = ()
    tool_name: str = ""
    tool_status: str = ""
    artifact_summary: str = ""


@dataclass(frozen=True)
class MessagesView:
    items: tuple[HistoryItemView, ...]


@dataclass(frozen=True)
class SummaryView:
    summary_id: str = ""
    text: str = ""

    @property
    def has_summary(self) -> bool:
        return bool(self.summary_id)


@dataclass(frozen=True)
class ToolRow:
    name: str
    provider: str
    risk: str
    description: str


@dataclass(frozen=True)
class ToolsView:
    tools: tuple[ToolRow, ...]


@dataclass(frozen=True)
class TaskPanelRow:
    id: str
    status: str
    subject: str


@dataclass(frozen=True)
class WakeTaskRow:
    task_id: str
    command: str
    # Negative values are signal terminations (POSIX subprocess convention).
    exit_code: int
    explanation: str = ""


@dataclass(frozen=True)
class WakeNoticeView:
    tasks: tuple[WakeTaskRow, ...]


@dataclass(frozen=True)
class SubagentNoticeTask:
    """一个后台子代理完成通知条目;每条渲染为独立的 ● 块(与 WakeNoticeView
    的单块多行形态不同构,所以没有对应的 View 容器)。"""

    task_id: str
    status: str
    uri: str
    task: str
    summary: str
    # ``outcome_cost_metadata`` 形状，包含完整计量及可选 failure_reason。
    cost: dict
    summary_truncated: bool | None = None
    answer_persisted: bool | None = None


@dataclass(frozen=True)
class SubagentPanelRow:
    """钉住的 SubAgent 面板一行:一个运行中的后台子代理的实时快照。

    cli 从注册表快照逐字段映射而来——TUI 消费的是这里的视图模型,不
    duck-type core 的注册表行(SubagentNoticeTask 的同族边界约定)。"""

    task_id: str
    status: str
    task_brief: str
    latest_action: str
    elapsed_seconds: float
    # 已开始的工具调用数;0 表示子 agent 还在第一次 LLM 调用里,面板此时不
    # 显示这一段。
    tool_calls: int = 0
    # 最近几条动作(旧在前),详情页列出;latest_action 即其最后一条。
    recent_actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShellTaskRow:
    """后台 shell 组的一行:一个仍在运行的 bash/shell 后台任务的快照。

    与 SubagentPanelRow 同族的边界约定:cli 从 core 注册表的纯 peek 快照
    逐字段映射而来。只列运行中的任务——状态栏 chip 的计数与展开后的行数
    必须是同一个集合。"""

    task_id: str
    command: str
    elapsed_seconds: float
    explanation: str = ""


@dataclass(frozen=True)
class ShellTaskDetail:
    """后台 shell 任务详情页的一帧:命令全文与日志末尾几行。

    同样来自 core 的纯 peek(`peek_task_output_tail`):看一眼不推进模型的
    read_offset,也不吞掉它还欠着的退出通知。`exit_code` 为 None 表示仍在运行。"""

    task_id: str
    command: str
    elapsed_seconds: float
    lines: tuple[str, ...]
    exit_code: int | None = None
    explanation: str = ""


@dataclass(frozen=True)
class RunRow:
    run_id: str
    graph_name: str
    status: str
    current_node: str
    updated_at: float
    summary: str = ""
    workspace: str = ""
    error: str = ""


@dataclass(frozen=True)
class RunsView:
    runs: tuple[RunRow, ...]


@dataclass(frozen=True)
class ResumeHintView:
    """Whether this run survives the process, and the argv that brings it back.

    `command_argv` is unquoted argv, not a command line: quoting is a platform
    rendering decision (POSIX vs Windows) that belongs to the frontend. Empty
    whenever `resumable` is False.
    """

    run_id: str
    resumable: bool
    command_argv: tuple[str, ...] = ()


@dataclass(frozen=True)
class CheckpointRow:
    checkpoint_id: str
    created_at: float
    summary: str
    label: str


@dataclass(frozen=True)
class CheckpointsView:
    checkpoints: tuple[CheckpointRow, ...]


@dataclass(frozen=True)
class RollbackChangeRow:
    path: str
    action: str
    conflict: str = ""


@dataclass(frozen=True)
class RollbackPreviewView:
    """What a rollback would discard, shown while its scope is being chosen.

    Transient decision context rather than a transcript record: a successful
    rollback reprints the whole transcript right after, so the frontend shows
    this next to the scope menu and drops it with the menu.
    """

    target_label: str
    changes: tuple[RollbackChangeRow, ...] = ()
    unknown_side_effects: tuple[str, ...] = ()


@dataclass(frozen=True)
class RollbackDraft:
    """The user input a rollback is about to discard, for input-line prefill.

    ``text`` is the untouched prompt (newlines included), not the checkpoint
    summary — that one is whitespace-collapsed and truncated for menu labels.
    """

    text: str = ""
    has_attachments: bool = False


@dataclass(frozen=True)
class NodeTimingRow:
    node_id: str
    count: int
    total_ms: int
    avg_ms: int
    max_ms: int


@dataclass(frozen=True)
class ContextStatusView:
    """The three context-usage numbers the persistent status row needs.

    Split out of `StatsView` because the toolbar re-reads this on every
    repaint — a ticker runs at ~7Hz while a turn executes, and prompt_toolkit
    also rebuilds the row on every keystroke. `build_stats_view` walks the step
    list six times, scans history for summaries, copies the artifact index, and
    sorts node timings; none of that reaches the 15-column gauge.

    `compact_at_tokens` keeps `StatsView`'s name rather than `SessionStatus`'s
    `context_limit_tokens`: the number is the compaction trigger, and a third
    spelling would only widen the drift.
    """

    context_tokens: int
    compact_at_tokens: int
    context_overflow_tokens: int


@dataclass(frozen=True)
class StatsView:
    run_id: str
    steps: int
    history_items: int
    artifacts: int
    summaries: int
    total_tokens: int
    last_reported_prompt_tokens: int | None
    context_tokens: int
    compact_at_tokens: int
    context_overflow_tokens: int
    token_budget: int
    compact_threshold: float
    # 与 last_reported_prompt_tokens 同一个 llm step 的本地 context-cost 估算。
    # 配对只认 llm step(与校准锚点同源):summarize 纠正重试合计 usage 的
    # compact step 进不了这一对。estimate 恒为本地原始值——校准 ratio 的分母,
    # reported 即分子,留作诊断。
    last_prompt_estimated_tokens: int | None = None
    # 最新 context step 采用的校准系数;None = 无锚点(context_tokens 为本地值)。
    calibration_ratio: float | None = None
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    cache_write_tokens: int = 0
    cache_hit_rate: float | None = None
    steps_by_node: dict[str, int] = field(default_factory=dict)
    node_timings: tuple[NodeTimingRow, ...] = ()


def _model_choice(selection: ModelSelection, provider: str, model: str) -> ModelChoice | None:
    return next((c for c in selection.candidates() if (c.provider, c.model) == (provider, model)), None)


def build_models_view(selection: ModelSelection, *, reasoning: str) -> ModelsView:
    return ModelsView(
        models=tuple(
            ModelRow(c.provider, c.model, c.model_name, c == selection.current) for c in selection.candidates()
        ),
        reasoning=reasoning,
    )


def build_reasoning_options_view(selection: ModelSelection, provider: str, model: str) -> ReasoningOptionsView:
    choice = _model_choice(selection, provider, model)
    if choice is None:
        return ReasoningOptionsView(issue="config_error")
    try:
        controls = selection.controls(choice)
        default = selection.resolve(choice)
    except Exception as exc:
        return ReasoningOptionsView(issue="config_error", error_type=type(exc).__name__)
    options = ("default", *controls.options)
    selected = selection.option if choice == selection.current else "default"
    source = controls.source
    if selected not in options and controls.accepts_native:
        options = (*options, selected)
        source = "protocol"
    return ReasoningOptionsView(
        model=ModelRow(choice.provider, choice.model, choice.model_name, choice == selection.current),
        options=options,
        selected=selected,
        default_reasoning=default.reasoning,
        accepts_native=controls.accepts_native,
        source=source,
        disabled_reason=controls.disabled_reason,
    )


def build_model_preview_view(selection: ModelSelection, provider: str, model: str, option: str) -> ModelSwitchView:
    choice = _model_choice(selection, provider, model)
    if choice is None:
        return ModelSwitchView(code="config_error")
    try:
        resolved = selection.resolve(choice, option)
    except Exception as exc:
        return ModelSwitchView(code="config_error", error_type=type(exc).__name__)
    return ModelSwitchView(
        code="preview", model=choice.model_name, reasoning=resolved.reasoning, provider=choice.provider
    )


def build_messages_view(history: HistoryStore) -> MessagesView:
    rows: list[HistoryItemView] = []
    for index, item in enumerate(history.items()):
        if item.kind == HistoryItemKind.SUMMARY:
            rows.append(HistoryItemView(index=index, kind="summary", text=str(item.content)[:300]))
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            observation = item.content
            rows.append(
                HistoryItemView(
                    index=index,
                    kind="tool_result",
                    tool_name=observation.tool_name,
                    tool_status=observation.result.status,
                    text=(observation.result.text or "")[:200],
                )
            )
        elif item.kind == HistoryItemKind.ARTIFACT:
            rows.append(
                HistoryItemView(
                    index=index,
                    kind="artifact",
                    artifact_summary=item.content.summary()[:200],
                )
            )
        elif item.kind == HistoryItemKind.MESSAGE:
            message = item.content
            tool_names = tool_call_names(message)
            rows.append(
                HistoryItemView(
                    index=index,
                    kind="message",
                    role=message.role,
                    text=llm_message_text(message)[:300],
                    tool_names=tool_names,
                )
            )
    return MessagesView(items=tuple(rows))


def build_summary_view(history: HistoryStore) -> SummaryView:
    latest = history.latest_summary()
    if latest is None:
        return SummaryView()
    return SummaryView(summary_id=latest.id, text=str(latest.content))


def build_tools_view(runtime: AgentRuntimeV2) -> ToolsView:
    return ToolsView(
        tools=tuple(
            ToolRow(
                name=definition.name,
                provider=definition.provider or "-",
                risk=definition.risk.value,
                description=definition.description,
            )
            for definition in runtime.executor.provider.list()
        )
    )


def build_task_panel_rows(runtime: AgentRuntimeV2) -> tuple[TaskPanelRow, ...]:
    items = runtime.run.state.data.get("tasks", {}).get("items", {})
    return tuple(TaskPanelRow(id=task["id"], status=task["status"], subject=task["subject"]) for task in items.values())


# The builders below are the ONLY frontend read path for live background
# work, and all must stay a pure peek: `running_task_rows`,
# `peek_task_output_tail` and `rows_for_display` are the registries' declared
# non-consuming entries.
# Reaching for anything else here (a drain, a read, an exit mark) would let a
# glance at the status row swallow the notification the model is still owed.
# Read fresh per render — `runtime.run` is replaced on load/resume.


def build_shell_task_rows(runtime: AgentRuntimeV2) -> tuple[ShellTaskRow, ...]:
    from austere.core.tools.implementations.shell import background as shell_background

    return tuple(
        ShellTaskRow(
            task_id=row.task_id,
            command=row.command,
            elapsed_seconds=row.elapsed_seconds,
            explanation=row.explanation,
        )
        for row in shell_background.running_task_rows(runtime.run.id)
    )


def build_shell_task_detail(runtime: AgentRuntimeV2, task_id: str) -> ShellTaskDetail | None:
    from austere.core.tools.implementations.shell import background as shell_background

    peek = shell_background.peek_task_output_tail(runtime.run.id, task_id)
    if peek is None:
        return None
    return ShellTaskDetail(
        task_id=peek.task_id,
        command=peek.command,
        elapsed_seconds=peek.elapsed_seconds,
        lines=peek.lines,
        exit_code=peek.exit_code,
        explanation=peek.explanation,
    )


def build_subagent_panel_rows(runtime: AgentRuntimeV2) -> tuple[SubagentPanelRow, ...]:
    registry = runtime.subagent_registry
    if registry is None:
        return ()
    return tuple(
        SubagentPanelRow(
            task_id=row.task_id,
            status=row.status,
            task_brief=row.task_brief,
            latest_action=row.latest_action,
            elapsed_seconds=row.elapsed_seconds,
            tool_calls=row.tool_calls,
            recent_actions=row.recent_actions,
        )
        for row in registry.rows_for_display()
    )


def build_runs_view(runtime: AgentRuntimeV2) -> RunsView:
    records = sorted(runtime.list_saved_run_records(), key=lambda record: record.updated_at, reverse=True)
    return _build_runs_view_from_records(records[:RECENT_RUNS_LIMIT], newest_first=False)


def build_resumable_runs_view(runtime: AgentRuntimeV2) -> RunsView:
    return _build_runs_view_from_records(
        runtime.list_resumable_run_records(limit=RECENT_RUNS_LIMIT),
        newest_first=True,
    )


def build_resume_candidates_view(runtime: AgentRuntimeV2) -> RunsView:
    return _build_runs_view_from_records(
        runtime.list_loadable_run_records(),
        newest_first=True,
        limit=None,
    )


def build_resume_hint(runtime: AgentRuntimeV2) -> ResumeHintView:
    run_id = runtime.run.id
    if isinstance(runtime.run_store, InMemoryRunStore):
        return ResumeHintView(run_id=run_id, resumable=False)
    return ResumeHintView(
        run_id=run_id,
        resumable=True,
        command_argv=(*runtime.resume_command_base, "--resume", run_id),
    )


def build_checkpoints_view(runtime: AgentRuntimeV2) -> CheckpointsView:
    all_checkpoints = runtime.list_checkpoints()
    hidden_checkpoint_id = _current_rollback_baseline_checkpoint_id(all_checkpoints)
    checkpoints = [
        checkpoint
        for checkpoint in all_checkpoints
        if checkpoint.kind == "turn_start" and checkpoint.checkpoint_id != hidden_checkpoint_id
    ]
    checkpoints.sort(key=lambda checkpoint: checkpoint.sequence, reverse=True)
    return CheckpointsView(checkpoints=tuple(build_checkpoint_row(checkpoint) for checkpoint in checkpoints))


def _current_rollback_baseline_checkpoint_id(checkpoints: list[RunCheckpointRecord]) -> str | None:
    if not checkpoints or checkpoints[-1].kind != "rollback_result":
        return None
    rollback_sequence = checkpoints[-1].sequence
    for checkpoint in reversed(checkpoints[:-1]):
        if checkpoint.kind == "turn_start" and checkpoint.sequence < rollback_sequence:
            return checkpoint.checkpoint_id
    return None


def build_checkpoint_row(checkpoint: RunCheckpointRecord) -> CheckpointRow:
    summary = " ".join(checkpoint.summary.split())[:70]
    created = _format_checkpoint_time(checkpoint.created_at)
    if summary:
        label = f"回到发送「{summary}」之前 · {created}"
    else:
        label = f"回到下一次用户输入之前 · {created}"
    return CheckpointRow(
        checkpoint_id=checkpoint.checkpoint_id,
        created_at=checkpoint.created_at,
        summary=summary,
        label=label,
    )


def build_rollback_preview_view(preview: RollbackPreview) -> RollbackPreviewView:
    return RollbackPreviewView(
        target_label=build_checkpoint_row(preview.checkpoint).label,
        changes=tuple(
            RollbackChangeRow(path=change.path, action=change.action, conflict=change.conflict)
            for change in preview.changes
        ),
        unknown_side_effects=preview.unknown_side_effects,
    )


def build_rollback_draft(checkpoint: RunCheckpoint, history: HistoryStore) -> RollbackDraft:
    """Recover the user input this rollback discards, for input-line prefill.

    A turn_start checkpoint is taken BEFORE its user message is appended, so
    the message lives only in the pre-rollback history: this must run before
    the rollback is applied. Only the boundary turn is recovered — later turns
    stay discarded. The prompt is read back through ``user_prompt_text``, so
    the generated attachment summary never leaks into the draft — including
    for an attachment-only message, whose prompt block was never written.
    """
    baseline_ids = {str(item.get("id", "")) for item in checkpoint.snapshot.history}
    for item in history.items():
        if item.id in baseline_ids:
            continue
        if item.kind != HistoryItemKind.MESSAGE or item.metadata.runtime_reminder:
            continue
        message = item.content
        if message.role != "user":
            # The rolled-back turn had no user input (e.g. a background wake
            # turn opens with reminders only); nothing to put back.
            return RollbackDraft()
        has_attachments = any(not isinstance(block, TextBlock) for block in message.content)
        return RollbackDraft(text=user_prompt_text(message), has_attachments=has_attachments)
    return RollbackDraft()


def _format_checkpoint_time(ts: float) -> str:
    if ts <= 0:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _build_runs_view_from_records(records, *, newest_first: bool, limit: int | None = RECENT_RUNS_LIMIT) -> RunsView:
    rows: list[RunRow] = []
    recent_records = list(records if limit is None else records[:limit])
    if not newest_first:
        recent_records.reverse()
    for record in recent_records:
        rows.append(
            RunRow(
                run_id=record.run_id,
                graph_name=record.graph_name,
                status=record.status,
                current_node=record.current_node,
                updated_at=record.updated_at,
                summary=record.summary,
                workspace=record.workspace,
                error=record.error,
            )
        )
    return RunsView(runs=tuple(rows))


def build_context_status_view(runtime: AgentRuntimeV2) -> ContextStatusView:
    """Project just the context-usage numbers, cheaply enough for a render path.

    `build_stats_view` composes this so the two can never report different
    numbers for the same run.
    """
    context_step = _latest_context_step(runtime.run.state.steps)
    usage = _context_usage(context_step)
    ratio = usage.calibration_ratio
    overflow = usage.overflow_tokens
    if usage.calibrated_tokens is not None:
        # usage 锚定校准值(provider 口径)优先:与 compact_at_tokens 同口径,
        # gauge 的 100% 才真正对应触发线。本地原始值仍在 step 上。
        context_tokens = usage.calibrated_tokens
    else:
        context_tokens = usage.estimated_tokens
    return ContextStatusView(
        context_tokens=context_tokens,
        compact_at_tokens=compact_trigger_tokens(runtime.token_budget, runtime.compact_threshold),
        # overflow 是本地口径的量,换算后与上面两个数字同单位。
        context_overflow_tokens=round(overflow * ratio) if ratio is not None else overflow,
    )


def build_stats_view(runtime: AgentRuntimeV2) -> StatsView:
    run = runtime.run
    steps = run.state.steps
    steps_by_node: dict[str, int] = {}
    for step in steps:
        steps_by_node[step.node_id] = steps_by_node.get(step.node_id, 0) + 1
    context = build_context_status_view(runtime)
    context_step = _latest_context_step(steps)
    context_usage = _context_usage(context_step)
    usage_step = _latest_usage_step(steps)
    cache_hit_tokens = sum((step.usage.cache_hit_tokens if step.usage else 0) for step in steps)
    cache_miss_tokens = sum((step.usage.cache_miss_tokens if step.usage else 0) for step in steps)
    cache_measured_tokens = cache_hit_tokens + cache_miss_tokens
    return StatsView(
        run_id=run.id,
        steps=len(steps),
        history_items=len(runtime.history),
        artifacts=len(run.artifacts.list()),
        summaries=sum(1 for _ in runtime.history.items(kind=HistoryItemKind.SUMMARY)),
        total_tokens=sum((step.usage.total_tokens if step.usage else 0) for step in steps),
        last_reported_prompt_tokens=usage_step.usage.prompt_tokens if usage_step is not None else None,
        last_prompt_estimated_tokens=(usage_step.inputs.estimated_tokens or None) if usage_step is not None else None,
        calibration_ratio=context_usage.calibration_ratio,
        cache_hit_tokens=cache_hit_tokens,
        cache_miss_tokens=cache_miss_tokens,
        cache_write_tokens=sum((step.usage.cache_write_tokens if step.usage else 0) for step in steps),
        cache_hit_rate=(cache_hit_tokens / cache_measured_tokens) if cache_measured_tokens else None,
        context_tokens=context.context_tokens,
        compact_at_tokens=context.compact_at_tokens,
        context_overflow_tokens=context.context_overflow_tokens,
        token_budget=runtime.token_budget,
        compact_threshold=runtime.compact_threshold,
        steps_by_node=steps_by_node,
        node_timings=_aggregate_node_timings(steps),
    )


def _aggregate_node_timings(steps) -> tuple[NodeTimingRow, ...]:
    # Note: a tools-node step duration includes any human approval wait; the
    # per-tool execution time lives on ToolResult.duration_ms instead.
    totals: dict[str, tuple[int, int, int]] = {}
    for step in steps:
        count, total_ms, max_ms = totals.get(step.node_id, (0, 0, 0))
        totals[step.node_id] = (count + 1, total_ms + step.duration_ms, max(max_ms, step.duration_ms))
    rows = [
        NodeTimingRow(
            node_id=node_id,
            count=count,
            total_ms=total_ms,
            avg_ms=total_ms // count,
            max_ms=max_ms,
        )
        for node_id, (count, total_ms, max_ms) in totals.items()
    ]
    rows.sort(key=lambda row: row.total_ms, reverse=True)
    return tuple(rows)


def _latest_context_step(steps) -> Any | None:
    # Compact publishes its post-summary usage before the next gate exists.
    # Prefer whichever measurement is newest; never mistake compact's request
    # inputs for its resulting context. The second scan preserves the fallback
    # for old records and graphs without gate/llm or post-summary measurements.
    for step in reversed(steps):
        if step.output.post_summary_context is not None or step.node_id in {"gate", "llm"}:
            return step
    for step in reversed(steps):
        if step.inputs.estimated_tokens:
            return step
    return None


def _context_usage(step) -> ContextUsageSnapshot:
    if step is None:
        return ContextUsageSnapshot()
    if step.output.post_summary_context is not None:
        return step.output.post_summary_context
    return ContextUsageSnapshot.from_window(step.inputs)


def _latest_usage_step(steps) -> Any | None:
    # 只认 llm step:compact/summarize step 的 usage 可能是纠正重试两次请求的
    # 合计、inputs 不含临时压缩任务——与校准锚点同源过滤,否则 /stats 的
    # reported/estimate 配对会在 compact 刚跑完的窗口里并列两个不可比的数。
    for step in reversed(steps):
        if step.node_id != "llm":
            continue
        usage = step.usage
        if usage and usage.prompt_tokens:
            return step
    return None


def tool_call_names(message: LLMMessage) -> tuple[str, ...]:
    return tuple(call.name for call in message.tool_calls if call.name)
