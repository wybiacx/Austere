from __future__ import annotations

import base64
import logging
import time
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal

from austere.core.artifacts import (
    CONTENT_EXEMPT_ARTIFACT_SOURCES,
    Artifact,
    ArtifactRef,
    InMemoryArtifactStore,
)
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryItem, HistoryItemKind, HistoryStore
from austere.core.context.window import ContextUsageSnapshot, ContextWindow, TruncationReport
from austere.core.llm.messages import (
    ContentBlock,
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolResult,
    LLMToolSchema,
    ReasoningContent,
    TextBlock,
)
from austere.core.orchestration.metadata import GraphMetadata, require_graph_metadata
from austere.core.persistence.errors import SnapshotVersionError

if TYPE_CHECKING:
    # 运行时导入推迟到 _decode_instruction_bundle 调用点，预防性解耦：
    # persistence 包初始化期间的 instructions 运行时边会经
    # resources→plan_file→store 绕回 codec 自身（潜在回边；当前不炸的
    # 前提与不变式见 snapshot.py 的同类注释）。
    from austere.core.instructions import InstructionBundle
from austere.core.persistence.snapshot import (
    SNAPSHOT_SCHEMA_VERSION,
    RunSnapshot,
    SnapshotGraph,
)
from austere.core.prompts.model import PromptLayer
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.interrupts import TRANSIENT_STATE_KEYS
from austere.core.runtime.run import Run, RunState
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation, ToolRecovery
from austere.core.tools.contracts.result import (
    FilesystemEffect,
    FilesystemEffectKind,
    OutputTruncation,
    PersistedToolOutput,
    ToolResult,
    ToolResultOutput,
    ToolTermination,
    ToolTerminationKind,
)

_ENCODING_KEY = "__austere.core_persistence_encoding__"

_LOG = logging.getLogger(__name__)

_LIVE_ONLY_EVENT_KINDS = {
    EventKind.TEXT_DELTA,
    EventKind.THINKING_DELTA,
    EventKind.TOOL_OUTPUT_DELTA,
    # Defensive: the registry's progress listener never appends these to
    # run.events in the first place (SUBAGENT_TASK_NOTIFIED, by contrast,
    # is durable and replayed).
    EventKind.SUBAGENT_PROGRESS,
}


def snapshot_run(
    run: Run,
    *,
    graph_name: str = "",
    graph_version: int = 1,
    graph_metadata: GraphMetadata | None = None,
    runtime_instructions: InstructionBundle | None = None,
    created_at: float | None = None,
    updated_at: float | None = None,
) -> RunSnapshot:
    """Convert a live Run into a versioned, JSON-serializable snapshot."""
    now = time.time()
    metadata = require_graph_metadata(graph_metadata, owner="snapshot_run graph_metadata")
    # Step-scoped events are persisted inside each Step. Persist only
    # graph-level events (those not attached to a step, e.g. RUN_COMPLETED/RUN_PAUSED)
    # at the top level — otherwise every event would be serialized twice and
    # the snapshot would grow linearly with two events per emit.
    run_events = getattr(run, "events", None) or []
    graph_events = _snapshot_events(event for event in run_events if not event.step_id)
    return RunSnapshot(
        schema_version=SNAPSHOT_SCHEMA_VERSION,
        run_id=run.id,
        graph=SnapshotGraph(
            name=graph_name,
            version=graph_version,
            metadata=metadata,
        ),
        created_at=created_at if created_at is not None else now,
        updated_at=updated_at if updated_at is not None else now,
        state=_encode_run_state(run.state),
        history=[_encode_history_item(item) for item in run.history.items()],
        artifacts=[_encode_artifact(artifact, include_exempt_content=True) for artifact in run.artifacts.list()],
        steps=[_encode_step(step) for step in run.state.steps],
        events=[_encode_event(event) for event in graph_events],
        runtime_instructions=runtime_instructions,
    )


