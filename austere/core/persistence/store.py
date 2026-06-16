from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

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
from austere.core.persistence.errors import SnapshotDecodeError, SnapshotVersionError
from austere.core.persistence.object_store import ContentObjectStore
from austere.core.persistence.snapshot import SNAPSHOT_SCHEMA_VERSION, RunSnapshot
from austere.core.tools.approval import ToolApprovalResult
from austere.core.tools.journal import (
    ToolInvocationRecord,
    ToolInvocationStatus,
    decode_approval_result,
    decode_policy_result,
    encode_approval_result,
    encode_policy_result,
    finished_status,
)
from austere.core.tools.policy import PolicyResult
from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.result import ToolResult

RunStatus = Literal["done", "waiting", "incomplete", "corrupted"]

if TYPE_CHECKING:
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

    def load(self, run_id: str) -> RunSnapshot: ...

    def list(self) -> list[RunSnapshot]: ...

    def list_records(self) -> list[SavedRunRecord]: ...

    def list_resumable_records(self, workspace_keys: tuple[str, ...], *, limit: int) -> list[SavedRunRecord]: ...

    def delete(self, run_id: str) -> None: ...

    def save_run_checkpoint(self, checkpoint: RunCheckpoint) -> None: ...

    def list_run_checkpoints(self, run_id: str) -> list[RunCheckpointRecord]: ...

    def load_run_checkpoint(self, run_id: str, checkpoint_id: str) -> RunCheckpoint: ...

    def next_run_checkpoint_sequence(self, run_id: str) -> int: ...

    def record_workspace_mutation(self, mutation: WorkspaceMutation) -> None: ...

    def list_workspace_mutations(self, run_id: str, *, after_sequence: int = -1) -> list[WorkspaceMutation]: ...

    def prune_rollback_history(self, run_id: str, *, from_sequence: int) -> None: ...


@runtime_checkable
class IncrementalRunStore(RunStore, Protocol):
    def save_checkpoint(
        self,
        run: Run,
        *,
        graph_name: str = "",
        graph_version: int = 1,
        graph_metadata: dict | None = None,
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
        graph_metadata: dict | None = None,
        summary: str = "",
        created_at: float | None = None,
    ) -> RunCheckpointRecord: ...


