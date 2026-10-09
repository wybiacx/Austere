from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from austere.core.orchestration.metadata import GraphMetadata
from austere.core.persistence.checkpoint import (
    CheckpointKind,
    FileMutationOperation,
    RunCheckpoint,
    RunCheckpointRecord,
    WorkspaceMutation,
)
from austere.core.persistence.codec import (
    _decode_tool_result,
    _decode_value,
    _encode_tool_result,
    _encode_value,
    snapshot_from_dict,
    snapshot_to_dict,
)
from austere.core.persistence.errors import SnapshotVersionError
from austere.core.persistence.snapshot import SNAPSHOT_SCHEMA_VERSION, RunSnapshot
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.flow.journal import (
    ToolInvocationRecord,
    ToolInvocationStatus,
    decode_approval_result,
    decode_policy_result,
    encode_approval_result,
    encode_policy_result,
)

RunStatus = Literal["done", "waiting", "incomplete", "corrupted"]

if TYPE_CHECKING:
    from austere.core.instructions import InstructionBundle
    from austere.core.runtime.run import Run


@dataclass(frozen=True)
class SavedRunRecord:
    run_id: str
    graph_name: str
    status: RunStatus
    current_node: str
    created_at: float
    updated_at: float
    workspace: str
    snapshot_path: Path
    workspaces: tuple[str, ...] = ()
    summary: str = ""
    error: str = ""


class RunStore(Protocol):
    def save(self, snapshot: RunSnapshot) -> None: ...

    def load(self, run_id: str) -> RunSnapshot:
        """Load a snapshot, raising FileNotFoundError when run_id does not exist."""
        ...

    def list(self) -> list[RunSnapshot]: ...

    def list_records(self) -> list[SavedRunRecord]: ...

    def list_resumable_records(self, workspace_keys: tuple[str, ...], *, limit: int) -> list[SavedRunRecord]: ...

    def delete(self, run_id: str) -> None: ...

    def save_run_checkpoint(self, checkpoint: RunCheckpoint) -> None: ...

    def list_run_checkpoints(self, run_id: str) -> list[RunCheckpointRecord]: ...

    def load_run_checkpoint(self, run_id: str, checkpoint_id: str) -> RunCheckpoint: ...

    def next_run_checkpoint_sequence(self, run_id: str) -> int: ...

    def record_workspace_mutation(self, mutation: WorkspaceMutation) -> None: ...

    def list_workspace_mutations(
        self,
        run_id: str,
        *,
        after_sequence: int = -1,
        strict: bool = False,
    ) -> list[WorkspaceMutation]: ...

    def prune_rollback_history(self, run_id: str, *, from_sequence: int) -> None: ...


@runtime_checkable
class IncrementalRunStore(RunStore, Protocol):
    def save_checkpoint(
        self,
        run: Run,
        *,
        graph_name: str = "",
        graph_version: int = 1,
        graph_metadata: GraphMetadata | None = None,
        runtime_instructions: InstructionBundle | None = None,
    ) -> None: ...

    def save_run_checkpoint_marker(
        self,
        run: Run,
        *,
        checkpoint_id: str,
        sequence: int,
        kind: CheckpointKind,
        graph_name: str = "",
        graph_version: int = 1,
        graph_metadata: GraphMetadata | None = None,
        runtime_instructions: InstructionBundle | None = None,
        summary: str = "",
        created_at: float | None = None,
    ) -> RunCheckpointRecord: ...


def _record_from_snapshot(snapshot: RunSnapshot, path: Path) -> SavedRunRecord:
    state = snapshot.state
    data = state.get("data") or {}
    status: RunStatus = "done" if state.get("done") else "incomplete"
    if bool(data.get("awaiting_human")) and not bool(data.get("human_input_ready")):
        status = "waiting"
    return SavedRunRecord(
        run_id=snapshot.run_id,
        graph_name=snapshot.graph.name or "-",
        status=status,
        current_node=str(state.get("current_node") or "-"),
        created_at=snapshot.created_at,
        updated_at=snapshot.updated_at,
        workspace=_snapshot_workspace(snapshot),
        snapshot_path=path,
        workspaces=_snapshot_workspaces(snapshot),
        summary=_snapshot_summary(snapshot),
    )