def restore_run(snapshot: RunSnapshot | dict[str, Any]) -> Run:
    """Restore a Run from a snapshot dict or RunSnapshot."""
    if isinstance(snapshot, dict):
        snapshot = snapshot_from_dict(snapshot)
    if snapshot.schema_version != SNAPSHOT_SCHEMA_VERSION:
        raise SnapshotVersionError(f"unsupported snapshot schema version: {snapshot.schema_version}")

    history = HistoryStore()
    for item_data in snapshot.history:
        history.append(_decode_history_item(item_data))

    artifacts = InMemoryArtifactStore()
    for artifact_data in snapshot.artifacts:
        artifacts.put(_decode_artifact(artifact_data))

    state = _decode_run_state(snapshot.state)
    state.steps = [_decode_step(step_data) for step_data in snapshot.steps]
    run = Run(id=snapshot.run_id, history=history, state=state, artifacts=artifacts)
    if hasattr(run, "events"):
        top_level = [event for event_data in snapshot.events if (event := _decode_event(event_data)) is not None]
        # Legacy snapshots stored every event at the top level. Detect that
        # via the presence of step-scoped events in the top-level list and
        # treat it as authoritative; new snapshots only carry graph-level
        # events here and we reconstruct the rest from step.events.
        if any(event.step_id for event in top_level):
            run.events = top_level
        else:
            run.events = _events_from_steps(state.steps) + top_level
    return run


def snapshot_to_dict(snapshot: RunSnapshot) -> dict[str, Any]:
    data = {
        "schema_version": snapshot.schema_version,
        "run_id": snapshot.run_id,
        "graph": {
            "name": snapshot.graph.name,
            "version": snapshot.graph.version,
            "metadata": snapshot.graph.metadata.to_dict(),
        },
        "created_at": snapshot.created_at,
        "updated_at": snapshot.updated_at,
        "state": snapshot.state,
        "history": snapshot.history,
        "artifacts": snapshot.artifacts,
        "steps": snapshot.steps,
        "events": snapshot.events,
    }
    if snapshot.runtime_instructions is not None:
        data["runtime_instructions"] = _encode_instruction_bundle(snapshot.runtime_instructions)
    return data


def snapshot_from_dict(data: dict[str, Any]) -> RunSnapshot:
    schema_version = int(data.get("schema_version", 0))
    if schema_version != SNAPSHOT_SCHEMA_VERSION:
        raise SnapshotVersionError(f"unsupported snapshot schema version: {schema_version}")
    graph_data = data.get("graph") or {}
    return RunSnapshot(
        schema_version=schema_version,
        run_id=str(data["run_id"]),
        graph=SnapshotGraph(
            name=str(graph_data.get("name", "")),
            version=int(graph_data.get("version", 1)),
            metadata=GraphMetadata.from_dict(graph_data.get("metadata") or {}),
        ),
        created_at=float(data.get("created_at", 0.0)),
        updated_at=float(data.get("updated_at", 0.0)),
        state=dict(data.get("state") or {}),
        history=list(data.get("history") or []),
        artifacts=list(data.get("artifacts") or []),
        steps=list(data.get("steps") or []),
        events=list(data.get("events") or []),
        runtime_instructions=_decode_instruction_bundle(data["runtime_instructions"])
        if "runtime_instructions" in data
        else None,
    )


def _encode_instruction_bundle(bundle: InstructionBundle) -> dict[str, Any]:
    return {
        "layers": [
            {
                "name": layer.name,
                "role": layer.role,
                "content": layer.content,
                "priority": layer.priority,
                "source": layer.source,
                "tags": sorted(layer.tags),
            }
            for layer in bundle.layers
        ],
        "metadata": _encode_instruction_metadata(dict(bundle.metadata)),
    }


def _decode_instruction_bundle(data: Any) -> InstructionBundle:
    from austere.core.instructions import InstructionBundle

    if not isinstance(data, dict):
        raise SnapshotVersionError("runtime_instructions must be an object")
    if "layers" not in data:
        raise SnapshotVersionError("runtime_instructions.layers is required")
    raw_layers = data.get("layers", [])
    if not isinstance(raw_layers, list):
        raise SnapshotVersionError("runtime_instructions.layers must be a list")
    layers = tuple(_decode_prompt_layer(layer) for layer in raw_layers)
    metadata = data.get("metadata", {})
    if not isinstance(metadata, dict):
        raise SnapshotVersionError("runtime_instructions.metadata must be an object")
    return InstructionBundle(layers=layers, metadata=metadata)


def _encode_instruction_metadata(value: Any, *, path: str = "runtime_instructions.metadata") -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [_encode_instruction_metadata(item, path=f"{path}[]") for item in value]
    if isinstance(value, dict):
        encoded: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise SnapshotVersionError(f"{path} keys must be strings")
            encoded[key] = _encode_instruction_metadata(item, path=f"{path}.{key}")
        return encoded
    raise SnapshotVersionError(f"{path} contains non-JSON value: {type(value).__name__}")


