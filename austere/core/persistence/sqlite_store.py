from __future__ import annotations

import logging
import shutil
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from austere.core.context.history_store import HistoryItemKind
from austere.core.llm.messages import llm_message_text
from austere.core.orchestration.metadata import GraphMetadata, require_graph_metadata
from austere.core.persistence import rollback_sqlite
from austere.core.persistence.checkpoint import CheckpointKind, RunCheckpoint, RunCheckpointRecord, WorkspaceMutation
from austere.core.persistence.codec import _encode_run_state, _encode_tool_result
from austere.core.persistence.entity_cache import ProjectionCache
from austere.core.persistence.errors import RollbackProgressConflictError, SnapshotVersionError
from austere.core.persistence.index_store import RunIndexStore
from austere.core.persistence.rollback_operation import RollbackOperation
from austere.core.persistence.run_data_store import RunDataStore
from austere.core.persistence.snapshot import SNAPSHOT_SCHEMA_VERSION, RunSnapshot
from austere.core.persistence.store import (
    SavedRunRecord,
    _compact_text,
    _record_from_snapshot,
    validate_run_id,
)
from austere.core.runtime.run import Run
from austere.core.tools.contracts.result import ToolResult, ToolTermination, ToolTerminationKind
from austere.core.tools.flow.journal import (
    ToolInvocationRecord,
    ToolInvocationStatus,
    encode_approval_result,
    encode_policy_result,
    finished_status,
)

if TYPE_CHECKING:
    # 仅注解用途；模块级急切导入会依赖包外导入顺序，见 snapshot.py 的注释。
    from austere.core.instructions import InstructionBundle

logger = logging.getLogger(__name__)