def _record_matches_workspace_keys(record: SavedRunRecord, workspace_keys: tuple[str, ...]) -> bool:
    if not workspace_keys:
        return True
    record_workspaces = record.workspaces or ((record.workspace,) if record.workspace else ())
    return any(
        str(Path(workspace).expanduser().resolve(strict=False)) in workspace_keys for workspace in record_workspaces
    )


def _snapshot_workspace(snapshot: RunSnapshot) -> str:
    workspaces = _snapshot_workspaces(snapshot)
    if workspaces:
        return workspaces[0]
    return ""


def _snapshot_workspaces(snapshot: RunSnapshot) -> tuple[str, ...]:
    metadata = snapshot.graph.metadata
    if metadata.workspaces:
        return metadata.workspaces
    if metadata.cwd:
        return (metadata.cwd,)
    return ()


def _snapshot_summary(snapshot: RunSnapshot) -> str:
    for item in reversed(snapshot.history):
        if item.get("kind") == "summary":
            content = item.get("content")
            return _compact_text(str(content or ""))
    for item in snapshot.history:
        if item.get("kind") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, dict) or content.get("role") != "user":
            continue
        text = _snapshot_message_text(content)
        if text.strip():
            return _compact_text(text)
    return ""


def _snapshot_message_text(content: dict[str, Any]) -> str:
    raw_content = content.get("content")
    if isinstance(raw_content, str):
        return raw_content
    if not isinstance(raw_content, list):
        return ""
    parts: list[str] = []
    for block in raw_content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def _compact_text(text: str, limit: int = 160) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _encode_checkpoint(checkpoint: RunCheckpoint) -> dict[str, Any]:
    return {
        "checkpoint_id": checkpoint.checkpoint_id,
        "run_id": checkpoint.run_id,
        "sequence": checkpoint.sequence,
        "kind": checkpoint.kind,
        "created_at": checkpoint.created_at,
        "summary": checkpoint.summary,
        "graph_metadata": checkpoint.graph_metadata.to_dict(),
        "snapshot": snapshot_to_dict(checkpoint.snapshot),
    }


def _decode_checkpoint(data: dict[str, Any]) -> RunCheckpoint:
    snapshot = snapshot_from_dict(data["snapshot"])
    if snapshot.schema_version != SNAPSHOT_SCHEMA_VERSION:
        raise SnapshotVersionError(f"unsupported snapshot schema version: {snapshot.schema_version}")
    return RunCheckpoint(
        checkpoint_id=str(data["checkpoint_id"]),
        run_id=str(data["run_id"]),
        sequence=int(data["sequence"]),
        kind=data["kind"],
        created_at=float(data.get("created_at", 0.0)),
        summary=str(data.get("summary", "")),
        graph_metadata=GraphMetadata.from_dict(_decode_value(data.get("graph_metadata", {})) or {}),
        snapshot=snapshot,
    )


def _encode_workspace_mutation(mutation: WorkspaceMutation) -> dict[str, Any]:
    return {
        "mutation_id": mutation.mutation_id,
        "run_id": mutation.run_id,
        "checkpoint_id": mutation.checkpoint_id,
        "step_id": mutation.step_id,
        "invocation_id": mutation.invocation_id,
        "tool_name": mutation.tool_name,
        "created_at": mutation.created_at,
        "operations": [_encode_file_operation(operation) for operation in mutation.operations],
    }


def _decode_workspace_mutation(data: dict[str, Any]) -> WorkspaceMutation:
    return WorkspaceMutation(
        mutation_id=str(data["mutation_id"]),
        run_id=str(data["run_id"]),
        checkpoint_id=str(data["checkpoint_id"]),
        step_id=str(data.get("step_id", "")),
        invocation_id=str(data.get("invocation_id", "")),
        tool_name=str(data.get("tool_name", "")),
        created_at=float(data.get("created_at", 0.0)),
        operations=tuple(_decode_file_operation(operation) for operation in data.get("operations", [])),
    )