def _decode_prompt_layer(data: Any) -> PromptLayer:
    if not isinstance(data, dict):
        raise SnapshotVersionError("runtime_instructions.layers[] must be an object")
    name = data.get("name")
    role = data.get("role")
    content = data.get("content")
    source = data.get("source", "")
    priority = data.get("priority", 0)
    tags = data.get("tags", [])
    if not isinstance(name, str):
        raise SnapshotVersionError("runtime_instructions layer name must be a string")
    if role not in {"system", "user"}:
        raise SnapshotVersionError("runtime_instructions layer role must be 'system' or 'user'")
    if not isinstance(content, str):
        raise SnapshotVersionError("runtime_instructions layer content must be a string")
    if not isinstance(source, str):
        raise SnapshotVersionError("runtime_instructions layer source must be a string")
    if not isinstance(priority, int):
        raise SnapshotVersionError("runtime_instructions layer priority must be an int")
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise SnapshotVersionError("runtime_instructions layer tags must be a list[str]")
    return PromptLayer(
        name=name,
        role=role,
        content=content,
        priority=priority,
        source=source,
        tags=frozenset(tags),
    )


def _events_from_steps(steps: list[Step]) -> list[Event]:
    events: list[Event] = []
    for step in steps:
        events.extend(step.events)
    return events


def _encode_run_state(state: RunState) -> dict[str, Any]:
    # Transient interrupt signals (e.g. USER_STOP_REQUESTED) live only in-process
    # for the duration of a turn; never persist them, or a resumed run could act
    # on a stop it never saw.
    persisted_data = {key: value for key, value in state.data.items() if key not in TRANSIENT_STATE_KEYS}
    return {
        "iteration": state.iteration,
        "current_node": state.current_node,
        "done": state.done,
        "pending_tool_calls": [_encode_tool_call(call) for call in state.pending_tool_calls],
        "data": _encode_value(persisted_data),
    }


def _decode_run_state(data: dict[str, Any]) -> RunState:
    return RunState(
        iteration=int(data.get("iteration", 0)),
        current_node=data.get("current_node"),
        done=bool(data.get("done", False)),
        pending_tool_calls=[_decode_tool_call(call_data) for call_data in data.get("pending_tool_calls", [])],
        data=_decode_value(data.get("data", {})) or {},
    )


def _encode_history_item(item: HistoryItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "kind": item.kind.value,
        "content": _encode_history_content(item.kind, item.content),
        "metadata": _encode_value(item.metadata.to_dict()),
        "ts": item.ts,
    }


def _decode_history_item(data: dict[str, Any]) -> HistoryItem:
    kind = HistoryItemKind(data["kind"])
    return HistoryItem(
        id=str(data["id"]),
        kind=kind,
        content=_decode_history_content(kind, data.get("content")),
        metadata=HistoryMetadata.from_dict(_decode_value(data.get("metadata", {})) or {}),
        ts=float(data.get("ts", 0.0)),
    )


def _encode_history_content(kind: HistoryItemKind, content: Any) -> Any:
    if kind == HistoryItemKind.MESSAGE:
        if isinstance(content, LLMMessage):
            return _encode_llm_message(content)
        raise SnapshotVersionError(f"unsupported message history content: {type(content).__name__}")
    if kind == HistoryItemKind.TOOL_RESULT:
        return _encode_tool_observation(content)
    if kind == HistoryItemKind.ARTIFACT:
        return _encode_artifact_ref(content)
    return _encode_value(content)


def _decode_history_content(kind: HistoryItemKind, content: Any) -> Any:
    if kind == HistoryItemKind.MESSAGE:
        if not isinstance(content, dict) or "tool_calls" not in content or not isinstance(content.get("content"), list):
            raise SnapshotVersionError("unsupported message history schema: expected LLMMessage")
        return _decode_llm_message(content)
    if kind == HistoryItemKind.TOOL_RESULT:
        return _decode_tool_observation(content)
    if kind == HistoryItemKind.ARTIFACT:
        return _decode_artifact_ref(content)
    return _decode_value(content)


StepInputMode = Literal["full", "metadata"]


def _encode_step(step: Step, *, input_mode: StepInputMode = "full") -> dict[str, Any]:
    return {
        "id": step.id,
        "node_id": step.node_id,
        "inputs": _encode_context_window(step.inputs, input_mode=input_mode),
        "output": _encode_step_output(step.output),
        "usage": _encode_usage(step.usage),
        "duration_ms": step.duration_ms,
        "events": [_encode_event(event) for event in _snapshot_events(step.events)],
    }


def _snapshot_events(events) -> list[Event]:
    return [event for event in events if event.kind not in _LIVE_ONLY_EVENT_KINDS]


