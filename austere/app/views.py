"""View-model projections for REPL screens.

These dataclasses are the app-to-frontend contract for static slash-command
screens. They keep terminal renderers from reaching into live runtime,
memory, provider, or persistence objects.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from austere.core.context.memory_store import ItemKind, MemoryStore
from austere.core.persistence import RunCheckpointRecord
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.tools.journal import ToolInvocationRecord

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
    EventKind.TOOL_RESULT,
    EventKind.TOOL_INVOCATION_STARTED,
    EventKind.TOOL_INVOCATION_COMPLETED,
    EventKind.TOOL_INVOCATION_FAILED,
    EventKind.TOOL_INVOCATION_UNKNOWN,
    EventKind.NODE_FAILED,
}


@dataclass(frozen=True)
class MemoryItemView:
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
    items: tuple[MemoryItemView, ...]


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
class CheckpointRow:
    checkpoint_id: str
    created_at: float
    summary: str
    label: str


@dataclass(frozen=True)
class CheckpointsView:
    checkpoints: tuple[CheckpointRow, ...]


@dataclass(frozen=True)
class StatsView:
    run_id: str
    steps: int
    memory_items: int
    artifacts: int
    summaries: int
    total_tokens: int
    last_reported_prompt_tokens: int | None
    context_tokens: int
    compact_at_tokens: int
    context_overflow_tokens: int
    token_budget: int
    compact_threshold: float
    steps_by_node: dict[str, int] = field(default_factory=dict)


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
    status: str
    text: str
    provider: str = ""
    risk: str = ""
    status_detail: str = ""


@dataclass(frozen=True)
class ReplaySummary:
    text: str


ReplayEntry = ReplayUserPrompt | ReplayApprovedPlan | ReplayEvent | ReplayMessage | ReplayToolResult | ReplaySummary


@dataclass(frozen=True)
class ReplayView:
    entries: tuple[ReplayEntry, ...]
    event_backed: bool = False


def build_messages_view(memory: MemoryStore) -> MessagesView:
    rows: list[MemoryItemView] = []
    for index, item in enumerate(memory.items()):
        if item.kind == ItemKind.SUMMARY:
            rows.append(MemoryItemView(index=index, kind="summary", text=str(item.content)[:300]))
        elif item.kind == ItemKind.TOOL_RESULT:
            observation = item.content
            rows.append(
                MemoryItemView(
                    index=index,
                    kind="tool_result",
                    tool_name=observation.tool_name,
                    tool_status=observation.result.status,
                    text=(observation.result.text or "")[:200],
                )
            )
        elif item.kind == ItemKind.ARTIFACT:
            rows.append(
                MemoryItemView(
                    index=index,
                    kind="artifact",
                    artifact_summary=item.content.summary()[:200],
                )
            )
        elif item.kind == ItemKind.MESSAGE:
            message = item.content
            tool_names = _tool_call_names(message)
            rows.append(
                MemoryItemView(
                    index=index,
                    kind="message",
                    role=str(message.get("role", "")),
                    text=str(message.get("content") or "")[:300],
                    tool_names=tool_names,
                )
            )
    return MessagesView(items=tuple(rows))


def build_summary_view(memory: MemoryStore) -> SummaryView:
    latest = memory.latest_summary()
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


def build_runs_view(runtime: AgentRuntimeV2) -> RunsView:
    records = sorted(runtime.list_saved_run_records(), key=lambda record: record.updated_at, reverse=True)
    return _build_runs_view_from_records(records[:RECENT_RUNS_LIMIT], newest_first=False)


def build_resumable_runs_view(runtime: AgentRuntimeV2) -> RunsView:
    return _build_runs_view_from_records(
        runtime.list_resumable_run_records(limit=RECENT_RUNS_LIMIT),
        newest_first=True,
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


def _format_checkpoint_time(ts: float) -> str:
    if ts <= 0:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _build_runs_view_from_records(records, *, newest_first: bool) -> RunsView:
    rows: list[RunRow] = []
    recent_records = list(records[:RECENT_RUNS_LIMIT])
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


def build_stats_view(runtime: AgentRuntimeV2) -> StatsView:
    run = runtime.run
    steps = run.state.steps
    steps_by_node: dict[str, int] = {}
    for step in steps:
        steps_by_node[step.node_id] = steps_by_node.get(step.node_id, 0) + 1
    context_step = _latest_context_step(steps)
    context_tokens = context_step.inputs.estimated_tokens if context_step is not None else 0
    report = context_step.inputs.truncation_report if context_step is not None else None
    return StatsView(
        run_id=run.id,
        steps=len(steps),
        memory_items=len(runtime.memory),
        artifacts=len(run.artifacts.list()),
        summaries=sum(1 for _ in runtime.memory.items(kind=ItemKind.SUMMARY)),
        total_tokens=sum((step.usage.total_tokens if step.usage else 0) for step in steps),
        last_reported_prompt_tokens=_latest_reported_prompt_tokens(steps),
        context_tokens=context_tokens,
        compact_at_tokens=int(runtime.token_budget * runtime.compact_threshold),
        context_overflow_tokens=report.overflow_tokens if report is not None else 0,
        token_budget=runtime.token_budget,
        compact_threshold=runtime.compact_threshold,
        steps_by_node=steps_by_node,
    )


def _latest_context_step(steps) -> Any | None:
    for step in reversed(steps):
        if step.node_id in {"gate", "llm"}:
            return step
    for step in reversed(steps):
        if step.inputs.estimated_tokens:
            return step
    return None


def _latest_reported_prompt_tokens(steps) -> int | None:
    for step in reversed(steps):
        usage = step.usage
        if usage and usage.prompt_tokens:
            return usage.prompt_tokens
    return None


def build_replay_view(
    run_or_memory: Run | MemoryStore,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView:
    if isinstance(run_or_memory, Run):
        return _build_run_replay_view(run_or_memory, tool_records=tool_records)
    return _build_memory_replay_view(run_or_memory, tool_records=tool_records)


def _build_run_replay_view(
    run: Run,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView:
    if tool_records:
        return _build_memory_replay_view(run.memory, tool_records=tool_records)
    events = _events_for_replay(run)
    if not has_display_replay_events(events):
        return _build_memory_replay_view(run.memory)

    entries: list[tuple[float, int, ReplayEntry]] = []
    sequence = 0
    for event in events:
        entries.append((event.ts, sequence, ReplayEvent(event)))
        sequence += 1
    for item in run.memory.items():
        if item.kind == ItemKind.MESSAGE and item.content.get("role") == "user":
            entries.append((item.ts, sequence, _replay_user_entry(item.content, item.metadata)))
            sequence += 1

    sorted_entries = tuple(entry for _ts, _sequence, entry in sorted(entries, key=lambda item: (item[0], item[1])))
    return ReplayView(entries=sorted_entries, event_backed=True)


def _build_memory_replay_view(
    memory: MemoryStore,
    *,
    tool_records: Sequence[ToolInvocationRecord] | None = None,
) -> ReplayView:
    records_by_step_call, unique_records_by_call_id = _tool_record_indexes(tool_records or ())
    seen_record_ids: set[str] = set()
    entries: list[tuple[float, int, ReplayEntry]] = []
    sequence = 0
    for item in memory.items():
        if item.kind == ItemKind.MESSAGE:
            message = item.content
            role = str(message.get("role", ""))
            if role == "user" and item.metadata.get("plan_approved"):
                entries.append((item.ts, sequence, _replay_user_entry(message, item.metadata)))
            else:
                entries.append(
                    (
                        item.ts,
                        sequence,
                        ReplayMessage(
                            role=role,
                            text=str(message.get("content") or ""),
                            tool_names=_tool_call_names(message),
                        ),
                    )
                )
            sequence += 1
        elif item.kind == ItemKind.TOOL_RESULT:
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
                        status=observation.result.status,
                        text=observation.result.text or observation.result.error or "",
                        provider=record.provider if record is not None else "",
                        risk=record.risk.value if record is not None and record.risk is not None else "",
                        status_detail=record.status.value if record is not None else "",
                    ),
                )
            )
            sequence += 1
        elif item.kind == ItemKind.SUMMARY:
            entries.append((item.ts, sequence, ReplaySummary(text=str(item.content))))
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
    metadata: dict[str, Any],
    tool_call_id: str,
    records_by_step_call: dict[tuple[str, str], ToolInvocationRecord],
    unique_records_by_call_id: dict[str, ToolInvocationRecord],
) -> ToolInvocationRecord | None:
    step_id = str(metadata.get("step_id") or "")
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


def _tool_call_names(message: dict[str, Any]) -> tuple[str, ...]:
    names: list[str] = []
    for call in message.get("tool_calls") or []:
        name = call.get("function", {}).get("name", "")
        if name:
            names.append(str(name))
    return tuple(names)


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
        status=status,
        text=text,
        provider=record.provider,
        risk=record.risk.value if record.risk is not None else "",
        status_detail=record.status.value,
    )


def _tool_record_status_text(record: ToolInvocationRecord) -> str:
    if record.status.value == "unknown_after_crash":
        return "Tool may have executed, but Austere crashed before the result was persisted."
    return f"Tool invocation status: {record.status.value}."


def _record_replay_ts(record: ToolInvocationRecord) -> float:
    return record.finished_at or record.started_at or record.updated_at or record.created_at


def _replay_user_entry(message: dict[str, Any], metadata: dict[str, Any]) -> ReplayUserPrompt | ReplayApprovedPlan:
    text = str(message.get("content") or "")
    if metadata.get("plan_approved"):
        return ReplayApprovedPlan(text=_approved_plan_text(text, metadata))
    return ReplayUserPrompt(text)


def _approved_plan_text(text: str, metadata: dict[str, Any]) -> str:
    plan_text = metadata.get("approved_plan")
    if isinstance(plan_text, str) and plan_text:
        return plan_text
    marker = "The user approved this plan. Execute the task according to the approved plan:"
    if text.startswith(marker):
        return text[len(marker) :].strip()
    return text