def _encode_file_operation(operation: FileMutationOperation) -> dict[str, Any]:
    return {
        "path": operation.path,
        "operation_type": operation.operation_type,
        "existed_before": operation.existed_before,
        "before_hash": operation.before_hash,
        "after_hash": operation.after_hash,
        "before_content": _encode_value(operation.before_content),
        "before_mode": operation.before_mode,
        "after_mode": operation.after_mode,
        "encoding": operation.encoding,
        "created_dirs": list(operation.created_dirs),
    }


def _decode_file_operation(data: dict[str, Any]) -> FileMutationOperation:
    before_content = _decode_value(data.get("before_content"))
    return FileMutationOperation(
        path=str(data["path"]),
        operation_type=data["operation_type"],
        existed_before=bool(data.get("existed_before", False)),
        before_hash=str(data.get("before_hash", "")),
        after_hash=str(data.get("after_hash", "")),
        before_content=before_content if isinstance(before_content, bytes) else None,
        before_mode=int(data["before_mode"]) if data.get("before_mode") is not None else None,
        after_mode=int(data["after_mode"]) if data.get("after_mode") is not None else None,
        encoding=str(data.get("encoding", "utf-8")),
        created_dirs=tuple(str(path) for path in data.get("created_dirs", [])),
    )


def validate_run_id(run_id: str) -> None:
    if not run_id or run_id in {".", ".."}:
        raise ValueError(f"invalid run id: {run_id!r}")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", run_id):
        raise ValueError(f"invalid run id: {run_id!r}")


def _run_id_from_invocation_id(invocation_id: str) -> str | None:
    run_id, sep, _rest = invocation_id.partition(":")
    if not sep:
        return None
    try:
        validate_run_id(run_id)
    except ValueError:
        return None
    return run_id


def _encode_invocation_record(record: ToolInvocationRecord) -> dict[str, Any]:
    return {
        "invocation_id": record.invocation_id,
        "run_id": record.run_id,
        "step_id": record.step_id,
        "node_id": record.node_id,
        "tool_call_id": record.tool_call_id,
        "batch_index": record.batch_index,
        "tool_name": record.tool_name,
        "arguments": _encode_value(record.arguments),
        "risk": record.risk.value if record.risk is not None else "",
        "provider": record.provider,
        "status": record.status.value,
        "policy": encode_policy_result(record.policy),
        "approval": encode_approval_result(record.approval),
        "result": _encode_tool_result(record.result) if record.result is not None else {},
        "continue_batch": record.continue_batch,
        "continue_graph": record.continue_graph,
        "attempt": record.attempt,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "started_at": record.started_at,
        "finished_at": record.finished_at,
    }


def _decode_invocation_record(data: dict[str, Any]) -> ToolInvocationRecord:
    risk_value = str(data.get("risk") or "")
    result_data = data.get("result") or {}
    return ToolInvocationRecord(
        invocation_id=str(data["invocation_id"]),
        run_id=str(data["run_id"]),
        step_id=str(data.get("step_id", "")),
        node_id=str(data.get("node_id", "")),
        tool_call_id=str(data.get("tool_call_id", "")),
        batch_index=int(data.get("batch_index", 0)),
        tool_name=str(data.get("tool_name", "")),
        arguments=_decode_value(data.get("arguments", {})) or {},
        risk=RiskLevel(risk_value) if risk_value else None,
        provider=str(data.get("provider", "")),
        status=ToolInvocationStatus(str(data.get("status", ToolInvocationStatus.PLANNED.value))),
        policy=decode_policy_result(data.get("policy") or {}),
        approval=decode_approval_result(data.get("approval") or {}),
        result=_decode_tool_result(result_data) if result_data else None,
        continue_batch=_decode_optional_bool(data.get("continue_batch")),
        continue_graph=_decode_optional_bool(data.get("continue_graph")),
        attempt=int(data.get("attempt", 1)),
        created_at=float(data.get("created_at", 0.0)),
        updated_at=float(data.get("updated_at", 0.0)),
        started_at=float(data["started_at"]) if data.get("started_at") is not None else None,
        finished_at=float(data["finished_at"]) if data.get("finished_at") is not None else None,
    )


def _decode_optional_bool(value: Any) -> bool | None:
    return None if value is None else bool(value)