def _decode_step(data: dict[str, Any]) -> Step:
    return Step(
        id=str(data["id"]),
        node_id=str(data["node_id"]),
        inputs=_decode_context_window(data.get("inputs", {})),
        output=_decode_step_output(data.get("output", {})),
        usage=_decode_usage(data.get("usage", {})),
        duration_ms=int(data.get("duration_ms", 0)),
        events=[event for event_data in data.get("events", []) if (event := _decode_event(event_data)) is not None],
    )


def _encode_step_output(output: StepOutput) -> dict[str, Any]:
    data = {
        "reasoning": output.reasoning,
        "text": output.text,
        "error": output.error,
        "reasoning_details": _encode_value(output.reasoning_details),
        "tool_calls": [_encode_tool_call(call) for call in output.tool_calls],
        "tool_observations": [_encode_tool_observation(observation) for observation in output.tool_observations],
        "outcome": output.outcome,
    }
    if output.post_summary_context is not None:
        context = output.post_summary_context
        data["post_summary_context"] = {
            "estimated_tokens": context.estimated_tokens,
            "calibrated_tokens": context.calibrated_tokens,
            "overflow_tokens": context.overflow_tokens,
            "calibration_ratio": context.calibration_ratio,
            "estimator_version": context.estimator_version,
            "model_source": context.model_source,
        }
    return data


def _decode_step_output(data: dict[str, Any]) -> StepOutput:
    context = data.get("post_summary_context")
    return StepOutput(
        reasoning=str(data.get("reasoning", "")),
        text=str(data.get("text", "")),
        error=data.get("error"),
        reasoning_details=_decode_value(data.get("reasoning_details")),
        tool_calls=[_decode_tool_call(call_data) for call_data in data.get("tool_calls", [])],
        tool_observations=[
            _decode_tool_observation(observation_data) for observation_data in data.get("tool_observations", [])
        ],
        outcome=str(data.get("outcome", "")),
        post_summary_context=(
            ContextUsageSnapshot(
                estimated_tokens=int(context.get("estimated_tokens", 0)),
                calibrated_tokens=context.get("calibrated_tokens"),
                overflow_tokens=int(context.get("overflow_tokens", 0)),
                calibration_ratio=context.get("calibration_ratio"),
                estimator_version=int(context.get("estimator_version", 0)),
                model_source=str(context.get("model_source", "")),
            )
            if context is not None
            else None
        ),
    )


def _encode_usage(usage: Usage) -> dict[str, Any]:
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "total_tokens": usage.total_tokens,
        "cache_hit_tokens": usage.cache_hit_tokens,
        "cache_miss_tokens": usage.cache_miss_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
    }


def _decode_usage(data: dict[str, Any]) -> Usage:
    return Usage.from_dict(data)


def _encode_event(event: Event) -> dict[str, Any]:
    return {
        "run_id": event.run_id,
        "step_id": event.step_id,
        "node_id": event.node_id,
        "kind": event.kind.value,
        "payload": _encode_value(event.payload),
        "ts": event.ts,
    }


def _decode_event(data: dict[str, Any]) -> Event | None:
    # 未来新增的 EventKind 会让旧版本解码失败；未知/缺失/脏的种类降级为
    # 跳过该事件，而不是让整个 run 不可加载（缺失 kind → EventKind(None)
    # 是 ValueError，不可哈希的脏值是 TypeError）。
    try:
        kind = EventKind(data.get("kind"))
    except (ValueError, TypeError):
        _LOG.warning(
            "skipping event with unknown kind %r (run %s) — likely written by a newer version",
            data.get("kind"),
            data.get("run_id", ""),
        )
        return None
    return Event(
        run_id=str(data.get("run_id", "")),
        step_id=str(data.get("step_id", "")),
        node_id=str(data.get("node_id", "")),
        kind=kind,
        payload=_decode_value(data.get("payload", {})) or {},
        ts=float(data.get("ts", 0.0)),
    )


def _encode_context_window(window: ContextWindow, *, input_mode: StepInputMode = "full") -> dict[str, Any]:
    if input_mode == "metadata":
        return {
            "llm_messages": [],
            "llm_tools": None,
            "estimated_tokens": window.estimated_tokens,
            "estimator_version": window.estimator_version,
            "model_source": window.model_source,
            "calibrated_tokens": window.calibrated_tokens,
            "truncation_report": (
                _encode_truncation_report(window.truncation_report) if window.truncation_report else None
            ),
        }
    return {
        "llm_messages": [_encode_llm_message(message) for message in window.llm_messages],
        "llm_tools": (
            [_encode_llm_tool_schema(tool) for tool in window.llm_tools] if window.llm_tools is not None else None
        ),
        "estimated_tokens": window.estimated_tokens,
        "estimator_version": window.estimator_version,
        "model_source": window.model_source,
        "calibrated_tokens": window.calibrated_tokens,
        "truncation_report": (
            _encode_truncation_report(window.truncation_report) if window.truncation_report else None
        ),
    }