@dataclass
class SQLiteRunStore:
    root: Path | str = field(default_factory=lambda: Path.home() / ".austere")
    db_name: str = "runs.sqlite3"

    def __post_init__(self) -> None:
        self.index = RunIndexStore(self.root, self.db_name)
        self.root = self.index.root
        self.db_path = self.index.db_path
        self.runs_root = self.index.runs_root
        self.projection_cache = ProjectionCache()
        self.repair_orphan_run_indexes()

    def save(self, snapshot: RunSnapshot) -> None:
        validate_run_id(snapshot.run_id)
        data = self._data_store(snapshot.run_id)
        revision = data.save_snapshot(snapshot)
        self._upsert_snapshot_index(snapshot, data, revision=revision)

    def save_checkpoint(
        self,
        run: Run,
        *,
        graph_name: str = "",
        graph_version: int = 1,
        graph_metadata: GraphMetadata | None = None,
        runtime_instructions: InstructionBundle | None = None,
    ) -> None:
        validate_run_id(run.id)
        now = time.time()
        metadata = require_graph_metadata(graph_metadata, owner="SQLiteRunStore.save_checkpoint graph_metadata")
        state = _encode_run_state(run.state)
        workspaces = _workspaces_from_metadata(metadata)
        workspace = workspaces[0] if workspaces else ""
        created_at = self.index.existing_created_at(run.id, default=now)
        data = self._data_store(run.id)
        revision = data.save_run_projection(
            run,
            graph_name=graph_name,
            graph_version=graph_version,
            graph_metadata=metadata,
            runtime_instructions=runtime_instructions,
            created_at=created_at,
            updated_at=now,
        )
        self._publish_index(
            data,
            dict(
                run_id=run.id,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=metadata,
                created_at=created_at,
                updated_at=now,
                status=_status_from_state(state),
                current_node=str(state.get("current_node") or "-"),
                workspace=workspace,
                workspaces=workspaces,
                summary=_summary_from_run(run),
                data_dir=data.run_dir,
            ),
            revision=revision,
        )

    def load(self, run_id: str) -> RunSnapshot:
        validate_run_id(run_id)
        if not self.index.run_exists(run_id):
            if self.index.run_record_exists(run_id):
                # A tombstone remains authoritative even if deletion of the
                # run directory was interrupted.
                raise FileNotFoundError(run_id)
            self.repair_orphan_run_indexes(run_id=run_id)
        # Index maintenance may be temporarily unwritable. The per-run store
        # owns the projection; opening it directly also preserves real decode
        # and database errors instead of reporting a corrupt run as missing.
        snapshot = self._open_data_store(run_id).load_snapshot()
        if snapshot.schema_version != SNAPSHOT_SCHEMA_VERSION:
            raise SnapshotVersionError(f"unsupported snapshot schema version: {snapshot.schema_version}")
        return snapshot

    def list(self) -> list[RunSnapshot]:
        self.repair_orphan_run_indexes()
        snapshots: list[RunSnapshot] = []
        for record in self.index.list_records():
            try:
                snapshots.append(self.load(record.run_id))
            except Exception:
                continue
        return snapshots

    def list_records(self) -> list[SavedRunRecord]:
        self.repair_orphan_run_indexes()
        return self.index.list_records()

    def list_resumable_records(self, workspace_keys: tuple[str, ...], *, limit: int) -> list[SavedRunRecord]:
        self.repair_orphan_run_indexes()
        return self.index.list_resumable_records(workspace_keys, limit=limit)

    def delete(self, run_id: str) -> None:
        validate_run_id(run_id)
        self.index.delete_record(run_id)
        run_dir = self._run_dir(run_id)
        if run_dir.exists():
            shutil.rmtree(run_dir)

    def save_run_checkpoint(self, checkpoint: RunCheckpoint) -> None:
        validate_run_id(checkpoint.run_id)
        if not self.index.run_exists(checkpoint.run_id):
            raise FileNotFoundError(checkpoint.run_id)
        self._open_data_store(checkpoint.run_id).save_run_checkpoint(checkpoint)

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
    ) -> RunCheckpointRecord:
        validate_run_id(run.id)
        if not self.index.run_exists(run.id):
            raise FileNotFoundError(run.id)
        created = time.time() if created_at is None else created_at
        snapshot_created_at = self.index.existing_created_at(run.id, default=created)
        return self._open_data_store(run.id).save_run_checkpoint_marker(
            run,
            checkpoint_id=checkpoint_id,
            sequence=sequence,
            kind=kind,
            graph_name=graph_name,
            graph_version=graph_version,
            graph_metadata=require_graph_metadata(
                graph_metadata,
                owner="SQLiteRunStore.save_run_checkpoint_marker graph_metadata",
            ),
            runtime_instructions=runtime_instructions,
            summary=summary,
            created_at=created,
            snapshot_created_at=snapshot_created_at,
        )

    def list_run_checkpoints(self, run_id: str) -> list[RunCheckpointRecord]:
        validate_run_id(run_id)
        if not self._run_is_visible(run_id):
            return []
        return self._open_data_store(run_id).list_run_checkpoints()

    def load_run_checkpoint(self, run_id: str, checkpoint_id: str) -> RunCheckpoint:
        validate_run_id(run_id)
        if not self._run_is_visible(run_id):
            raise FileNotFoundError(run_id)
        data = self._open_data_store(run_id)
        snapshot = data.load_snapshot()
        if snapshot.schema_version != SNAPSHOT_SCHEMA_VERSION:
            raise SnapshotVersionError(f"unsupported snapshot schema version: {snapshot.schema_version}")
        return data.load_run_checkpoint(checkpoint_id)

    def next_run_checkpoint_sequence(self, run_id: str) -> int:
        validate_run_id(run_id)
        if not self._run_is_visible(run_id):
            return 1
        return self._open_data_store(run_id).next_checkpoint_sequence()

    def record_workspace_mutation(self, mutation: WorkspaceMutation) -> None:
        validate_run_id(mutation.run_id)
        self._open_data_store(mutation.run_id).record_workspace_mutation(mutation)

    def list_workspace_mutations(
        self, run_id: str, *, after_sequence: int = -1, strict: bool = False
    ) -> list[WorkspaceMutation]:
        validate_run_id(run_id)
        if not self._run_is_visible(run_id):
            return []
        return self._open_data_store(run_id).list_workspace_mutations(after_sequence=after_sequence, strict=strict)

    def prune_rollback_history(self, run_id: str, *, from_sequence: int) -> None:
        validate_run_id(run_id)
        if self.index.run_exists(run_id):
            self._open_data_store(run_id).prune_rollback_history(from_sequence=from_sequence)

    def rollback_operation(self, run_id: str) -> RollbackOperation | None:
        if not self.run_db_path(run_id).exists():
            return None
        return rollback_sqlite.read_operation(self._open_data_store(run_id))

    def has_pending_rollback(self, run_id: str) -> bool:
        if not self.run_db_path(run_id).exists():
            return False
        return rollback_sqlite.has_pending(self._open_data_store(run_id))

    def rollback_revision(self, run_id: str) -> int:
        return rollback_sqlite.current_revision(self._open_data_store(run_id))

    def rollback_lock(self, run_id: str):
        return rollback_sqlite.operation_lock(self._run_dir(run_id))

    def prepare_rollback(self, operation: RollbackOperation) -> RollbackOperation:
        return rollback_sqlite.prepare(self._open_data_store(operation.run_id), operation)

    def update_rollback(self, operation: RollbackOperation) -> RollbackOperation:
        return rollback_sqlite.update(self._open_data_store(operation.run_id), operation)

    def commit_rollback(self, operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation:
        return rollback_sqlite.finish(self._open_data_store(operation.run_id), operation, snapshot)

    def abandon_rollback(self, operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation:
        return rollback_sqlite.finish(self._open_data_store(operation.run_id), operation, snapshot, abandon=True)

    def save_rollback_projection(self, operation: RollbackOperation, snapshot: RunSnapshot) -> RollbackOperation:
        return rollback_sqlite.save_reconciled_projection(self._open_data_store(operation.run_id), operation, snapshot)

    def repair_rollback_index(
        self, run_id: str, *, operation: RollbackOperation | None = None
    ) -> RollbackOperation | None:
        data = self._open_data_store(run_id)
        if operation is None:
            operation = self.rollback_operation(run_id)
        return self._upsert_snapshot_index(data.load_snapshot(), data, operation=operation)

    def cleanup_rollback_objects(self, run_id: str) -> None:
        data = self._open_data_store(run_id)
        with data._connection() as conn:
            data._delete_orphan_entities(conn)
        data.gc_objects()

    def compact(self) -> None:
        self.index.compact()
        for run_id in self._run_ids_from_dirs():
            try:
                self._open_data_store(run_id).compact()
            except Exception:
                continue

    def vacuum(self) -> None:
        self.compact()

    def run_db_path(self, run_id: str) -> Path:
        return self._run_dir(run_id) / "run.sqlite3"

    def _data_store(self, run_id: str) -> RunDataStore:
        return RunDataStore(self._run_dir(run_id), run_id, projection_cache=self.projection_cache)

    def _open_data_store(self, run_id: str) -> RunDataStore:
        return RunDataStore.open_existing(self._run_dir(run_id), run_id, projection_cache=self.projection_cache)

    def _run_is_visible(self, run_id: str) -> bool:
        validate_run_id(run_id)
        if self.index.run_exists(run_id):
            return True
        if self.index.run_record_exists(run_id):
            return False
        # Loading a valid orphan by ID must also expose its journal and
        # rollback evidence. A failed index write is not a missing run.
        return self.run_db_path(run_id).exists()

    def _upsert_snapshot_index(
        self,
        snapshot: RunSnapshot,
        data: RunDataStore,
        *,
        revision: int | None = None,
        operation: RollbackOperation | None = None,
    ) -> RollbackOperation | None:
        return self._publish_index(
            data, self._snapshot_index_values(snapshot, data), revision=revision, operation=operation
        )

    @staticmethod
    def _snapshot_index_values(snapshot: RunSnapshot, data: RunDataStore) -> dict[str, Any]:
        record = _record_from_snapshot(snapshot, data.db_path)
        return dict(
            run_id=snapshot.run_id,
            graph_name=snapshot.graph.name,
            graph_version=snapshot.graph.version,
            graph_metadata=snapshot.graph.metadata,
            created_at=snapshot.created_at,
            updated_at=snapshot.updated_at,
            status=record.status,
            current_node=record.current_node,
            workspace=record.workspace,
            workspaces=record.workspaces,
            summary=record.summary,
            data_dir=data.run_dir,
        )

    def _publish_index(
        self,
        data: RunDataStore,
        values: dict[str, Any],
        *,
        revision: int | None = None,
        operation: RollbackOperation | None = None,
    ) -> RollbackOperation | None:
        # All publishers take the source lock before the index lock. An old
        # publisher must reload after any intervening projection write, and
        # keep that projection stable until its dirty acknowledgement commits.
        with data._connection() as conn:
            conn.execute("UPDATE rollback_guard SET revision=revision WHERE id=1")
            current_revision = int(conn.execute("SELECT revision FROM rollback_guard WHERE id=1").fetchone()[0])
            if revision != current_revision:
                values = self._snapshot_index_values(data._load_snapshot(conn), data)
            self.index.upsert_record(**values, preserve_deleted=revision is None)
            return rollback_sqlite.acknowledge_index(conn, operation)

    def repair_orphan_run_indexes(self, *, run_id: str | None = None) -> int:
        repaired = 0
        if run_id is not None:
            candidates = [run_id]
            indexed = None
        else:
            candidates = list(self._run_ids_from_dirs())
            # One index read for the full scan; a per-run lookup would open a
            # connection per history entry on every startup.
            indexed = self.index.run_states()
        for candidate in candidates:
            if candidate is None:
                continue
            try:
                validate_run_id(candidate)
            except ValueError:
                continue
            operation = None
            if indexed is None:
                has_record = self.index.run_record_exists(candidate)
                tombstoned = has_record and not self.index.run_exists(candidate)
            else:
                has_record = candidate in indexed
                tombstoned = indexed.get(candidate, False)
            if has_record:
                if tombstoned:
                    continue
                # Indexed runs are repaired only via rollback index_dirty
                # progress, and rollback writes the marker before its first row.
                # The candidate is a validated directory name from runs_root, so
                # this existence probe skips _run_dir's per-run path resolution;
                # marked runs still go through it below.
                if indexed is not None and not rollback_sqlite.has_marker(self.runs_root / candidate):
                    continue
                operation = self.rollback_operation(candidate)
                if operation is None or operation.pending or not operation.index_dirty:
                    continue
            try:
                data = self._open_data_store(candidate)
                snapshot = data.load_snapshot()
            except Exception:
                continue
            try:
                self._upsert_snapshot_index(snapshot, data, operation=operation)
            except (OSError, sqlite3.Error, RollbackProgressConflictError) as exc:
                logger.warning("run %s index repair deferred: %s", candidate, exc)
                continue
            repaired += 1
        return repaired

    def _run_dir(self, run_id: str) -> Path:
        validate_run_id(run_id)
        root = self.runs_root.resolve(strict=False)
        run_dir = (root / run_id).resolve(strict=False)
        try:
            run_dir.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"invalid run id: {run_id!r}") from exc
        return run_dir

    def _run_ids_from_dirs(self) -> Iterator[str]:
        if not self.runs_root.exists():
            return
        for path in self.runs_root.iterdir():
            if path.is_dir():
                yield path.name


class SQLiteToolInvocationJournal:
    def __init__(self, root: Path | str | SQLiteRunStore | None = None, db_name: str = "runs.sqlite3") -> None:
        if isinstance(root, SQLiteRunStore):
            self.store = root
        else:
            self.store = SQLiteRunStore(db_name=db_name) if root is None else SQLiteRunStore(root, db_name=db_name)

    def record_planned(self, record: ToolInvocationRecord) -> None:
        data = self._existing_data_store(record.run_id)
        if data is None:
            return
        self.store.index.record_invocation_route(record.invocation_id, record.run_id)
        data.record_planned(record)

    def record_policy_decided(self, invocation_id: str, policy) -> None:
        self._update(invocation_id, ToolInvocationStatus.POLICY_DECIDED, policy_json=encode_policy_result(policy))

    def record_approval_required(self, invocation_id: str) -> None:
        self._update(invocation_id, ToolInvocationStatus.APPROVAL_REQUIRED)

    def record_approval_decided(self, invocation_id: str, approval) -> None:
        status = ToolInvocationStatus.APPROVED if approval.approved else ToolInvocationStatus.DENIED
        self._update(invocation_id, status, approval_json=encode_approval_result(approval))

    def record_started(self, invocation_id: str) -> None:
        now = time.time()
        self._update(invocation_id, ToolInvocationStatus.STARTED, started_at=now, updated_at=now)

    def record_finished(
        self,
        invocation_id: str,
        result: ToolResult,
        *,
        continue_batch: bool | None = None,
        continue_graph: bool | None = None,
    ) -> None:
        now = time.time()
        self._update(
            invocation_id,
            finished_status(result),
            result_json=_encode_tool_result(result),
            continue_batch=None if continue_batch is None else int(continue_batch),
            continue_graph=None if continue_graph is None else int(continue_graph),
            finished_at=now,
            updated_at=now,
        )

    def record_canceled(self, invocation_id: str, reason: str) -> None:
        result = ToolResult(
            status="denied",
            text=f"Tool execution was canceled: {reason}",
            termination=ToolTermination(
                kind=ToolTerminationKind.CANCELED,
                reason=reason,
                canceled_by="runtime",
            ),
        )
        now = time.time()
        self._update(
            invocation_id,
            ToolInvocationStatus.CANCELED,
            result_json=_encode_tool_result(result),
            finished_at=now,
            updated_at=now,
        )

    def mark_unknown_after_crash(self, run_id: str) -> list[ToolInvocationRecord]:
        validate_run_id(run_id)
        data = self._existing_data_store(run_id)
        if data is None:
            return []
        return data.mark_unknown_after_crash()

    def open_invocations(self, run_id: str) -> list[ToolInvocationRecord]:
        validate_run_id(run_id)
        data = self._existing_data_store(run_id)
        if data is None:
            return []
        return data.open_invocations()

    def records_for_run(self, run_id: str) -> list[ToolInvocationRecord]:
        validate_run_id(run_id)
        data = self._existing_data_store(run_id)
        if data is None:
            return []
        return data.invocation_records()

    def prune_after(self, run_id: str, *, created_after: float) -> None:
        validate_run_id(run_id)
        data = self._existing_data_store(run_id)
        if data is None:
            return
        data.prune_invocations_after(created_after=created_after)

    def get(self, invocation_id: str) -> ToolInvocationRecord | None:
        run_id = self.store.index.invocation_run_id(invocation_id)
        if run_id is None:
            return None
        data = self._existing_data_store(run_id)
        if data is None:
            return None
        return data.get_invocation(invocation_id)

    def _update(self, invocation_id: str, status: ToolInvocationStatus, **fields: Any) -> None:
        run_id = self.store.index.invocation_run_id(invocation_id)
        if run_id is None:
            return
        data = self._existing_data_store(run_id)
        if data is None:
            return
        data.update_invocation(invocation_id, status, **fields)

    def _existing_data_store(self, run_id: str) -> RunDataStore | None:
        validate_run_id(run_id)
        if not self.store._run_is_visible(run_id):
            return None
        if not self.store.run_db_path(run_id).exists():
            return None
        return self.store._open_data_store(run_id)


def _status_from_state(state: dict[str, Any]) -> str:
    data = state.get("data") or {}
    if state.get("done"):
        return "done"
    if bool(data.get("awaiting_human")) and not bool(data.get("human_input_ready")):
        return "waiting"
    return "incomplete"


def _workspaces_from_metadata(metadata: GraphMetadata) -> tuple[str, ...]:
    if metadata.workspaces:
        return metadata.workspaces
    if metadata.cwd:
        return (metadata.cwd,)
    return ()


def _summary_from_run(run: Run) -> str:
    items = list(run.history.items())
    for item in reversed(items):
        if item.kind == HistoryItemKind.SUMMARY:
            return _compact_text(str(item.content or ""))
    for item in items:
        if item.kind != HistoryItemKind.MESSAGE:
            continue
        content = item.content
        if content.role != "user":
            continue
        text = llm_message_text(content)
        if text.strip():
            return _compact_text(text)
    return ""
