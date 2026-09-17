"""View-model projections for REPL screens.

These dataclasses are the app-to-frontend contract for static slash-command
screens. They keep terminal renderers from reaching into live runtime,
history, provider, or persistence objects.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from austere.app.attachments import user_prompt_text
from austere.core.context.eviction import EvictionRecord
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm.messages import LLMMessage, TextBlock, llm_message_text
from austere.core.persistence import RunCheckpoint, RunCheckpointRecord
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.rollback import RollbackPreview
from austere.core.runtime.run import Run
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus

if TYPE_CHECKING:
    from austere.app.runtime import AgentRuntimeV2

RECENT_RUNS_LIMIT = 5
RollbackScope = Literal["conversation", "all"]
_REPLAY_EVENT_KINDS = {
    EventKind.THINKING_DELTA,
    EventKind.TEXT_DELTA,
    EventKind.TOOL_CALL_STARTED,
    EventKind.TOOL_CALL_COMPLETED,
    EventKind.TOOL_DENIED,
    EventKind.APPROVAL_REQUIRED,
    EventKind.TOOL_INVOCATION_STARTED,
    EventKind.TOOL_INVOCATION_COMPLETED,
    EventKind.TOOL_INVOCATION_FAILED,
    EventKind.TOOL_INVOCATION_UNKNOWN,
    EventKind.NODE_FAILED,
}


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
    # ``outcome_cost_metadata`` 形状(model/steps/tool_calls/duration_ms/usage)。
    cost: dict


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


@dataclass(frozen=True)
class ReplayUserPrompt:
    text: str


@dataclass(frozen=True)
class ReplayApprovedPlan:
    text: str


@dataclass(frozen=True)
class ReplayEvent:
    event: Event


@dataclass(frozen=True)
class ReplayMessage:
    role: str
    text: str = ""
    tool_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReplayToolResult:
    tool_name: str
    arguments: dict[str, Any]
    display_arguments: dict[str, Any]
    status: str
    text: str
    provider: str = ""
    risk: str = ""
    status_detail: str = ""
    display_diff: str = ""
    # Tool-specific UI display payload (mirrors ToolResult.display_metadata),
    # e.g. exit_plan_mode's approved plan under "plan_document".
    display_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ReplaySummary:
    text: str


@dataclass(frozen=True)
class ReplayEviction:
    text: str


ReplayEntry = (
    ReplayUserPrompt
    | ReplayApprovedPlan
    | ReplayEvent
    | ReplayMessage
    | ReplayToolResult
    | ReplaySummary
    | ReplayEviction
)


@dataclass(frozen=True)
class ReplayView:
    entries: tuple[ReplayEntry, ...]
    event_backed: bool = False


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
        elif item.kind == HistoryItemKind.EVICTION:
            text = _eviction_view_text(item.content)
            if text:
                rows.append(HistoryItemView(index=index, kind="eviction", text=text))
        elif item.kind == HistoryItemKind.MESSAGE:
            message = item.content
            tool_names = _tool_call_names(message)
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


def _eviction_view_text(content: Any) -> str | None:
    record = EvictionRecord.from_content(content)
    if record is None:
        return None
    plural = "" if record.evicted_count == 1 else "s"
    return (
        f"context eviction: {record.evicted_count} stale tool result{plural} stubbed, "
        f"~{record.tokens_saved} tokens saved"
    )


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


# The two builders below are the ONLY frontend read path for live background
# work, and both must stay a pure peek: `running_task_rows` and
# `rows_for_display` are the registries' declared non-consuming entries.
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
    # Imported here, not at module scope: `factory` pulls the whole runtime
    # assembly (providers, MCP, settings) and views must stay cheap to import
    # for frontends that only want the dataclasses.
    from austere.app.factory import InMemoryRunStore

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
    inputs = context_step.inputs if context_step is not None else None
    report = inputs.truncation_report if inputs is not None else None
    ratio = report.calibration_ratio if report is not None else None
    overflow = report.overflow_tokens if report is not None else 0
    if inputs is None:
        context_tokens = 0
    elif inputs.calibrated_tokens is not None:
        # usage 锚定校准值(provider 口径)优先:与 compact_at_tokens 同口径,
        # gauge 的 100% 才真正对应触发线。本地原始值仍在 step 上。
        context_tokens = inputs.calibrated_tokens
    else:
        context_tokens = inputs.estimated_tokens
    return ContextStatusView(
        context_tokens=context_tokens,
        compact_at_tokens=int(runtime.token_budget * runtime.compact_threshold),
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
    context_report = context_step.inputs.truncation_report if context_step is not None else None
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
        calibration_ratio=context_report.calibration_ratio if context_report is not None else None,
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
    # The first loop is effectively O(1) on the react graph: every cycle
    # re-enters `gate`, so the hit is within a step or two of the tail. That
    # matters because the status row calls this on every repaint. The second
    # loop is the fallback for graphs with no gate/llm node at all (e.g. the
    # manual-compact graph) — keep it, but a new gate-less graph would turn
    # this into a full scan on the render path.
    for step in reversed(steps):
        if step.node_id in {"gate", "llm"}:
            return step
    for step in reversed(steps):
        if step.inputs.estimated_tokens:
            return step
    return None


def _latest_usage_step(steps) -> Any | None:
    # 只认 llm step:compact/summarize step 的 usage 可能是纠正重试两次请求的
    # 合计、inputs 又是 flat transcript——与校准锚点同源过滤,否则 /stats 的
    # reported/estimate 配对会在 compact 刚跑完的窗口里并列两个不可比的数。
    for step in reversed(steps):
        if step.node_id != "llm":
            continue
        usage = step.usage
        if usage and usage.prompt_tokens:
            return step
    return None


def build_replay_view(
    run_or_history: Run | HistoryStore,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView:
    if isinstance(run_or_history, Run):
        return _build_run_replay_view(run_or_history, tool_records=tool_records)
    return _build_history_replay_view(run_or_history, tool_records=tool_records)


def _drop_discarded_stream_deltas(events: list[Event]) -> list[Event]:
    """Drop stream deltas that a mid-stream retry discarded.

    The retry layer restarts the request from scratch after deltas were
    yielded; history keeps only the surviving attempt, but in-memory
    ``run.events`` still holds every attempt's deltas. Without this filter the
    live-process replay would concatenate discarded and final attempts, while
    a persisted-and-restored run (whose live-only deltas were stripped) shows
    only the final text. The mid-stream LLM_RETRYING event is the durable
    discard boundary (it survives persistence, unlike the deltas): per step,
    everything streamed before the LAST such event was discarded.
    """
    last_reset_index: dict[str, int] = {}
    for index, event in enumerate(events):
        if (
            event.kind == EventKind.LLM_RETRYING
            and event.step_id
            and event.payload.get("phase") == "mid_stream_after_delta"
        ):
            last_reset_index[event.step_id] = index
    if not last_reset_index:
        return events
    return [
        event
        for index, event in enumerate(events)
        if not (
            event.kind in (EventKind.TEXT_DELTA, EventKind.THINKING_DELTA)
            and event.step_id in last_reset_index
            and index < last_reset_index[event.step_id]
        )
    ]


def _build_run_replay_view(
    run: Run,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView:
    events = _drop_discarded_stream_deltas(_events_for_replay(run))
    if not has_display_replay_events(events):
        semantic_view = _build_semantic_event_replay_view(run, tool_records=tool_records)
        if semantic_view is not None:
            return semantic_view
        return _build_history_replay_view(run.history, tool_records=tool_records)

    entries: list[tuple[float, int, ReplayEntry]] = []
    sequence = 0
    text_delta_step_ids = {event.step_id for event in events if event.kind == EventKind.TEXT_DELTA and event.step_id}
    for event in events:
        entries.append((event.ts, sequence, ReplayEvent(event)))
        sequence += 1
    for item in run.history.items():
        if item.kind != HistoryItemKind.MESSAGE:
            continue
        if item.metadata.runtime_reminder:
            continue
        message = item.content
        if message.role == "user":
            entries.append((item.ts, sequence, _replay_user_entry(message, item.metadata)))
            sequence += 1
        elif message.role == "assistant":
            text = llm_message_text(message)
            step_id = item.metadata.step_id
            if text and (not step_id or step_id not in text_delta_step_ids):
                event = _synthetic_text_event(run, item.metadata, text, item.ts)
                entries.append((item.ts, sequence, ReplayEvent(event)))
                sequence += 1
    for record in tool_records or ():
        for event in _missing_tool_record_events(run, record, events):
            entries.append((event.ts, sequence, ReplayEvent(event)))
            sequence += 1

    sorted_entries = tuple(entry for _ts, _sequence, entry in sorted(entries, key=lambda item: (item[0], item[1])))
    return ReplayView(entries=sorted_entries, event_backed=True)


def _build_semantic_event_replay_view(
    run: Run,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView | None:
    records_by_step_call, unique_records_by_call_id = _tool_record_indexes(tool_records or ())
    seen_record_ids: set[str] = set()
    entries: list[tuple[float, int, ReplayEntry]] = []
    sequence = 0
    synthetic_events = 0

    for item in run.history.items():
        if item.kind == HistoryItemKind.MESSAGE:
            if item.metadata.runtime_reminder:
                continue
            message = item.content
            role = message.role
            if role == "user":
                entries.append((item.ts, sequence, _replay_user_entry(message, item.metadata)))
                sequence += 1
            elif role == "assistant":
                text = llm_message_text(message)
                if text:
                    event = _synthetic_text_event(run, item.metadata, text, item.ts)
                    entries.append((item.ts, sequence, ReplayEvent(event)))
                    sequence += 1
                    synthetic_events += 1
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            observation = item.content
            record = _matching_tool_record(
                item.metadata,
                observation.tool_call_id,
                records_by_step_call,
                unique_records_by_call_id,
            )
            if record is not None:
                seen_record_ids.add(record.invocation_id)
            for event in _synthetic_tool_events(run, item.metadata, observation, item.ts, record=record):
                entries.append((event.ts, sequence, ReplayEvent(event)))
                sequence += 1
                synthetic_events += 1
        elif item.kind == HistoryItemKind.SUMMARY:
            entries.append((item.ts, sequence, ReplaySummary(text=str(item.content))))
            sequence += 1
        elif item.kind == HistoryItemKind.EVICTION:
            text = _eviction_view_text(item.content)
            if text:
                entries.append((item.ts, sequence, ReplayEviction(text=text)))
                sequence += 1

    for record in tool_records or ():
        if record.invocation_id in seen_record_ids:
            continue
        for event in _synthetic_tool_record_events(run, record):
            entries.append((event.ts, sequence, ReplayEvent(event)))
            sequence += 1
            synthetic_events += 1

    # SQLite 恢复的 run 只剩 durable 事件，走不到 event-backed 分支；持久化的
    # turn 完成标记与后台任务退出通知在这里合并进语义回放。TURN_FINISHED 刻意
    # 不计入 synthetic_events：✓ 标记纯装饰，只剩它的 run 仍应回退到纯 history
    # 回放。BACKGROUND_TASK_NOTIFIED 是用户可见内容（气泡），自身即足以保住
    # 语义分支——否则整个 run 无 assistant/工具合成条目时（rollback 剪掉
    # journal 后后台进程幸存、退出通知注入后又在输出前中止的角落）气泡会随
    # 回退被丢弃。后台通知不看 step_id——工具批次通道发射的是 step-scoped
    # 事件（restore_run 已把 step 事件并回 run.events），begin_turn/
    # begin_wake_turn 通道是 run scope。
    display_markers = 0
    for event in _events_for_replay(run):
        if event.kind is EventKind.TURN_FINISHED and not event.step_id:
            entries.append((event.ts, sequence, ReplayEvent(event)))
            sequence += 1
        elif event.kind in (
            EventKind.BACKGROUND_TASK_NOTIFIED,
            EventKind.SUBAGENT_TASK_NOTIFIED,
            EventKind.BACKGROUND_TASK_KILLED,
        ):
            entries.append((event.ts, sequence, ReplayEvent(event)))
            sequence += 1
            display_markers += 1

    if synthetic_events == 0 and display_markers == 0:
        return None
    sorted_entries = tuple(entry for _ts, _sequence, entry in sorted(entries, key=lambda item: (item[0], item[1])))
    return ReplayView(entries=sorted_entries, event_backed=True)


def _build_history_replay_view(
    history: HistoryStore,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView:
    records_by_step_call, unique_records_by_call_id = _tool_record_indexes(tool_records or ())
    seen_record_ids: set[str] = set()
    entries: list[tuple[float, int, ReplayEntry]] = []
    sequence = 0
    for item in history.items():
        if item.kind == HistoryItemKind.MESSAGE:
            if item.metadata.runtime_reminder:
                continue
            message = item.content
            role = message.role
            if role == "user" and item.metadata.plan_approved:
                entries.append((item.ts, sequence, _replay_user_entry(message, item.metadata)))
            else:
                entries.append(
                    (
                        item.ts,
                        sequence,
                        ReplayMessage(
                            role=role,
                            text=llm_message_text(message),
                            tool_names=_tool_call_names(message),
                        ),
                    )
                )
            sequence += 1
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            observation = item.content
            record = _matching_tool_record(
                item.metadata,
                observation.tool_call_id,
                records_by_step_call,
                unique_records_by_call_id,
            )
            if record is not None:
                seen_record_ids.add(record.invocation_id)
            entries.append(
                (
                    item.ts,
                    sequence,
                    ReplayToolResult(
                        tool_name=observation.tool_name,
                        arguments=dict(observation.arguments),
                        display_arguments=_display_arguments_from_result(
                            dict(observation.arguments),
                            observation.result,
                        ),
                        status=observation.result.status,
                        text=observation.result.text or observation.result.error or "",
                        provider=record.provider if record is not None else "",
                        risk=record.risk.value if record is not None and record.risk is not None else "",
                        status_detail=record.status.value if record is not None else "",
                        display_diff=observation.result.display_diff,
                        display_metadata=dict(observation.result.display_metadata),
                    ),
                )
            )
            sequence += 1
        elif item.kind == HistoryItemKind.SUMMARY:
            entries.append((item.ts, sequence, ReplaySummary(text=str(item.content))))
            sequence += 1
        elif item.kind == HistoryItemKind.EVICTION:
            text = _eviction_view_text(item.content)
            if text:
                entries.append((item.ts, sequence, ReplayEviction(text=text)))
                sequence += 1
    for record in tool_records or ():
        if record.invocation_id in seen_record_ids:
            continue
        entries.append((_record_replay_ts(record), sequence, _replay_tool_entry_from_record(record)))
        sequence += 1
    sorted_entries = tuple(entry for _ts, _sequence, entry in sorted(entries, key=lambda item: (item[0], item[1])))
    return ReplayView(entries=sorted_entries, event_backed=False)


def has_display_replay_events(events: Sequence[Event]) -> bool:
    return any(event.kind in _REPLAY_EVENT_KINDS for event in events)


def _tool_record_indexes(
    records: Sequence[ToolInvocationRecord],
) -> tuple[dict[tuple[str, str], ToolInvocationRecord], dict[str, ToolInvocationRecord]]:
    records_by_step_call: dict[tuple[str, str], ToolInvocationRecord] = {}
    records_by_call_id: dict[str, list[ToolInvocationRecord]] = {}
    for record in records:
        records_by_step_call[(record.step_id, record.tool_call_id)] = record
        records_by_call_id.setdefault(record.tool_call_id, []).append(record)
    unique_records_by_call_id = {
        call_id: matches[0] for call_id, matches in records_by_call_id.items() if len(matches) == 1
    }
    return records_by_step_call, unique_records_by_call_id


def _matching_tool_record(
    metadata: HistoryMetadata,
    tool_call_id: str,
    records_by_step_call: dict[tuple[str, str], ToolInvocationRecord],
    unique_records_by_call_id: dict[str, ToolInvocationRecord],
) -> ToolInvocationRecord | None:
    step_id = metadata.step_id
    if step_id:
        return records_by_step_call.get((step_id, tool_call_id))
    return unique_records_by_call_id.get(tool_call_id)


def _events_for_replay(run: Run) -> list[Event]:
    if run.events:
        return list(run.events)
    events: list[Event] = []
    for step in run.state.steps:
        events.extend(step.events)
    return events


def _missing_tool_record_events(run: Run, record: ToolInvocationRecord, events: Sequence[Event]) -> list[Event]:
    if record.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH:
        if _record_has_event_kind(record, events, EventKind.TOOL_INVOCATION_UNKNOWN):
            return []
        return [_synthetic_unknown_tool_event(run, record)]
    if record.result is None:
        return []

    synthetic_events = _synthetic_tool_record_events(run, record)
    if not synthetic_events:
        return []

    terminal = synthetic_events[-1]
    if _record_has_terminal_event(record, events):
        return []
    if _record_has_event_kind(record, events, EventKind.TOOL_CALL_STARTED):
        return [terminal]
    return synthetic_events


def _record_has_event_kind(record: ToolInvocationRecord, events: Sequence[Event], kind: EventKind) -> bool:
    return any(event.kind == kind and _event_matches_record_identity(event, record) for event in events)


def _record_has_terminal_event(record: ToolInvocationRecord, events: Sequence[Event]) -> bool:
    return any(_event_covers_tool_record(event, record) for event in events)


def _event_covers_tool_record(event: Event, record: ToolInvocationRecord) -> bool:
    if event.kind == EventKind.TOOL_INVOCATION_UNKNOWN:
        return _event_matches_record_identity(event, record)
    denied_statuses = {ToolInvocationStatus.DENIED, ToolInvocationStatus.CANCELED}
    if event.kind == EventKind.TOOL_DENIED and record.status in denied_statuses:
        return _event_matches_record_identity(event, record)
    if event.kind != EventKind.TOOL_CALL_COMPLETED:
        return False
    if record.status == ToolInvocationStatus.COMPLETED:
        return _event_matches_record_identity(event, record)
    if record.status == ToolInvocationStatus.FAILED:
        status = str(event.payload.get("status") or "")
        return status != "ok" and _event_matches_record_identity(event, record)
    return False


def _event_matches_record_identity(event: Event, record: ToolInvocationRecord) -> bool:
    payload = event.payload
    event_call_id = str(payload.get("tool_call_id") or "")
    if event_call_id:
        return event_call_id == record.tool_call_id
    if event.step_id and event.step_id != record.step_id:
        return False
    if event.node_id and event.node_id != record.node_id:
        return False
    if str(payload.get("name") or "") != record.tool_name:
        return False
    arguments = payload.get("arguments")
    return not isinstance(arguments, dict) or arguments == record.arguments


def _tool_call_names(message: LLMMessage) -> tuple[str, ...]:
    return tuple(call.name for call in message.tool_calls if call.name)


def _synthetic_text_event(run: Run, metadata: HistoryMetadata, text: str, ts: float) -> Event:
    return Event(
        run_id=metadata.run_id or run.id,
        step_id=metadata.step_id,
        node_id=metadata.node_id or "llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": text},
        ts=ts,
    )


def _synthetic_tool_events(
    run: Run,
    metadata: HistoryMetadata,
    observation: Any,
    ts: float,
    *,
    record: ToolInvocationRecord | None = None,
) -> list[Event]:
    if record is not None and record.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH:
        return [_synthetic_unknown_tool_event(run, record)]

    result = observation.result
    arguments = dict(observation.arguments)
    display_arguments = _display_arguments_from_result(arguments, result)
    started = Event(
        run_id=metadata.run_id or run.id,
        step_id=metadata.step_id or (record.step_id if record is not None else ""),
        node_id=metadata.node_id or (record.node_id if record is not None else "tools"),
        kind=EventKind.TOOL_CALL_STARTED,
        payload={
            "name": observation.tool_name,
            "arguments": arguments,
            "display_arguments": display_arguments,
        },
        ts=ts,
    )
    terminal_kind = EventKind.TOOL_DENIED if result.status == "denied" else EventKind.TOOL_CALL_COMPLETED
    terminal = Event(
        run_id=started.run_id,
        step_id=started.step_id,
        node_id=started.node_id,
        kind=terminal_kind,
        payload={
            "name": observation.tool_name,
            "arguments": arguments,
            "status": result.status,
            "text": result.text or result.error or "",
            "error": result.error,
            "exit_code": result.exit_code,
            "duration_ms": result.duration_ms,
            "display_arguments": display_arguments,
            **_tool_result_payload(result),
        },
        ts=ts,
    )
    return [started, terminal]


def _synthetic_tool_record_events(run: Run, record: ToolInvocationRecord) -> list[Event]:
    if record.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH:
        return [_synthetic_unknown_tool_event(run, record)]
    if record.result is None:
        return []

    ts = _record_replay_ts(record)
    display_arguments = _display_arguments_from_result(dict(record.arguments), record.result)
    started = Event(
        run_id=record.run_id or run.id,
        step_id=record.step_id,
        node_id=record.node_id or "tools",
        kind=EventKind.TOOL_CALL_STARTED,
        payload={
            "name": record.tool_name,
            "arguments": dict(record.arguments),
            "display_arguments": display_arguments,
        },
        ts=record.started_at or record.created_at or ts,
    )
    terminal_kind = EventKind.TOOL_DENIED if record.result.status == "denied" else EventKind.TOOL_CALL_COMPLETED
    terminal = Event(
        run_id=started.run_id,
        step_id=started.step_id,
        node_id=started.node_id,
        kind=terminal_kind,
        payload={
            "name": record.tool_name,
            "arguments": dict(record.arguments),
            "status": record.result.status,
            "text": record.result.text or record.result.error or "",
            "error": record.result.error,
            "exit_code": record.result.exit_code,
            "duration_ms": record.result.duration_ms,
            "display_arguments": display_arguments,
            **_tool_result_payload(record.result),
        },
        ts=ts,
    )
    return [started, terminal]


def _display_arguments_from_result(arguments: dict[str, Any], result) -> dict[str, Any]:
    display_arguments = dict(arguments)
    if result is None:
        return display_arguments
    persisted = getattr(getattr(result, "output", None), "persisted", None)
    if persisted is None:
        return display_arguments
    full_output_path = persisted.path
    full_output_uri = persisted.uri
    if not isinstance(full_output_path, str) or not isinstance(full_output_uri, str):
        return display_arguments
    for key in ("file_path", "path"):
        if display_arguments.get(key) == full_output_path:
            display_arguments[key] = full_output_uri
    return display_arguments


def _tool_result_payload(result) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    output = getattr(result, "output", None)
    if output is not None and (output.context_truncated or output.persisted is not None or output.background_status):
        output_payload: dict[str, Any] = {
            "background_status": output.background_status,
            "source_truncated": output.source_truncated,
            "context_truncated": output.context_truncated,
            "visible_output_chars": output.visible_output_chars,
            "persist_error": output.persist_error,
        }
        if output.persisted is not None:
            output_payload["persisted"] = {
                "path": output.persisted.path,
                "uri": output.persisted.uri,
                "chars": output.persisted.chars,
                "sha256": output.persisted.sha256,
            }
        if output.truncation is not None:
            output_payload["truncation"] = {
                "line": output.truncation.line,
                "column": output.truncation.column,
                "continue_read_offset": output.truncation.continue_read_offset,
            }
        payload["output"] = {key: value for key, value in output_payload.items() if value is not None and value != ""}
    filesystem_effect = getattr(result, "filesystem_effect", None)
    if filesystem_effect is not None:
        payload["filesystem_effect"] = {
            "kind": filesystem_effect.kind.value,
            "path": filesystem_effect.path,
            "reason": filesystem_effect.reason,
        }
    termination = getattr(result, "termination", None)
    if termination is not None:
        payload["termination"] = {
            "kind": termination.kind.value,
            "reason": termination.reason,
            "canceled_by": termination.canceled_by,
        }
    provider_metadata = getattr(result, "provider_metadata", None)
    if provider_metadata:
        payload["provider_metadata"] = provider_metadata
    display_metadata = getattr(result, "display_metadata", None)
    if display_metadata:
        payload["display_metadata"] = display_metadata
    display_diff = getattr(result, "display_diff", "")
    if display_diff:
        # Mirror the live completed event so synthetic replay events (events
        # missing) render the same diff as event-backed replay.
        payload["display_diff"] = display_diff
    return payload


def _synthetic_unknown_tool_event(run: Run, record: ToolInvocationRecord) -> Event:
    return Event(
        run_id=record.run_id or run.id,
        step_id=record.step_id,
        node_id=record.node_id or "tools",
        kind=EventKind.TOOL_INVOCATION_UNKNOWN,
        payload={
            "name": record.tool_name,
            "arguments": dict(record.arguments),
            "risk": record.risk.value if record.risk is not None else "",
            "reason": _tool_record_status_text(record),
        },
        ts=_record_replay_ts(record),
    )


def _replay_tool_entry_from_record(record: ToolInvocationRecord) -> ReplayToolResult:
    result = record.result
    if result is not None:
        status = result.status
        text = result.text or result.error or ""
    else:
        status = record.status.value
        text = _tool_record_status_text(record)
    return ReplayToolResult(
        tool_name=record.tool_name,
        arguments=dict(record.arguments),
        display_arguments=_display_arguments_from_result(dict(record.arguments), result),
        status=status,
        text=text,
        provider=record.provider,
        risk=record.risk.value if record.risk is not None else "",
        status_detail=record.status.value,
        display_diff=result.display_diff if result is not None else "",
        display_metadata=dict(result.display_metadata) if result is not None else {},
    )


def _tool_record_status_text(record: ToolInvocationRecord) -> str:
    if record.status.value == "unknown_after_crash":
        return "Tool may have executed, but Austere crashed before the result was persisted."
    return f"Tool invocation status: {record.status.value}."


def _record_replay_ts(record: ToolInvocationRecord) -> float:
    return record.finished_at or record.started_at or record.updated_at or record.created_at


def _replay_user_entry(message: LLMMessage, metadata: HistoryMetadata) -> ReplayUserPrompt | ReplayApprovedPlan:
    text = llm_message_text(message)
    if metadata.plan_approved:
        return ReplayApprovedPlan(text=_approved_plan_text(text, metadata))
    return ReplayUserPrompt(text)


def _approved_plan_text(text: str, metadata: HistoryMetadata) -> str:
    plan_text = metadata.approved_plan
    if plan_text:
        return plan_text
    marker = "The user approved this plan. Execute the task according to the approved plan:"
    if text.startswith(marker):
        return text[len(marker) :].strip()
    return text