def _decode_context_window(data: dict[str, Any]) -> ContextWindow:
    if not data:
        return ContextWindow()
    if data.get("messages") or data.get("tools") or "llm_messages" not in data:
        raise SnapshotVersionError("unsupported context window schema: expected llm_messages/llm_tools")
    report_data = data.get("truncation_report")
    calibrated = data.get("calibrated_tokens")
    return ContextWindow(
        llm_messages=[_decode_llm_message(message_data) for message_data in data.get("llm_messages", [])],
        llm_tools=(
            [_decode_llm_tool_schema(tool_data) for tool_data in data.get("llm_tools", [])]
            if data.get("llm_tools") is not None
            else None
        ),
        estimated_tokens=int(data.get("estimated_tokens", 0)),
        # 旧快照没有这两个键 → 0 / None:旧口径估算永不成锚。
        estimator_version=int(data.get("estimator_version", 0)),
        model_source=str(data.get("model_source") or ""),
        calibrated_tokens=int(calibrated) if calibrated is not None else None,
        truncation_report=(_decode_truncation_report(report_data) if report_data is not None else None),
    )


def _encode_truncation_report(report: TruncationReport) -> dict[str, Any]:
    return {
        "original_tokens": report.original_tokens,
        "final_tokens": report.final_tokens,
        "overflow_tokens": report.overflow_tokens,
        "strategy": report.strategy,
        "calibration_ratio": report.calibration_ratio,
    }


def _decode_truncation_report(data: dict[str, Any]) -> TruncationReport:
    ratio = data.get("calibration_ratio")
    return TruncationReport(
        original_tokens=int(data.get("original_tokens", 0)),
        final_tokens=int(data.get("final_tokens", 0)),
        overflow_tokens=int(data.get("overflow_tokens", 0)),
        strategy=str(data.get("strategy", "")),
        calibration_ratio=float(ratio) if ratio is not None else None,
    )


def _encode_llm_message(message: LLMMessage) -> dict[str, Any]:
    return {
        "role": message.role,
        "content": [_encode_content_block(block) for block in message.content],
        "reasoning": _encode_reasoning(message.reasoning) if message.reasoning is not None else None,
        "tool_calls": [_encode_llm_tool_call(call) for call in message.tool_calls],
        "tool_result": _encode_llm_tool_result(message.tool_result) if message.tool_result is not None else None,
        "metadata": _encode_value(message.metadata),
    }


def _decode_llm_message(data: dict[str, Any]) -> LLMMessage:
    return LLMMessage(
        role=data.get("role", ""),  # type: ignore[arg-type]
        content=[_decode_content_block(block_data) for block_data in data.get("content", [])],
        reasoning=(_decode_reasoning(data.get("reasoning")) if isinstance(data.get("reasoning"), dict) else None),
        tool_calls=[_decode_llm_tool_call(call_data) for call_data in data.get("tool_calls", [])],
        tool_result=(
            _decode_llm_tool_result(data.get("tool_result")) if isinstance(data.get("tool_result"), dict) else None
        ),
        metadata=_decode_value(data.get("metadata", {})) or {},
    )


def _encode_content_block(block: ContentBlock) -> dict[str, Any]:
    if isinstance(block, TextBlock):
        return {"type": "text", "text": block.text}
    return {
        "type": "image",
        "source": block.source,
        "uri": block.uri,
        "data": block.data,
        "mime_type": block.mime_type,
        "artifact_id": block.artifact_id,
        "metadata": _encode_value(block.metadata),
    }


def _decode_content_block(data: dict[str, Any]) -> ContentBlock:
    if data.get("type") == "text":
        return TextBlock(text=str(data.get("text", "")))
    metadata = _decode_value(data.get("metadata", {})) or {}
    return ImageBlock(
        source=data.get("source", "artifact"),  # type: ignore[arg-type]
        uri=str(data.get("uri", "")),
        data=str(data.get("data", "")),
        mime_type=str(data.get("mime_type", "")),
        artifact_id=str(data.get("artifact_id", "")),
        metadata=metadata if isinstance(metadata, dict) else {},
    )


def _encode_reasoning(reasoning: ReasoningContent) -> dict[str, Any]:
    return {
        "text": reasoning.text,
        "details": _encode_value(reasoning.details),
        "visibility": reasoning.visibility,
        "metadata": _encode_value(reasoning.metadata),
    }