@dataclass
class FileRunStore:
    root: Path | str = Path.home() / ".austere"

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser()

    def save(self, snapshot: RunSnapshot) -> None:
        run_dir = self._run_dir(snapshot.run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        snapshot = _snapshot_with_file_store_attachments(snapshot, run_dir)
        target = run_dir / "snapshot.json"
        tmp = run_dir / "snapshot.json.tmp"
        tmp.write_text(
            json.dumps(snapshot_to_dict(snapshot), ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(tmp, target)

    def load(self, run_id: str) -> RunSnapshot:
        path = self._snapshot_path(run_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise
        except (json.JSONDecodeError, OSError) as exc:
            raise SnapshotDecodeError(f"failed to read saved run {run_id!r}: {exc}") from exc
        try:
            snapshot = snapshot_from_dict(data)
        except Exception as exc:
            raise SnapshotDecodeError(f"failed to decode saved run {run_id!r}: {exc}") from exc
        if snapshot.schema_version != SNAPSHOT_SCHEMA_VERSION:
            raise SnapshotVersionError(f"unsupported snapshot schema version: {snapshot.schema_version}")
        _hydrate_file_store_attachments(snapshot, path.parent)
        return snapshot

    def list(self) -> list[RunSnapshot]:
        if not self.root.exists():
            return []
        snapshots: list[RunSnapshot] = []
        for path in sorted(self.root.glob("*/snapshot.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                snapshot = snapshot_from_dict(data)
                if snapshot.schema_version == SNAPSHOT_SCHEMA_VERSION:
                    _hydrate_file_store_attachments(snapshot, path.parent)
                    snapshots.append(snapshot)
            except Exception:
                continue
        return snapshots

    def list_records(self) -> list[SavedRunRecord]:
        if not self.root.exists():
            return []
        records: list[SavedRunRecord] = []
        for path in sorted(self.root.glob("*/snapshot.json")):
            records.append(self._record_from_path(path))
        return records

    def list_resumable_records(self, workspace_keys: tuple[str, ...], *, limit: int) -> list[SavedRunRecord]:
        records = [
            record
            for record in self.list_records()
            if (record.status == "waiting" or (record.status == "incomplete" and record.current_node != "-"))
            and _record_matches_workspace_keys(record, workspace_keys)
        ]
        records.sort(key=lambda record: record.updated_at, reverse=True)
        return records[:limit]

    def delete(self, run_id: str) -> None:
        run_dir = self._run_dir(run_id)
        snapshot = run_dir / "snapshot.json"
        tmp = run_dir / "snapshot.json.tmp"
        journal = run_dir / "tool_invocations.jsonl"
        mutations = run_dir / "workspace_mutations.jsonl"
        checkpoints = run_dir / "checkpoints"
        if snapshot.exists():
            snapshot.unlink()
        if tmp.exists():
            tmp.unlink()
        if journal.exists():
            journal.unlink()
        if mutations.exists():
            mutations.unlink()
        if checkpoints.exists():
            for path in checkpoints.glob("*.json"):
                path.unlink()
            try:
                checkpoints.rmdir()
            except OSError:
                pass
        try:
            run_dir.rmdir()
        except FileNotFoundError:
            return
        except OSError:
            return

    def save_run_checkpoint(self, checkpoint: RunCheckpoint) -> None:
        checkpoint_dir = self._run_dir(checkpoint.run_id) / "checkpoints"
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        checkpoint = replace(
            checkpoint,
            snapshot=_snapshot_with_file_store_attachments(checkpoint.snapshot, self._run_dir(checkpoint.run_id)),
        )
        target = checkpoint_dir / f"{checkpoint.sequence:06d}-{checkpoint.checkpoint_id}.json"
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(_encode_checkpoint(checkpoint), ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(tmp, target)

    def list_run_checkpoints(self, run_id: str) -> list[RunCheckpointRecord]:
        checkpoint_dir = self._run_dir(run_id) / "checkpoints"
        if not checkpoint_dir.exists():
            return []
        checkpoints: list[RunCheckpointRecord] = []
        for path in sorted(checkpoint_dir.glob("*.json")):
            try:
                checkpoint = _decode_checkpoint(json.loads(path.read_text(encoding="utf-8")))
                checkpoints.append(RunCheckpointRecord.from_checkpoint(checkpoint))
            except Exception:
                continue
        return sorted(checkpoints, key=lambda checkpoint: checkpoint.sequence)

    def load_run_checkpoint(self, run_id: str, checkpoint_id: str) -> RunCheckpoint:
        checkpoint_dir = self._run_dir(run_id) / "checkpoints"
        if checkpoint_dir.exists():
            for path in sorted(checkpoint_dir.glob("*.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    continue
                if str(data.get("checkpoint_id") or "") != checkpoint_id:
                    continue
                checkpoint = _decode_checkpoint(data)
                if checkpoint.checkpoint_id == checkpoint_id:
                    _hydrate_file_store_attachments(checkpoint.snapshot, self._run_dir(run_id))
                    return checkpoint
        raise FileNotFoundError(checkpoint_id)

    def next_run_checkpoint_sequence(self, run_id: str) -> int:
        checkpoints = self.list_run_checkpoints(run_id)
        if not checkpoints:
            return 1
        return max(checkpoint.sequence for checkpoint in checkpoints) + 1

    def record_workspace_mutation(self, mutation: WorkspaceMutation) -> None:
        path = self._mutation_path(mutation.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(_encode_workspace_mutation(mutation), ensure_ascii=False, sort_keys=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

    def list_workspace_mutations(self, run_id: str, *, after_sequence: int = -1) -> list[WorkspaceMutation]:
        checkpoint_sequences = {
            checkpoint.checkpoint_id: checkpoint.sequence for checkpoint in self.list_run_checkpoints(run_id)
        }
        try:
            lines = self._mutation_path(run_id).read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        mutations: list[WorkspaceMutation] = []
        for line in lines:
            if not line.strip():
                continue
            try:
                mutation = _decode_workspace_mutation(json.loads(line))
            except Exception:
                continue
            if checkpoint_sequences.get(mutation.checkpoint_id, -1) >= after_sequence:
                mutations.append(mutation)
        return sorted(mutations, key=lambda mutation: mutation.created_at)

    def prune_rollback_history(self, run_id: str, *, from_sequence: int) -> None:
        checkpoint_dir = self._run_dir(run_id) / "checkpoints"
        if checkpoint_dir.exists():
            for checkpoint in self.list_run_checkpoints(run_id):
                if checkpoint.sequence <= from_sequence:
                    continue
                for path in checkpoint_dir.glob(f"*-{checkpoint.checkpoint_id}.json"):
                    path.unlink()
        checkpoint_sequences = {
            checkpoint.checkpoint_id: checkpoint.sequence for checkpoint in self.list_run_checkpoints(run_id)
        }
        kept = [
            mutation
            for mutation in self._all_workspace_mutations(run_id)
            if 0 <= checkpoint_sequences.get(mutation.checkpoint_id, -1) < from_sequence
        ]
        path = self._mutation_path(run_id)
        if not kept:
            if path.exists():
                path.unlink()
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".jsonl.tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            for mutation in kept:
                handle.write(json.dumps(_encode_workspace_mutation(mutation), ensure_ascii=False, sort_keys=True))
                handle.write("\n")
        os.replace(tmp, path)

    def _run_dir(self, run_id: str) -> Path:
        self._validate_run_id(run_id)
        root = self.root.resolve(strict=False)
        run_dir = (root / run_id).resolve(strict=False)
        try:
            run_dir.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"invalid run id: {run_id!r}") from exc
        return run_dir

    def _snapshot_path(self, run_id: str) -> Path:
        return self._run_dir(run_id) / "snapshot.json"

    def _mutation_path(self, run_id: str) -> Path:
        return self._run_dir(run_id) / "workspace_mutations.jsonl"

    def _all_workspace_mutations(self, run_id: str) -> list[WorkspaceMutation]:
        try:
            lines = self._mutation_path(run_id).read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        mutations: list[WorkspaceMutation] = []
        for line in lines:
            if not line.strip():
                continue
            try:
                mutations.append(_decode_workspace_mutation(json.loads(line)))
            except Exception:
                continue
        return sorted(mutations, key=lambda mutation: mutation.created_at)

    def _validate_run_id(self, run_id: str) -> None:
        validate_run_id(run_id)

    def _record_from_path(self, path: Path) -> SavedRunRecord:
        run_id = path.parent.name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            snapshot = snapshot_from_dict(data)
            if snapshot.schema_version != SNAPSHOT_SCHEMA_VERSION:
                raise SnapshotVersionError(f"unsupported snapshot schema version: {snapshot.schema_version}")
        except Exception as exc:
            return SavedRunRecord(
                run_id=run_id,
                graph_name="-",
                status="corrupted",
                current_node="-",
                created_at=0.0,
                updated_at=0.0,
                workspace="",
                snapshot_path=path,
                workspaces=(),
                summary="",
                error=str(exc),
            )
        return _record_from_snapshot(snapshot, path)


def _snapshot_with_file_store_attachments(snapshot: RunSnapshot, run_dir: Path) -> RunSnapshot:
    artifacts = [_artifact_with_file_store_content(artifact, run_dir) for artifact in snapshot.artifacts]
    return replace(snapshot, artifacts=artifacts)


def _artifact_with_file_store_content(artifact: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    metadata = dict(artifact.get("metadata") or {})
    if metadata.get("source") != "user_attachment" or metadata.get("content_encoding") != "bytes":
        return artifact
    content = artifact.get("content")
    if not isinstance(content, bytes):
        uri = metadata.get("content_uri")
        if isinstance(uri, str) and uri:
            content = Path(uri).read_bytes()
    if not isinstance(content, bytes):
        return artifact
    object_hash = ContentObjectStore(run_dir / "objects").put_bytes(content)
    return {
        **artifact,
        "content": None,
        "metadata": {
            **metadata,
            "content_hash": object_hash,
            "content_store": "file",
        },
    }


def _hydrate_file_store_attachments(snapshot: RunSnapshot, run_dir: Path) -> None:
    objects = ContentObjectStore(run_dir / "objects", create=False)
    for artifact in snapshot.artifacts:
        metadata = artifact.get("metadata") or {}
        if (
            metadata.get("source") == "user_attachment"
            and metadata.get("content_encoding") == "bytes"
            and artifact.get("content") is None
        ):
            content_hash = metadata.get("content_hash")
            if isinstance(content_hash, str) and content_hash:
                artifact["content"] = objects.read_bytes(content_hash)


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
        str(Path(workspace).expanduser().resolve(strict=False)) in workspace_keys
        for workspace in record_workspaces
    )


def _snapshot_workspace(snapshot: RunSnapshot) -> str:
    workspaces = _snapshot_workspaces(snapshot)
    if workspaces:
        return workspaces[0]
    return ""


def _snapshot_workspaces(snapshot: RunSnapshot) -> tuple[str, ...]:
    metadata = snapshot.graph.metadata or {}
    workspaces = metadata.get("workspaces")
    if isinstance(workspaces, list) and workspaces:
        return tuple(str(path) for path in workspaces)
    cwd = metadata.get("cwd")
    if isinstance(cwd, str):
        return (cwd,)
    return ()


def _snapshot_summary(snapshot: RunSnapshot) -> str:
    for item in reversed(snapshot.memory):
        if item.get("kind") == "summary":
            content = item.get("content")
            return _compact_text(str(content or ""))
    for item in snapshot.memory:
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
        "graph_metadata": _encode_value(checkpoint.graph_metadata),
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
        graph_metadata=_decode_value(data.get("graph_metadata", {})) or {},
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


@dataclass
class FileToolInvocationJournal:
    root: Path | str = Path.home() / ".austere"

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser()

    def record_planned(self, record: ToolInvocationRecord) -> None:
        existing = self.get(record.invocation_id)
        if existing is not None:
            return
        self._append(record)

    def record_policy_decided(self, invocation_id: str, policy: PolicyResult) -> None:
        self._update(invocation_id, ToolInvocationStatus.POLICY_DECIDED, policy=policy)

    def record_approval_required(self, invocation_id: str) -> None:
        self._update(invocation_id, ToolInvocationStatus.APPROVAL_REQUIRED)

    def record_approval_decided(self, invocation_id: str, approval: ToolApprovalResult) -> None:
        status = ToolInvocationStatus.APPROVED if approval.approved else ToolInvocationStatus.DENIED
        self._update(invocation_id, status, approval=approval)

    def record_started(self, invocation_id: str) -> None:
        now = time.time()
        self._update(invocation_id, ToolInvocationStatus.STARTED, started_at=now, updated_at=now)

    def record_finished(self, invocation_id: str, result: ToolResult) -> None:
        now = time.time()
        self._update(
            invocation_id,
            finished_status(result),
            result=result,
            finished_at=now,
            updated_at=now,
        )

    def record_canceled(self, invocation_id: str, reason: str) -> None:
        result = ToolResult(status="denied", text=f"Tool execution was canceled: {reason}", metadata={"reason": reason})
        now = time.time()
        self._update(
            invocation_id,
            ToolInvocationStatus.CANCELED,
            result=result,
            finished_at=now,
            updated_at=now,
        )

    def mark_unknown_after_crash(self, run_id: str) -> list[ToolInvocationRecord]:
        marked: list[ToolInvocationRecord] = []
        for record in self.records_for_run(run_id):
            if record.status != ToolInvocationStatus.STARTED:
                continue
            now = time.time()
            result = ToolResult(
                status="error",
                text="Tool may have executed, but Austere crashed before the result was persisted.",
                metadata={"unknown_after_crash": True},
            )
            updated = replace(
                record,
                status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
                result=result,
                updated_at=now,
                finished_at=now,
            )
            self._append(updated)
            marked.append(updated)
        return marked

    def open_invocations(self, run_id: str) -> list[ToolInvocationRecord]:
        open_statuses = {
            ToolInvocationStatus.PLANNED,
            ToolInvocationStatus.POLICY_DECIDED,
            ToolInvocationStatus.APPROVAL_REQUIRED,
            ToolInvocationStatus.APPROVED,
            ToolInvocationStatus.STARTED,
        }
        return [record for record in self.records_for_run(run_id) if record.status in open_statuses]

    def records_for_run(self, run_id: str) -> list[ToolInvocationRecord]:
        records: dict[str, ToolInvocationRecord] = {}
        for record in self._read_records(run_id):
            records[record.invocation_id] = record
        return sorted(records.values(), key=lambda record: (record.created_at, record.batch_index))

    def prune_after(self, run_id: str, *, created_after: float) -> None:
        kept = [record for record in self._read_records(run_id) if record.created_at <= created_after]
        path = self._journal_path(run_id)
        if not kept:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(_encode_invocation_record(record), ensure_ascii=False, sort_keys=True) for record in kept]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def get(self, invocation_id: str) -> ToolInvocationRecord | None:
        run_id = _run_id_from_invocation_id(invocation_id)
        if run_id is None:
            return None
        for record in self.records_for_run(run_id):
            if record.invocation_id == invocation_id:
                return record
        return None

    def _update(self, invocation_id: str, status: ToolInvocationStatus, **changes: Any) -> None:
        record = self.get(invocation_id)
        if record is None:
            return
        changes.setdefault("updated_at", time.time())
        self._append(replace(record, status=status, **changes))

    def _append(self, record: ToolInvocationRecord) -> None:
        path = self._journal_path(record.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(_encode_invocation_record(record), ensure_ascii=False, sort_keys=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _read_records(self, run_id: str) -> list[ToolInvocationRecord]:
        path = self._journal_path(run_id)
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        records: list[ToolInvocationRecord] = []
        for line in lines:
            if not line.strip():
                continue
            try:
                records.append(_decode_invocation_record(json.loads(line)))
            except Exception:
                continue
        return records

    def _journal_path(self, run_id: str) -> Path:
        validate_run_id(run_id)
        root = self.root.resolve(strict=False)
        run_dir = (root / run_id).resolve(strict=False)
        try:
            run_dir.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"invalid run id: {run_id!r}") from exc
        return run_dir / "tool_invocations.jsonl"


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
        attempt=int(data.get("attempt", 1)),
        created_at=float(data.get("created_at", 0.0)),
        updated_at=float(data.get("updated_at", 0.0)),
        started_at=float(data["started_at"]) if data.get("started_at") is not None else None,
        finished_at=float(data["finished_at"]) if data.get("finished_at") is not None else None,
    )