def _decode_reasoning(data: dict[str, Any]) -> ReasoningContent:
    return ReasoningContent(
        text=str(data.get("text", "")),
        details=_decode_value(data.get("details")),
        visibility=data.get("visibility", "hidden"),  # type: ignore[arg-type]
        metadata=_decode_value(data.get("metadata", {})) or {},
    )


def _encode_llm_tool_call(call: LLMToolCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "name": call.name,
        "arguments": _encode_value(call.arguments),
        "wire_arguments": call.wire_arguments,
        "raw": _encode_value(call.raw),
    }


def _decode_llm_tool_call(data: dict[str, Any]) -> LLMToolCall:
    return LLMToolCall(
        id=str(data.get("id", "")),
        name=str(data.get("name", "")),
        arguments=_decode_value(data.get("arguments", {})) or {},
        wire_arguments=str(data.get("wire_arguments") or ""),
        raw=_decode_value(data.get("raw", {})) or {},
    )


def _encode_llm_tool_result(result: LLMToolResult) -> dict[str, Any]:
    return {
        "tool_call_id": result.tool_call_id,
        "content": [_encode_content_block(block) for block in result.content],
        "is_error": result.is_error,
        "metadata": _encode_value(result.metadata),
    }


def _decode_llm_tool_result(data: dict[str, Any]) -> LLMToolResult:
    return LLMToolResult(
        tool_call_id=str(data.get("tool_call_id", "")),
        content=[_decode_content_block(block_data) for block_data in data.get("content", [])],
        is_error=bool(data.get("is_error", False)),
        metadata=_decode_value(data.get("metadata", {})) or {},
    )


def _encode_llm_tool_schema(tool: LLMToolSchema) -> dict[str, Any]:
    return {
        "name": tool.name,
        "description": tool.description,
        "input_schema": _encode_value(tool.input_schema),
        "raw": _encode_value(tool.raw),
    }


def _decode_llm_tool_schema(data: dict[str, Any]) -> LLMToolSchema:
    return LLMToolSchema(
        name=str(data.get("name", "")),
        description=str(data.get("description", "")),
        input_schema=_decode_value(data.get("input_schema", {})) or {},
        raw=_decode_value(data.get("raw", {})) or {},
    )


def _encode_tool_call(call: ToolCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "name": call.name,
        "arguments": call.arguments,
    }


def _decode_tool_call(data: dict[str, Any]) -> ToolCall:
    return ToolCall(
        id=str(data.get("id", "")),
        name=str(data.get("name", "")),
        arguments=str(data.get("arguments", "")),
    )


def _encode_tool_observation(observation: ToolObservation) -> dict[str, Any]:
    return {
        "tool_call_id": observation.tool_call_id,
        "tool_name": observation.tool_name,
        "arguments": _encode_value(observation.arguments),
        "result": _encode_tool_result(observation.result),
        "invocation_id": observation.invocation_id,
        "recovery": _encode_tool_recovery(observation.recovery),
    }


def _decode_tool_observation(data: dict[str, Any]) -> ToolObservation:
    return ToolObservation(
        tool_call_id=str(data.get("tool_call_id", "")),
        tool_name=str(data.get("tool_name", "")),
        arguments=_decode_value(data.get("arguments", {})) or {},
        result=_decode_tool_result(data.get("result", {})),
        invocation_id=str(data.get("invocation_id", "")),
        recovery=_decode_tool_recovery(data.get("recovery") if isinstance(data.get("recovery"), dict) else None),
    )


def _encode_tool_recovery(recovery: ToolRecovery | None) -> dict[str, Any]:
    if recovery is None:
        return {}
    return {"source": recovery.source, "invocation_id": recovery.invocation_id}


def _decode_tool_recovery(data: dict[str, Any] | None) -> ToolRecovery | None:
    if not data:
        return None
    source = data.get("source")
    if source != "journal":
        return None
    return ToolRecovery(source=source, invocation_id=str(data.get("invocation_id", "")))


def _encode_tool_result(result: ToolResult) -> dict[str, Any]:
    return {
        "status": result.status,
        "text": result.text,
        "data": _encode_value(result.data),
        "artifacts": [_encode_artifact_entry(artifact) for artifact in result.artifacts],
        "error": result.error,
        "exit_code": result.exit_code,
        "duration_ms": result.duration_ms,
        "output": _encode_tool_result_output(result.output),
        "filesystem_effect": _encode_filesystem_effect(result.filesystem_effect),
        "termination": _encode_tool_termination(result.termination),
        "provider_metadata": _encode_value(result.provider_metadata),
        "display_metadata": _encode_value(result.display_metadata),
        "display_diff": result.display_diff,
    }


def _decode_tool_result(data: dict[str, Any]) -> ToolResult:
    return ToolResult(
        status=data.get("status", "error"),
        text=str(data.get("text", "")),
        data=_decode_value(data.get("data")),
        artifacts=[_decode_artifact_entry(artifact_data) for artifact_data in data.get("artifacts", [])],
        error=data.get("error"),
        exit_code=data.get("exit_code"),
        duration_ms=int(data.get("duration_ms", 0)),
        output=_decode_tool_result_output(data.get("output") if isinstance(data.get("output"), dict) else {}),
        filesystem_effect=_decode_filesystem_effect(
            data.get("filesystem_effect") if isinstance(data.get("filesystem_effect"), dict) else None
        ),
        termination=_decode_tool_termination(
            data.get("termination") if isinstance(data.get("termination"), dict) else None
        ),
        provider_metadata=_decode_value(data.get("provider_metadata", {})) or {},
        display_metadata=_decode_value(data.get("display_metadata", {})) or {},
        display_diff=str(data.get("display_diff", "")),
    )


def _encode_tool_result_output(output: ToolResultOutput) -> dict[str, Any]:
    return {
        "full_text": output.full_text,
        "background_status": output.background_status,
        "source_truncated": output.source_truncated,
        "context_truncated": output.context_truncated,
        "visible_output_chars": output.visible_output_chars,
        "persisted": _encode_persisted_tool_output(output.persisted),
        "truncation": _encode_output_truncation(output.truncation),
        "persist_error": output.persist_error,
    }


def _decode_tool_result_output(data: dict[str, Any] | None) -> ToolResultOutput:
    if not data:
        return ToolResultOutput()
    return ToolResultOutput(
        full_text=data.get("full_text") if isinstance(data.get("full_text"), str) else None,
        background_status=data.get("background_status") if isinstance(data.get("background_status"), str) else None,
        source_truncated=bool(data.get("source_truncated", False)),
        context_truncated=bool(data.get("context_truncated", False)),
        visible_output_chars=(
            int(data["visible_output_chars"]) if data.get("visible_output_chars") is not None else None
        ),
        persisted=_decode_persisted_tool_output(
            data.get("persisted") if isinstance(data.get("persisted"), dict) else None
        ),
        truncation=_decode_output_truncation(
            data.get("truncation") if isinstance(data.get("truncation"), dict) else None
        ),
        persist_error=str(data.get("persist_error", "")),
    )


def _encode_persisted_tool_output(output: PersistedToolOutput | None) -> dict[str, Any]:
    if output is None:
        return {}
    return {"path": output.path, "uri": output.uri, "chars": output.chars, "sha256": output.sha256}


def _decode_persisted_tool_output(data: dict[str, Any] | None) -> PersistedToolOutput | None:
    if not data:
        return None
    return PersistedToolOutput(
        path=str(data.get("path", "")),
        uri=str(data.get("uri", "")),
        chars=int(data.get("chars", 0)),
        sha256=str(data.get("sha256", "")),
    )


def _encode_output_truncation(truncation: OutputTruncation | None) -> dict[str, Any]:
    if truncation is None:
        return {}
    return {
        "line": truncation.line,
        "column": truncation.column,
        "continue_read_offset": truncation.continue_read_offset,
    }


def _decode_output_truncation(data: dict[str, Any] | None) -> OutputTruncation | None:
    if not data:
        return None
    return OutputTruncation(
        line=int(data.get("line", 0)),
        column=int(data.get("column", 0)),
        continue_read_offset=int(data.get("continue_read_offset", 0)),
    )


def _encode_filesystem_effect(effect: FilesystemEffect | None) -> dict[str, Any]:
    if effect is None:
        return {}
    return {"kind": effect.kind.value, "path": effect.path, "reason": effect.reason}


def _decode_filesystem_effect(data: dict[str, Any] | None) -> FilesystemEffect | None:
    if not data:
        return None
    return FilesystemEffect(
        kind=FilesystemEffectKind(str(data.get("kind", FilesystemEffectKind.TRACKED.value))),
        path=str(data.get("path", "")),
        reason=str(data.get("reason", "")),
    )


def _encode_tool_termination(termination: ToolTermination | None) -> dict[str, Any]:
    if termination is None:
        return {}
    return {
        "kind": termination.kind.value,
        "reason": termination.reason,
        "canceled_by": termination.canceled_by,
    }


def _decode_tool_termination(data: dict[str, Any] | None) -> ToolTermination | None:
    if not data:
        return None
    return ToolTermination(
        kind=ToolTerminationKind(str(data.get("kind", ToolTerminationKind.CANCELED.value))),
        reason=str(data.get("reason", "")),
        canceled_by=str(data.get("canceled_by", "")),
    )


def _encode_artifact_entry(artifact: Artifact | ArtifactRef) -> dict[str, Any]:
    if isinstance(artifact, Artifact):
        return {"type": "artifact", "value": _encode_artifact(artifact)}
    return {"type": "artifact_ref", "value": _encode_artifact_ref(artifact)}


def _decode_artifact_entry(data: dict[str, Any]) -> Artifact | ArtifactRef:
    if data.get("type") == "artifact":
        return _decode_artifact(data.get("value", {}))
    return _decode_artifact_ref(data.get("value", {}))


# Bytes for CONTENT_EXEMPT_ARTIFACT_SOURCES (defined with the Artifact model;
# the whitelist discipline lives there) stay in run.artifacts — run-level
# encodes keep them via include_exempt_content=True — so the
# per-observation/journal copies would be pure storage amplification: each
# image read would add a ~1.33x base64 copy outside the artifact entities'
# sha256 dedup. A crash between journal-finish and the next checkpoint loses
# only these bytes; the engine's artifact landing rehydrates them from
# metadata["local_path"] once at load, size-verified — a file that fails the
# size check (or cannot be read) degrades that image to a text placeholder
# instead of shipping pixels that no longer match the observation text (see
# store_observation_artifacts).
def _omit_artifact_content(artifact: Artifact) -> bool:
    return artifact.metadata.get("source") in CONTENT_EXEMPT_ARTIFACT_SOURCES


def _encode_artifact(
    artifact: Artifact,
    *,
    include_exempt_content: bool = False,
) -> dict[str, Any]:
    content = artifact.content
    metadata = dict(artifact.metadata)
    if not include_exempt_content and _omit_artifact_content(artifact):
        content = None
    return {
        "id": artifact.id,
        "name": artifact.name,
        "kind": artifact.kind,
        "mime_type": artifact.mime_type,
        "uri": artifact.uri,
        "content": _encode_value(content),
        "metadata": _encode_value(metadata),
    }


def _decode_artifact(data: dict[str, Any]) -> Artifact:
    metadata = _decode_value(data.get("metadata", {})) or {}
    content = _decode_value(data.get("content"))
    return Artifact(
        id=str(data.get("id", "")),
        name=str(data.get("name", "")),
        kind=str(data.get("kind", "file")),
        mime_type=str(data.get("mime_type", "")),
        uri=str(data.get("uri", "")),
        content=content,
        metadata=metadata,
    )


def _encode_artifact_ref(ref: ArtifactRef) -> dict[str, Any]:
    return {
        "id": ref.id,
        "name": ref.name,
        "kind": ref.kind,
        "mime_type": ref.mime_type,
        "uri": ref.uri,
        "metadata": _encode_value(ref.metadata),
    }


def _decode_artifact_ref(data: dict[str, Any]) -> ArtifactRef:
    return ArtifactRef(
        id=str(data.get("id", "")),
        name=str(data.get("name", "")),
        kind=str(data.get("kind", "file")),
        mime_type=str(data.get("mime_type", "")),
        uri=str(data.get("uri", "")),
        metadata=_decode_value(data.get("metadata", {})) or {},
    )


def _encode_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, bytes):
        return {
            _ENCODING_KEY: "bytes",
            "data": base64.b64encode(value).decode("ascii"),
        }
    if isinstance(value, tuple):
        return {
            _ENCODING_KEY: "tuple",
            "items": [_encode_value(item) for item in value],
        }
    if isinstance(value, list):
        return [_encode_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _encode_value(item) for key, item in value.items()}
    return {
        _ENCODING_KEY: "repr",
        "python_type": f"{type(value).__module__}.{type(value).__qualname__}",
        "repr": repr(value),
    }


def _decode_value(value: Any) -> Any:
    if isinstance(value, list):
        return [_decode_value(item) for item in value]
    if isinstance(value, dict):
        encoding = value.get(_ENCODING_KEY)
        if encoding == "bytes":
            return base64.b64decode(value.get("data", "").encode("ascii"))
        if encoding == "tuple":
            return tuple(_decode_value(item) for item in value.get("items", []))
        if encoding == "repr":
            _LOG.warning(
                "Dropping non-serializable snapshot value of type %s; restored as None.",
                value.get("python_type", "<unknown>"),
            )
            return None
        return {key: _decode_value(item) for key, item in value.items()}
    return value
