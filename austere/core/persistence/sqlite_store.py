from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from austere.core.context.memory_store import ItemKind
from austere.core.persistence.checkpoint import CheckpointKind, RunCheckpoint, RunCheckpointRecord, WorkspaceMutation
from austere.core.persistence.codec import (
    _decode_tool_result,
    _encode_artifact,
    _encode_event,
    _encode_memory_item,
    _encode_run_state,
    _encode_step,
    _encode_tool_result,
    _encode_value,
)
from austere.core.persistence.errors import PersistenceError, SnapshotVersionError
from austere.core.persistence.snapshot import SNAPSHOT_SCHEMA_VERSION, RunSnapshot, SnapshotGraph
from austere.core.persistence.store import (
    SavedRunRecord,
    _compact_text,
    _decode_workspace_mutation,
    _encode_workspace_mutation,
    _record_from_snapshot,
    _record_matches_workspace_keys,
    validate_run_id,
)
from austere.core.runtime.run import Run
from austere.core.tools.journal import (
    ToolInvocationRecord,
    ToolInvocationStatus,
    decode_approval_result,
    decode_policy_result,
    encode_approval_result,
    encode_policy_result,
    finished_status,
)
from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.result import ToolResult


@dataclass
class SQLiteRunStore:
    root: Path | str = Path.home() / ".austere"
    db_name: str = "runs.sqlite3"

    def __post_init__(self) -> None:
        root = Path(self.root).expanduser()
        if root.suffix in {".db", ".sqlite", ".sqlite3"}:
            self.db_path = root
            self.root = root.parent
        else:
            self.root = root
            self.db_path = root / self.db_name
        Path(self.root).mkdir(parents=True, exist_ok=True)
        self._init_db()

    def save(self, snapshot: RunSnapshot) -> None:
        validate_run_id(snapshot.run_id)
        record = _record_from_snapshot(snapshot, self.db_path)
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, schema_version, graph_name, graph_version, graph_metadata_json,
                    created_at, updated_at, status, current_node, workspace, workspaces_json,
                    summary, deleted_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(run_id) DO UPDATE SET
                    schema_version=excluded.schema_version,
                    graph_name=excluded.graph_name,
                    graph_version=excluded.graph_version,
                    graph_metadata_json=excluded.graph_metadata_json,
                    created_at=excluded.created_at,
                    updated_at=excluded.updated_at,
                    status=excluded.status,
                    current_node=excluded.current_node,
                    workspace=excluded.workspace,
                    workspaces_json=excluded.workspaces_json,
                    summary=excluded.summary,
                    deleted_at=NULL
                """,
                (
                    snapshot.run_id,
                    snapshot.schema_version,
                    snapshot.graph.name,
                    snapshot.graph.version,
                    _json_dump(snapshot.graph.metadata),
                    snapshot.created_at,
                    snapshot.updated_at,
                    record.status,
                    record.current_node,
                    record.workspace,
                    _json_dump(list(record.workspaces)),
                    record.summary,
                ),
            )
            conn.execute(
                """
                INSERT INTO run_state (run_id, state_json)
                VALUES (?, ?)
                ON CONFLICT(run_id) DO UPDATE SET state_json=excluded.state_json
                """,
                (snapshot.run_id, _json_dump(snapshot.state)),
            )
            self._replace_snapshot_projection(conn, snapshot)

    def save_checkpoint(
        self,
        run: Run,
        *,
        graph_name: str = "",
        graph_version: int = 1,
        graph_metadata: dict[str, Any] | None = None,
    ) -> None:
        validate_run_id(run.id)
        now = time.time()
        metadata = _encode_value(graph_metadata or {})
        state = _encode_run_state(run.state)
        workspaces = _workspaces_from_metadata(metadata)
        workspace = workspaces[0] if workspaces else ""
        with self._connection() as conn:
            created_at = self._existing_created_at(conn, run.id, default=now)
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, schema_version, graph_name, graph_version, graph_metadata_json,
                    created_at, updated_at, status, current_node, workspace, workspaces_json,
                    summary, deleted_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(run_id) DO UPDATE SET
                    schema_version=excluded.schema_version,
                    graph_name=excluded.graph_name,
                    graph_version=excluded.graph_version,
                    graph_metadata_json=excluded.graph_metadata_json,
                    updated_at=excluded.updated_at,
                    status=excluded.status,
                    current_node=excluded.current_node,
                    workspace=excluded.workspace,
                    workspaces_json=excluded.workspaces_json,
                    summary=excluded.summary,
                    deleted_at=NULL
                """,
                (
                    run.id,
                    SNAPSHOT_SCHEMA_VERSION,
                    graph_name,
                    graph_version,
                    _json_dump(metadata),
                    created_at,
                    now,
                    _status_from_state(state),
                    str(state.get("current_node") or "-"),
                    workspace,
                    _json_dump(list(workspaces)),
                    _summary_from_run(run),
                ),
            )
            conn.execute(
                """
                INSERT INTO run_state (run_id, state_json)
                VALUES (?, ?)
                ON CONFLICT(run_id) DO UPDATE SET state_json=excluded.state_json
                """,
                (run.id, _json_dump(state)),
            )
            self._append_new_memory_items(conn, run)
            self._append_new_artifacts(conn, run)
            self._append_new_steps(conn, run)
            self._append_new_events(conn, run)

    def load(self, run_id: str) -> RunSnapshot:
        validate_run_id(run_id)
        return self._load_sqlite(run_id)

    def list(self) -> list[RunSnapshot]:
        snapshots: list[RunSnapshot] = []
        sqlite_ids = self._sqlite_run_ids()
        for run_id in sorted(sqlite_ids):
            try:
                snapshots.append(self._load_sqlite(run_id))
            except (FileNotFoundError, SnapshotVersionError):
                continue
        return snapshots

    def list_records(self) -> list[SavedRunRecord]:
        records: list[SavedRunRecord] = []
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT run_id, schema_version, graph_name, status, current_node, created_at, updated_at,
                       workspace, workspaces_json, summary
                FROM runs
                WHERE deleted_at IS NULL
                ORDER BY updated_at
                """
            ).fetchall()
        for row in rows:
            records.append(self._record_from_row(row))
        return records

    def list_resumable_records(self, workspace_keys: tuple[str, ...], *, limit: int) -> list[SavedRunRecord]:
        if limit <= 0:
            return []
        records: list[SavedRunRecord] = []
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT run_id, schema_version, graph_name, status, current_node, created_at, updated_at,
                       workspace, workspaces_json, summary
                FROM runs
                WHERE deleted_at IS NULL
                  AND schema_version = ?
                  AND (
                    status = 'waiting'
                    OR (status = 'incomplete' AND current_node IS NOT NULL AND current_node NOT IN ('', '-'))
                  )
                ORDER BY updated_at DESC
                """,
                (SNAPSHOT_SCHEMA_VERSION,),
            ).fetchall()
        for row in rows:
            record = self._record_from_row(row)
            if record.current_node == "-":
                continue
            if not _record_matches_workspace_keys(record, workspace_keys):
                continue
            records.append(record)
            if len(records) >= limit:
                break
        return records

    def delete(self, run_id: str) -> None:
        validate_run_id(run_id)
        with self._connection() as conn:
            conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))

    def save_run_checkpoint(self, checkpoint: RunCheckpoint) -> None:
        validate_run_id(checkpoint.run_id)
        graph_metadata = _encode_value(checkpoint.graph_metadata)
        snapshot_graph_metadata = _encode_value(checkpoint.snapshot.graph.metadata or {})
        with self._connection() as conn:
            self._require_existing_run(conn, checkpoint.run_id)
            self._upsert_checkpoint_snapshot_entities(conn, checkpoint.snapshot)
            run_created_at = self._existing_created_at(conn, checkpoint.run_id, default=checkpoint.snapshot.created_at)
            self._upsert_checkpoint_row(
                conn,
                run_id=checkpoint.run_id,
                checkpoint_id=checkpoint.checkpoint_id,
                sequence=checkpoint.sequence,
                kind=checkpoint.kind,
                created_at=checkpoint.created_at,
                summary=checkpoint.summary,
                graph_name=checkpoint.snapshot.graph.name,
                graph_version=checkpoint.snapshot.graph.version,
                graph_metadata=graph_metadata,
                snapshot_graph_metadata=snapshot_graph_metadata,
                snapshot_created_at=checkpoint.snapshot.created_at or run_created_at,
                snapshot_updated_at=checkpoint.snapshot.updated_at,
                state=checkpoint.snapshot.state,
            )
            self._replace_checkpoint_refs_from_snapshot(conn, checkpoint)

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
    ) -> RunCheckpointRecord:
        validate_run_id(run.id)
        created_at = time.time() if created_at is None else created_at
        metadata = _encode_value(graph_metadata or {})
        state = _encode_run_state(run.state)
        record = RunCheckpointRecord(
            checkpoint_id=checkpoint_id,
            run_id=run.id,
            sequence=sequence,
            kind=kind,
            graph_metadata=metadata,
            summary=summary,
            created_at=created_at,
        )
        with self._connection() as conn:
            self._require_existing_run(conn, run.id)
            run_created_at = self._existing_created_at(conn, run.id, default=created_at)
            self._upsert_checkpoint_row(
                conn,
                run_id=run.id,
                checkpoint_id=checkpoint_id,
                sequence=sequence,
                kind=kind,
                created_at=created_at,
                summary=summary,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=metadata,
                snapshot_graph_metadata=metadata,
                snapshot_created_at=run_created_at,
                snapshot_updated_at=created_at,
                state=state,
            )
            self._replace_checkpoint_refs_from_run(conn, run, record)
        return record

    def list_run_checkpoints(self, run_id: str) -> list[RunCheckpointRecord]:
        validate_run_id(run_id)
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT checkpoint_id, run_id, sequence, kind, created_at, summary, graph_metadata_json
                FROM run_checkpoints
                WHERE run_id = ?
                ORDER BY sequence
                """,
                (run_id,),
            ).fetchall()
        return [self._checkpoint_record_from_row(row) for row in rows]

    def load_run_checkpoint(self, run_id: str, checkpoint_id: str) -> RunCheckpoint:
        validate_run_id(run_id)
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT *
                FROM run_checkpoints
                WHERE run_id = ? AND checkpoint_id = ?
                """,
                (run_id, checkpoint_id),
            ).fetchone()
            if row is None:
                raise FileNotFoundError(checkpoint_id)
            snapshot = self._load_checkpoint_snapshot(conn, row)
        return RunCheckpoint(
            checkpoint_id=str(row["checkpoint_id"]),
            run_id=str(row["run_id"]),
            sequence=int(row["sequence"]),
            kind=_checkpoint_kind(row["kind"]),
            created_at=float(row["created_at"]),
            summary=str(row["summary"] or ""),
            graph_metadata=_json_load(row["graph_metadata_json"], {}) or {},
            snapshot=snapshot,
        )

    def next_run_checkpoint_sequence(self, run_id: str) -> int:
        validate_run_id(run_id)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 AS next_sequence FROM run_checkpoints WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return int(row["next_sequence"] if row is not None else 1)

    def record_workspace_mutation(self, mutation: WorkspaceMutation) -> None:
        validate_run_id(mutation.run_id)
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO workspace_mutations (
                    run_id, mutation_id, checkpoint_id, step_id, invocation_id,
                    tool_name, operations_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mutation_id) DO NOTHING
                """,
                (
                    mutation.run_id,
                    mutation.mutation_id,
                    mutation.checkpoint_id,
                    mutation.step_id,
                    mutation.invocation_id,
                    mutation.tool_name,
                    _json_dump(_encode_workspace_mutation(mutation)),
                    mutation.created_at,
                ),
            )

    def list_workspace_mutations(self, run_id: str, *, after_sequence: int = -1) -> list[WorkspaceMutation]:
        validate_run_id(run_id)
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT m.operations_json
                FROM workspace_mutations AS m
                JOIN run_checkpoints AS c
                  ON c.run_id = m.run_id AND c.checkpoint_id = m.checkpoint_id
                WHERE m.run_id = ? AND c.sequence >= ?
                ORDER BY m.created_at
                """,
                (run_id, after_sequence),
            ).fetchall()
        mutations: list[WorkspaceMutation] = []
        for row in rows:
            try:
                mutations.append(_decode_workspace_mutation(_json_load(row["operations_json"], {})))
            except Exception:
                continue
        return mutations

    def prune_rollback_history(self, run_id: str, *, from_sequence: int) -> None:
        validate_run_id(run_id)
        with self._connection() as conn:
            conn.execute(
                """
                DELETE FROM workspace_mutations
                WHERE run_id = ?
                  AND checkpoint_id IN (
                    SELECT checkpoint_id
                    FROM run_checkpoints
                    WHERE run_id = ? AND sequence >= ?
                  )
                """,
                (run_id, run_id, from_sequence),
            )
            conn.execute(
                """
                DELETE FROM run_checkpoints
                WHERE run_id = ? AND sequence > ?
                """,
                (run_id, from_sequence),
            )
            self._delete_orphan_checkpoint_entities(conn, run_id)

    def _record_from_row(self, row: sqlite3.Row) -> SavedRunRecord:
        schema_version = int(row["schema_version"])
        status = row["status"]
        error = ""
        if schema_version != SNAPSHOT_SCHEMA_VERSION:
            status = "corrupted"
            error = f"unsupported snapshot schema version: {schema_version}"
        return SavedRunRecord(
            run_id=str(row["run_id"]),
            graph_name=str(row["graph_name"] or "-"),
            status=status,
            current_node=str(row["current_node"] or "-"),
            created_at=float(row["created_at"] or 0.0),
            updated_at=float(row["updated_at"] or 0.0),
            workspace=str(row["workspace"] or ""),
            snapshot_path=self.db_path,
            workspaces=tuple(str(path) for path in _json_load(row["workspaces_json"], [])),
            summary=str(row["summary"] or ""),
            error=error,
        )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    schema_version INTEGER NOT NULL,
                    graph_name TEXT NOT NULL,
                    graph_version INTEGER NOT NULL,
                    graph_metadata_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    status TEXT NOT NULL,
                    current_node TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    workspaces_json TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    deleted_at REAL
                );
                CREATE TABLE IF NOT EXISTS run_state (
                    run_id TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
                    state_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS memory_items (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    item_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    ts REAL NOT NULL,
                    metadata_json TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, item_id)
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    artifact_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    uri TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    content_blob BLOB,
                    PRIMARY KEY (run_id, artifact_id)
                );
                CREATE TABLE IF NOT EXISTS steps (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    step_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    inputs_json TEXT NOT NULL,
                    output_json TEXT NOT NULL,
                    usage_json TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    PRIMARY KEY (run_id, step_id)
                );
                CREATE TABLE IF NOT EXISTS events (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    scope TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    step_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    ts REAL NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, scope, position)
                );
                CREATE TABLE IF NOT EXISTS tool_invocations (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    invocation_id TEXT PRIMARY KEY,
                    step_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    batch_index INTEGER NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    risk TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    status TEXT NOT NULL,
                    policy_json TEXT NOT NULL,
                    approval_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL
                );
                CREATE TABLE IF NOT EXISTS tool_invocation_events (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    invocation_id TEXT NOT NULL REFERENCES tool_invocations(invocation_id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    ts REAL NOT NULL,
                    PRIMARY KEY (invocation_id, position)
                );
                CREATE TABLE IF NOT EXISTS run_checkpoints (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    checkpoint_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    summary TEXT NOT NULL,
                    graph_name TEXT NOT NULL,
                    graph_version INTEGER NOT NULL,
                    graph_metadata_json TEXT NOT NULL,
                    snapshot_graph_metadata_json TEXT NOT NULL,
                    snapshot_created_at REAL NOT NULL,
                    snapshot_updated_at REAL NOT NULL,
                    state_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, checkpoint_id)
                );
                CREATE TABLE IF NOT EXISTS checkpoint_memory_store (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    entity_hash TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    ts REAL NOT NULL,
                    metadata_json TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, entity_hash)
                );
                CREATE TABLE IF NOT EXISTS checkpoint_artifact_store (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    entity_hash TEXT NOT NULL,
                    artifact_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    uri TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    content_blob BLOB,
                    PRIMARY KEY (run_id, entity_hash)
                );
                CREATE TABLE IF NOT EXISTS checkpoint_step_store (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    entity_hash TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    inputs_json TEXT NOT NULL,
                    output_json TEXT NOT NULL,
                    usage_json TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    PRIMARY KEY (run_id, entity_hash)
                );
                CREATE TABLE IF NOT EXISTS checkpoint_memory_items (
                    run_id TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    item_id TEXT NOT NULL,
                    entity_hash TEXT NOT NULL,
                    PRIMARY KEY (run_id, checkpoint_id, position),
                    FOREIGN KEY (run_id, checkpoint_id)
                        REFERENCES run_checkpoints(run_id, checkpoint_id) ON DELETE CASCADE,
                    FOREIGN KEY (run_id, entity_hash)
                        REFERENCES checkpoint_memory_store(run_id, entity_hash) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS checkpoint_artifacts (
                    run_id TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    artifact_id TEXT NOT NULL,
                    entity_hash TEXT NOT NULL,
                    PRIMARY KEY (run_id, checkpoint_id, position),
                    FOREIGN KEY (run_id, checkpoint_id)
                        REFERENCES run_checkpoints(run_id, checkpoint_id) ON DELETE CASCADE,
                    FOREIGN KEY (run_id, entity_hash)
                        REFERENCES checkpoint_artifact_store(run_id, entity_hash) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS checkpoint_steps (
                    run_id TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    step_id TEXT NOT NULL,
                    entity_hash TEXT NOT NULL,
                    PRIMARY KEY (run_id, checkpoint_id, position),
                    FOREIGN KEY (run_id, checkpoint_id)
                        REFERENCES run_checkpoints(run_id, checkpoint_id) ON DELETE CASCADE,
                    FOREIGN KEY (run_id, entity_hash)
                        REFERENCES checkpoint_step_store(run_id, entity_hash) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS checkpoint_events (
                    run_id TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    step_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    ts REAL NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, checkpoint_id, scope, position),
                    FOREIGN KEY (run_id, checkpoint_id)
                        REFERENCES run_checkpoints(run_id, checkpoint_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS workspace_mutations (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    mutation_id TEXT PRIMARY KEY,
                    checkpoint_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    invocation_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    operations_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_updated_at ON runs(updated_at);
                CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
                CREATE INDEX IF NOT EXISTS idx_runs_status_updated_at ON runs(status, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_memory_run_position ON memory_items(run_id, position);
                CREATE INDEX IF NOT EXISTS idx_steps_run_position ON steps(run_id, position);
                CREATE INDEX IF NOT EXISTS idx_events_run_scope_position ON events(run_id, scope, position);
                CREATE INDEX IF NOT EXISTS idx_tool_invocations_run_status
                    ON tool_invocations(run_id, status);
                CREATE INDEX IF NOT EXISTS idx_run_checkpoints_run_sequence
                    ON run_checkpoints(run_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_checkpoint_memory_run_checkpoint
                    ON checkpoint_memory_items(run_id, checkpoint_id, position);
                CREATE INDEX IF NOT EXISTS idx_checkpoint_artifacts_run_checkpoint
                    ON checkpoint_artifacts(run_id, checkpoint_id, position);
                CREATE INDEX IF NOT EXISTS idx_checkpoint_steps_run_checkpoint
                    ON checkpoint_steps(run_id, checkpoint_id, position);
                CREATE INDEX IF NOT EXISTS idx_checkpoint_events_run_checkpoint
                    ON checkpoint_events(run_id, checkpoint_id, scope, position);
                CREATE INDEX IF NOT EXISTS idx_workspace_mutations_run_checkpoint
                    ON workspace_mutations(run_id, checkpoint_id);
                """
            )
            self._assert_schema_current(conn)

    def _assert_schema_current(self, conn: sqlite3.Connection) -> None:
        checkpoint_columns = _table_columns(conn, "run_checkpoints")
        artifact_columns = _table_columns(conn, "artifacts")
        if "snapshot_json" in checkpoint_columns:
            raise PersistenceError(
                "obsolete SQLite run store schema: run_checkpoints.snapshot_json is no longer supported; "
                "remove ~/.austere or use a fresh --run-store-path"
            )
        if "memory_count" in checkpoint_columns or "step_event_count" in checkpoint_columns:
            raise PersistenceError(
                "obsolete SQLite run store schema: checkpoint count markers are no longer supported; "
                "remove ~/.austere or use a fresh --run-store-path"
            )
        required_checkpoint_columns = {
            "graph_name",
            "graph_version",
            "graph_metadata_json",
            "snapshot_graph_metadata_json",
            "snapshot_created_at",
            "snapshot_updated_at",
            "state_json",
        }
        if not required_checkpoint_columns.issubset(checkpoint_columns) or "position" not in artifact_columns:
            raise PersistenceError(
                "obsolete SQLite run store schema; remove ~/.austere or use a fresh --run-store-path"
            )
        required_tables = {
            "checkpoint_memory_store",
            "checkpoint_artifact_store",
            "checkpoint_step_store",
            "checkpoint_memory_items",
            "checkpoint_artifacts",
            "checkpoint_steps",
            "checkpoint_events",
        }
        existing_tables = {
            str(row["name"])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        if not required_tables.issubset(existing_tables):
            raise PersistenceError(
                "obsolete SQLite run store schema; remove ~/.austere or use a fresh --run-store-path"
            )
        hash_tables = (
            "checkpoint_memory_store",
            "checkpoint_artifact_store",
            "checkpoint_step_store",
            "checkpoint_memory_items",
            "checkpoint_artifacts",
            "checkpoint_steps",
        )
        if any("entity_hash" not in _table_columns(conn, table) for table in hash_tables):
            raise PersistenceError(
                "obsolete SQLite run store schema: checkpoint entities are not content-addressed; "
                "remove ~/.austere or use a fresh --run-store-path"
            )

    def _sqlite_run_ids(self) -> set[str]:
        with self._connection() as conn:
            rows = conn.execute("SELECT run_id FROM runs WHERE deleted_at IS NULL").fetchall()
        return {str(row["run_id"]) for row in rows}

    def _existing_created_at(self, conn: sqlite3.Connection, run_id: str, *, default: float) -> float:
        row = conn.execute("SELECT created_at FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return default
        return float(row["created_at"])

    def _load_sqlite(self, run_id: str) -> RunSnapshot:
        with self._connection() as conn:
            run = conn.execute(
                """
                SELECT run_id, schema_version, graph_name, graph_version, graph_metadata_json,
                       created_at, updated_at
                FROM runs
                WHERE run_id = ? AND deleted_at IS NULL
                """,
                (run_id,),
            ).fetchone()
            if run is None:
                raise FileNotFoundError(run_id)
            if int(run["schema_version"]) != SNAPSHOT_SCHEMA_VERSION:
                raise SnapshotVersionError(f"unsupported snapshot schema version: {run['schema_version']}")

            state = conn.execute("SELECT state_json FROM run_state WHERE run_id = ?", (run_id,)).fetchone()
            memory = self._load_memory_items(conn, run_id)
            artifacts = self._load_artifacts(conn, run_id)
            steps = self._load_steps(conn, run_id)
            self._attach_step_events(conn, run_id, steps)
            events = self._load_run_events(conn, run_id)

        return RunSnapshot(
            schema_version=int(run["schema_version"]),
            run_id=str(run["run_id"]),
            graph=SnapshotGraph(
                name=str(run["graph_name"]),
                version=int(run["graph_version"]),
                metadata=_json_load(run["graph_metadata_json"], {}),
            ),
            created_at=float(run["created_at"]),
            updated_at=float(run["updated_at"]),
            state=_json_load(state["state_json"], {}) if state is not None else {},
            memory=memory,
            artifacts=artifacts,
            steps=steps,
            events=events,
        )

    def _save_memory_items(self, conn: sqlite3.Connection, snapshot: RunSnapshot) -> None:
        item_ids: list[str] = []
        for position, item in enumerate(snapshot.memory):
            item_id = str(item["id"])
            item_ids.append(item_id)
            conn.execute(
                """
                INSERT INTO memory_items (
                    run_id, position, item_id, kind, ts, metadata_json, content_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, item_id) DO UPDATE SET
                    position=excluded.position,
                    kind=excluded.kind,
                    ts=excluded.ts,
                    metadata_json=excluded.metadata_json,
                    content_json=excluded.content_json
                """,
                (
                    snapshot.run_id,
                    position,
                    item_id,
                    str(item.get("kind", "")),
                    float(item.get("ts", 0.0)),
                    _json_dump(item.get("metadata") or {}),
                    _json_dump(item.get("content")),
                ),
            )
        self._delete_missing(conn, "memory_items", "item_id", snapshot.run_id, item_ids)

    def _replace_snapshot_projection(self, conn: sqlite3.Connection, snapshot: RunSnapshot) -> None:
        for table in ("events", "steps", "memory_items", "artifacts"):
            conn.execute(f"DELETE FROM {table} WHERE run_id = ?", (snapshot.run_id,))
        self._save_memory_items(conn, snapshot)
        self._save_artifacts(conn, snapshot)
        self._save_steps(conn, snapshot)
        self._save_events(conn, snapshot)

    def _require_existing_run(self, conn: sqlite3.Connection, run_id: str) -> None:
        row = conn.execute("SELECT 1 FROM runs WHERE run_id = ? AND deleted_at IS NULL", (run_id,)).fetchone()
        if row is None:
            raise FileNotFoundError(run_id)

    def _upsert_checkpoint_snapshot_entities(self, conn: sqlite3.Connection, snapshot: RunSnapshot) -> None:
        for item in snapshot.memory:
            self._upsert_checkpoint_memory_entity(conn, snapshot.run_id, item)
        for artifact in snapshot.artifacts:
            self._upsert_checkpoint_artifact_entity(conn, snapshot.run_id, artifact)
        for step in snapshot.steps:
            self._upsert_checkpoint_step_entity(conn, snapshot.run_id, step)

    def _upsert_checkpoint_run_entities(self, conn: sqlite3.Connection, run: Run) -> None:
        for item in run.memory.items():
            self._upsert_checkpoint_memory_entity(conn, run.id, _encode_memory_item(item))
        for artifact in run.artifacts.list():
            self._upsert_checkpoint_artifact_entity(conn, run.id, _encode_artifact(artifact))
        for step in run.state.steps:
            self._upsert_checkpoint_step_entity(conn, run.id, _encode_step(step))

    def _upsert_checkpoint_memory_entity(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        item: dict[str, Any],
    ) -> str:
        entity_hash = _stable_hash(
            {
                "id": str(item["id"]),
                "kind": str(item.get("kind", "")),
                "ts": float(item.get("ts", 0.0)),
                "metadata": item.get("metadata") or {},
                "content": item.get("content"),
            }
        )
        conn.execute(
            """
            INSERT INTO checkpoint_memory_store (
                run_id, entity_hash, item_id, kind, ts, metadata_json, content_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, entity_hash) DO NOTHING
            """,
            (
                run_id,
                entity_hash,
                str(item["id"]),
                str(item.get("kind", "")),
                float(item.get("ts", 0.0)),
                _json_dump(item.get("metadata") or {}),
                _json_dump(item.get("content")),
            ),
        )
        return entity_hash

    def _upsert_checkpoint_artifact_entity(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        artifact: dict[str, Any],
    ) -> str:
        entity_hash = _stable_hash(
            {
                "id": str(artifact["id"]),
                "name": str(artifact.get("name", "")),
                "kind": str(artifact.get("kind", "file")),
                "mime_type": str(artifact.get("mime_type", "")),
                "uri": str(artifact.get("uri", "")),
                "metadata": artifact.get("metadata") or {},
                "content": artifact.get("content"),
            }
        )
        conn.execute(
            """
            INSERT INTO checkpoint_artifact_store (
                run_id, entity_hash, artifact_id, name, kind, mime_type, uri, metadata_json, content_blob
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, entity_hash) DO NOTHING
            """,
            (
                run_id,
                entity_hash,
                str(artifact["id"]),
                str(artifact.get("name", "")),
                str(artifact.get("kind", "file")),
                str(artifact.get("mime_type", "")),
                str(artifact.get("uri", "")),
                _json_dump(artifact.get("metadata") or {}),
                _json_dump(artifact.get("content")).encode("utf-8"),
            ),
        )
        return entity_hash

    def _upsert_checkpoint_step_entity(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        step: dict[str, Any],
    ) -> str:
        entity_hash = _stable_hash(
            {
                "id": str(step["id"]),
                "node_id": str(step.get("node_id", "")),
                "inputs": step.get("inputs") or {},
                "output": step.get("output") or {},
                "usage": step.get("usage") or {},
                "duration_ms": int(step.get("duration_ms", 0)),
            }
        )
        conn.execute(
            """
            INSERT INTO checkpoint_step_store (
                run_id, entity_hash, step_id, node_id, inputs_json, output_json, usage_json, duration_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, entity_hash) DO NOTHING
            """,
            (
                run_id,
                entity_hash,
                str(step["id"]),
                str(step.get("node_id", "")),
                _json_dump(step.get("inputs") or {}),
                _json_dump(step.get("output") or {}),
                _json_dump(step.get("usage") or {}),
                int(step.get("duration_ms", 0)),
            ),
        )
        return entity_hash

    def _upsert_checkpoint_row(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        checkpoint_id: str,
        sequence: int,
        kind: CheckpointKind,
        created_at: float,
        summary: str,
        graph_name: str,
        graph_version: int,
        graph_metadata: dict[str, Any],
        snapshot_graph_metadata: dict[str, Any],
        snapshot_created_at: float,
        snapshot_updated_at: float,
        state: dict[str, Any],
    ) -> None:
        conn.execute(
            """
            INSERT INTO run_checkpoints (
                run_id, checkpoint_id, sequence, kind, created_at, summary,
                graph_name, graph_version, graph_metadata_json, snapshot_graph_metadata_json,
                snapshot_created_at, snapshot_updated_at, state_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, checkpoint_id) DO UPDATE SET
                sequence=excluded.sequence,
                kind=excluded.kind,
                created_at=excluded.created_at,
                summary=excluded.summary,
                graph_name=excluded.graph_name,
                graph_version=excluded.graph_version,
                graph_metadata_json=excluded.graph_metadata_json,
                snapshot_graph_metadata_json=excluded.snapshot_graph_metadata_json,
                snapshot_created_at=excluded.snapshot_created_at,
                snapshot_updated_at=excluded.snapshot_updated_at,
                state_json=excluded.state_json
            """,
            (
                run_id,
                checkpoint_id,
                sequence,
                kind,
                created_at,
                summary,
                graph_name,
                graph_version,
                _json_dump(graph_metadata),
                _json_dump(snapshot_graph_metadata),
                snapshot_created_at,
                snapshot_updated_at,
                _json_dump(state),
            ),
        )

    def _replace_checkpoint_refs_from_snapshot(
        self,
        conn: sqlite3.Connection,
        checkpoint: RunCheckpoint,
    ) -> None:
        self._delete_checkpoint_refs(conn, checkpoint.run_id, checkpoint.checkpoint_id)
        for position, item in enumerate(checkpoint.snapshot.memory):
            entity_hash = self._upsert_checkpoint_memory_entity(conn, checkpoint.run_id, item)
            self._insert_checkpoint_ref(
                conn,
                "checkpoint_memory_items",
                checkpoint,
                position,
                str(item["id"]),
                entity_hash,
            )
        for position, artifact in enumerate(checkpoint.snapshot.artifacts):
            entity_hash = self._upsert_checkpoint_artifact_entity(conn, checkpoint.run_id, artifact)
            self._insert_checkpoint_ref(
                conn,
                "checkpoint_artifacts",
                checkpoint,
                position,
                str(artifact["id"]),
                entity_hash,
            )
        for position, step in enumerate(checkpoint.snapshot.steps):
            entity_hash = self._upsert_checkpoint_step_entity(conn, checkpoint.run_id, step)
            self._insert_checkpoint_ref(
                conn,
                "checkpoint_steps",
                checkpoint,
                position,
                str(step["id"]),
                entity_hash,
            )
        event_position = 0
        for step in checkpoint.snapshot.steps:
            for event in step.get("events", []):
                self._insert_checkpoint_event(conn, checkpoint, "step", event_position, event)
                event_position += 1
        for position, event in enumerate(checkpoint.snapshot.events):
            self._insert_checkpoint_event(conn, checkpoint, "run", position, event)

    def _replace_checkpoint_refs_from_run(
        self,
        conn: sqlite3.Connection,
        run: Run,
        record: RunCheckpointRecord,
    ) -> None:
        self._upsert_checkpoint_run_entities(conn, run)
        self._delete_checkpoint_refs(conn, record.run_id, record.checkpoint_id)
        for position, item in enumerate(run.memory.items()):
            entity_hash = self._upsert_checkpoint_memory_entity(conn, run.id, _encode_memory_item(item))
            self._insert_checkpoint_ref(conn, "checkpoint_memory_items", record, position, item.id, entity_hash)
        for position, artifact in enumerate(run.artifacts.list()):
            entity_hash = self._upsert_checkpoint_artifact_entity(conn, run.id, _encode_artifact(artifact))
            self._insert_checkpoint_ref(conn, "checkpoint_artifacts", record, position, artifact.id, entity_hash)
        for position, step in enumerate(run.state.steps):
            entity_hash = self._upsert_checkpoint_step_entity(conn, run.id, _encode_step(step))
            self._insert_checkpoint_ref(conn, "checkpoint_steps", record, position, step.id, entity_hash)
        event_position = 0
        for step in run.state.steps:
            for event in step.events:
                self._insert_checkpoint_event(conn, record, "step", event_position, _encode_event(event))
                event_position += 1
        for position, event in enumerate(event for event in run.events if not event.step_id):
            self._insert_checkpoint_event(conn, record, "run", position, _encode_event(event))

    def _delete_checkpoint_refs(self, conn: sqlite3.Connection, run_id: str, checkpoint_id: str) -> None:
        for table in (
            "checkpoint_events",
            "checkpoint_steps",
            "checkpoint_artifacts",
            "checkpoint_memory_items",
        ):
            conn.execute(f"DELETE FROM {table} WHERE run_id = ? AND checkpoint_id = ?", (run_id, checkpoint_id))

    def _delete_orphan_checkpoint_entities(self, conn: sqlite3.Connection, run_id: str) -> None:
        conn.execute(
            """
            DELETE FROM checkpoint_memory_store
            WHERE run_id = ?
              AND entity_hash NOT IN (
                SELECT entity_hash FROM checkpoint_memory_items WHERE run_id = ?
              )
            """,
            (run_id, run_id),
        )
        conn.execute(
            """
            DELETE FROM checkpoint_artifact_store
            WHERE run_id = ?
              AND entity_hash NOT IN (
                SELECT entity_hash FROM checkpoint_artifacts WHERE run_id = ?
              )
            """,
            (run_id, run_id),
        )
        conn.execute(
            """
            DELETE FROM checkpoint_step_store
            WHERE run_id = ?
              AND entity_hash NOT IN (
                SELECT entity_hash FROM checkpoint_steps WHERE run_id = ?
              )
            """,
            (run_id, run_id),
        )

    def _insert_checkpoint_ref(
        self,
        conn: sqlite3.Connection,
        table: str,
        checkpoint: RunCheckpoint | RunCheckpointRecord,
        position: int,
        entity_id: str,
        entity_hash: str,
    ) -> None:
        column = {
            "checkpoint_memory_items": "item_id",
            "checkpoint_artifacts": "artifact_id",
            "checkpoint_steps": "step_id",
        }[table]
        conn.execute(
            f"""
            INSERT INTO {table} (run_id, checkpoint_id, position, {column}, entity_hash)
            VALUES (?, ?, ?, ?, ?)
            """,
            (checkpoint.run_id, checkpoint.checkpoint_id, position, entity_id, entity_hash),
        )

    def _insert_checkpoint_event(
        self,
        conn: sqlite3.Connection,
        checkpoint: RunCheckpoint | RunCheckpointRecord,
        scope: str,
        position: int,
        event: dict[str, Any],
    ) -> None:
        conn.execute(
            """
            INSERT INTO checkpoint_events (
                run_id, checkpoint_id, scope, position, step_id, node_id, kind, ts, payload_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                checkpoint.run_id,
                checkpoint.checkpoint_id,
                scope,
                position,
                str(event.get("step_id", "")),
                str(event.get("node_id", "")),
                str(event.get("kind", "")),
                float(event.get("ts", 0.0)),
                _json_dump(event.get("payload") or {}),
            ),
        )

    def _checkpoint_record_from_row(self, row: sqlite3.Row) -> RunCheckpointRecord:
        return RunCheckpointRecord(
            checkpoint_id=str(row["checkpoint_id"]),
            run_id=str(row["run_id"]),
            sequence=int(row["sequence"]),
            kind=_checkpoint_kind(row["kind"]),
            created_at=float(row["created_at"]),
            summary=str(row["summary"] or ""),
            graph_metadata=_json_load(row["graph_metadata_json"], {}) or {},
        )

    def _load_checkpoint_snapshot(self, conn: sqlite3.Connection, row: sqlite3.Row) -> RunSnapshot:
        run_id = str(row["run_id"])
        checkpoint_id = str(row["checkpoint_id"])
        memory = self._load_checkpoint_memory_items(conn, run_id, checkpoint_id)
        artifacts = self._load_checkpoint_artifacts(conn, run_id, checkpoint_id)
        steps = self._load_checkpoint_steps(conn, run_id, checkpoint_id)
        self._attach_checkpoint_step_events(conn, run_id, checkpoint_id, steps)
        events = self._load_checkpoint_run_events(conn, run_id, checkpoint_id)
        return RunSnapshot(
            schema_version=SNAPSHOT_SCHEMA_VERSION,
            run_id=run_id,
            graph=SnapshotGraph(
                name=str(row["graph_name"]),
                version=int(row["graph_version"]),
                metadata=_json_load(row["snapshot_graph_metadata_json"], {}) or {},
            ),
            created_at=float(row["snapshot_created_at"]),
            updated_at=float(row["snapshot_updated_at"]),
            state=_json_load(row["state_json"], {}) or {},
            memory=memory,
            artifacts=artifacts,
            steps=steps,
            events=events,
        )

    def _load_checkpoint_memory_items(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        checkpoint_id: str,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT m.item_id, m.kind, m.ts, m.metadata_json, m.content_json
            FROM checkpoint_memory_items AS c
            JOIN checkpoint_memory_store AS m
              ON m.run_id = c.run_id AND m.entity_hash = c.entity_hash
            WHERE c.run_id = ? AND c.checkpoint_id = ?
            ORDER BY c.position
            """,
            (run_id, checkpoint_id),
        ).fetchall()
        return [
            {
                "id": str(row["item_id"]),
                "kind": str(row["kind"]),
                "content": _json_load(row["content_json"], None),
                "metadata": _json_load(row["metadata_json"], {}),
                "ts": float(row["ts"]),
            }
            for row in rows
        ]

    def _load_checkpoint_artifacts(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        checkpoint_id: str,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT a.artifact_id, a.name, a.kind, a.mime_type, a.uri, a.metadata_json, a.content_blob
            FROM checkpoint_artifacts AS c
            JOIN checkpoint_artifact_store AS a
              ON a.run_id = c.run_id AND a.entity_hash = c.entity_hash
            WHERE c.run_id = ? AND c.checkpoint_id = ?
            ORDER BY c.position
            """,
            (run_id, checkpoint_id),
        ).fetchall()
        artifacts: list[dict[str, Any]] = []
        for row in rows:
            content_blob = row["content_blob"]
            content_json = content_blob.decode("utf-8") if isinstance(content_blob, bytes) else content_blob
            artifacts.append(
                {
                    "id": str(row["artifact_id"]),
                    "name": str(row["name"]),
                    "kind": str(row["kind"]),
                    "mime_type": str(row["mime_type"]),
                    "uri": str(row["uri"]),
                    "content": _json_load(content_json, None),
                    "metadata": _json_load(row["metadata_json"], {}),
                }
            )
        return artifacts

    def _load_checkpoint_steps(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        checkpoint_id: str,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT s.step_id, s.node_id, s.inputs_json, s.output_json, s.usage_json, s.duration_ms
            FROM checkpoint_steps AS c
            JOIN checkpoint_step_store AS s
              ON s.run_id = c.run_id AND s.entity_hash = c.entity_hash
            WHERE c.run_id = ? AND c.checkpoint_id = ?
            ORDER BY c.position
            """,
            (run_id, checkpoint_id),
        ).fetchall()
        return [
            {
                "id": str(row["step_id"]),
                "node_id": str(row["node_id"]),
                "inputs": _json_load(row["inputs_json"], {}),
                "output": _json_load(row["output_json"], {}),
                "usage": _json_load(row["usage_json"], {}),
                "duration_ms": int(row["duration_ms"]),
                "events": [],
            }
            for row in rows
        ]

    def _attach_checkpoint_step_events(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        checkpoint_id: str,
        steps: list[dict[str, Any]],
    ) -> None:
        by_step_id = {str(step["id"]): step for step in steps}
        rows = conn.execute(
            """
            SELECT step_id, node_id, kind, ts, payload_json
            FROM checkpoint_events
            WHERE run_id = ? AND checkpoint_id = ? AND scope = 'step'
            ORDER BY position
            """,
            (run_id, checkpoint_id),
        ).fetchall()
        for row in rows:
            step = by_step_id.get(str(row["step_id"]))
            if step is None:
                continue
            step["events"].append(_event_from_row(row, run_id))

    def _load_checkpoint_run_events(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        checkpoint_id: str,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT step_id, node_id, kind, ts, payload_json
            FROM checkpoint_events
            WHERE run_id = ? AND checkpoint_id = ? AND scope = 'run'
            ORDER BY position
            """,
            (run_id, checkpoint_id),
        ).fetchall()
        return [_event_from_row(row, run_id) for row in rows]

    def _load_memory_items(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT item_id, kind, ts, metadata_json, content_json
            FROM memory_items
            WHERE run_id = ?
            ORDER BY position
        """
        params: tuple[Any, ...] = (run_id,)
        if limit is not None:
            sql += " LIMIT ?"
            params = (run_id, limit)
        rows = conn.execute(sql, params).fetchall()
        return [
            {
                "id": str(row["item_id"]),
                "kind": str(row["kind"]),
                "content": _json_load(row["content_json"], None),
                "metadata": _json_load(row["metadata_json"], {}),
                "ts": float(row["ts"]),
            }
            for row in rows
        ]

    def _append_new_memory_items(self, conn: sqlite3.Connection, run: Run) -> None:
        existing = {
            str(row["item_id"])
            for row in conn.execute("SELECT item_id FROM memory_items WHERE run_id = ?", (run.id,)).fetchall()
        }
        for position, item in enumerate(run.memory.items()):
            if item.id in existing:
                continue
            encoded = _encode_memory_item(item)
            conn.execute(
                """
                INSERT INTO memory_items (
                    run_id, position, item_id, kind, ts, metadata_json, content_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id,
                    position,
                    encoded["id"],
                    str(encoded.get("kind", "")),
                    float(encoded.get("ts", 0.0)),
                    _json_dump(encoded.get("metadata") or {}),
                    _json_dump(encoded.get("content")),
                ),
            )

    def _save_artifacts(self, conn: sqlite3.Connection, snapshot: RunSnapshot) -> None:
        artifact_ids: list[str] = []
        for artifact in snapshot.artifacts:
            artifact_id = str(artifact["id"])
            artifact_ids.append(artifact_id)
            position = len(artifact_ids) - 1
            conn.execute(
                """
                INSERT INTO artifacts (
                    run_id, position, artifact_id, name, kind, mime_type, uri, metadata_json, content_blob
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, artifact_id) DO UPDATE SET
                    position=excluded.position,
                    name=excluded.name,
                    kind=excluded.kind,
                    mime_type=excluded.mime_type,
                    uri=excluded.uri,
                    metadata_json=excluded.metadata_json,
                    content_blob=excluded.content_blob
                """,
                (
                    snapshot.run_id,
                    position,
                    artifact_id,
                    str(artifact.get("name", "")),
                    str(artifact.get("kind", "file")),
                    str(artifact.get("mime_type", "")),
                    str(artifact.get("uri", "")),
                    _json_dump(artifact.get("metadata") or {}),
                    _json_dump(artifact.get("content")).encode("utf-8"),
                ),
            )
        self._delete_missing(conn, "artifacts", "artifact_id", snapshot.run_id, artifact_ids)

    def _load_artifacts(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT artifact_id, name, kind, mime_type, uri, metadata_json, content_blob
            FROM artifacts
            WHERE run_id = ?
            ORDER BY position
        """
        params: tuple[Any, ...] = (run_id,)
        if limit is not None:
            sql += " LIMIT ?"
            params = (run_id, limit)
        rows = conn.execute(sql, params).fetchall()
        artifacts: list[dict[str, Any]] = []
        for row in rows:
            content_blob = row["content_blob"]
            content_json = content_blob.decode("utf-8") if isinstance(content_blob, bytes) else content_blob
            artifacts.append(
                {
                    "id": str(row["artifact_id"]),
                    "name": str(row["name"]),
                    "kind": str(row["kind"]),
                    "mime_type": str(row["mime_type"]),
                    "uri": str(row["uri"]),
                    "content": _json_load(content_json, None),
                    "metadata": _json_load(row["metadata_json"], {}),
                }
            )
        return artifacts

    def _append_new_artifacts(self, conn: sqlite3.Connection, run: Run) -> None:
        existing = {
            str(row["artifact_id"])
            for row in conn.execute("SELECT artifact_id FROM artifacts WHERE run_id = ?", (run.id,)).fetchall()
        }
        for artifact in run.artifacts.list():
            if artifact.id in existing:
                continue
            encoded = _encode_artifact(artifact)
            position = len(existing)
            conn.execute(
                """
                INSERT INTO artifacts (
                    run_id, position, artifact_id, name, kind, mime_type, uri, metadata_json, content_blob
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id,
                    position,
                    encoded["id"],
                    str(encoded.get("name", "")),
                    str(encoded.get("kind", "file")),
                    str(encoded.get("mime_type", "")),
                    str(encoded.get("uri", "")),
                    _json_dump(encoded.get("metadata") or {}),
                    _json_dump(encoded.get("content")).encode("utf-8"),
                ),
            )
            existing.add(str(encoded["id"]))

    def _save_steps(self, conn: sqlite3.Connection, snapshot: RunSnapshot) -> None:
        step_ids: list[str] = []
        for position, step in enumerate(snapshot.steps):
            step_id = str(step["id"])
            step_ids.append(step_id)
            conn.execute(
                """
                INSERT INTO steps (
                    run_id, position, step_id, node_id, inputs_json, output_json, usage_json, duration_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, step_id) DO UPDATE SET
                    position=excluded.position,
                    node_id=excluded.node_id,
                    inputs_json=excluded.inputs_json,
                    output_json=excluded.output_json,
                    usage_json=excluded.usage_json,
                    duration_ms=excluded.duration_ms
                """,
                (
                    snapshot.run_id,
                    position,
                    step_id,
                    str(step.get("node_id", "")),
                    _json_dump(step.get("inputs") or {}),
                    _json_dump(step.get("output") or {}),
                    _json_dump(step.get("usage") or {}),
                    int(step.get("duration_ms", 0)),
                ),
            )
        self._delete_missing(conn, "steps", "step_id", snapshot.run_id, step_ids)

    def _load_steps(self, conn: sqlite3.Connection, run_id: str, *, limit: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT step_id, node_id, inputs_json, output_json, usage_json, duration_ms
            FROM steps
            WHERE run_id = ?
            ORDER BY position
        """
        params: tuple[Any, ...] = (run_id,)
        if limit is not None:
            sql += " LIMIT ?"
            params = (run_id, limit)
        rows = conn.execute(sql, params).fetchall()
        return [
            {
                "id": str(row["step_id"]),
                "node_id": str(row["node_id"]),
                "inputs": _json_load(row["inputs_json"], {}),
                "output": _json_load(row["output_json"], {}),
                "usage": _json_load(row["usage_json"], {}),
                "duration_ms": int(row["duration_ms"]),
                "events": [],
            }
            for row in rows
        ]

    def _append_new_steps(self, conn: sqlite3.Connection, run: Run) -> None:
        existing = {
            str(row["step_id"])
            for row in conn.execute("SELECT step_id FROM steps WHERE run_id = ?", (run.id,))
        }
        for position, step in enumerate(run.state.steps):
            if step.id in existing:
                continue
            encoded = _encode_step(step)
            conn.execute(
                """
                INSERT INTO steps (
                    run_id, position, step_id, node_id, inputs_json, output_json, usage_json, duration_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id,
                    position,
                    encoded["id"],
                    str(encoded.get("node_id", "")),
                    _json_dump(encoded.get("inputs") or {}),
                    _json_dump(encoded.get("output") or {}),
                    _json_dump(encoded.get("usage") or {}),
                    int(encoded.get("duration_ms", 0)),
                ),
            )

    def _save_events(self, conn: sqlite3.Connection, snapshot: RunSnapshot) -> None:
        position = 0
        for step in snapshot.steps:
            for event in step.get("events", []):
                self._upsert_event(conn, snapshot.run_id, "step", position, event)
                position += 1
        self._delete_event_positions(conn, snapshot.run_id, "step", position)
        for position, event in enumerate(snapshot.events):
            self._upsert_event(conn, snapshot.run_id, "run", position, event)
        self._delete_event_positions(conn, snapshot.run_id, "run", len(snapshot.events))

    def _upsert_event(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        scope: str,
        position: int,
        event: dict[str, Any],
    ) -> None:
        conn.execute(
            """
            INSERT INTO events (run_id, scope, position, step_id, node_id, kind, ts, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, scope, position) DO UPDATE SET
                step_id=excluded.step_id,
                node_id=excluded.node_id,
                kind=excluded.kind,
                ts=excluded.ts,
                payload_json=excluded.payload_json
            """,
            (
                run_id,
                scope,
                position,
                str(event.get("step_id", "")),
                str(event.get("node_id", "")),
                str(event.get("kind", "")),
                float(event.get("ts", 0.0)),
                _json_dump(event.get("payload") or {}),
            ),
        )

    def _attach_step_events(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        steps: list[dict[str, Any]],
        *,
        limit: int | None = None,
    ) -> None:
        by_step_id = {str(step["id"]): step for step in steps}
        sql = """
            SELECT step_id, node_id, kind, ts, payload_json
            FROM events
            WHERE run_id = ? AND scope = 'step'
            ORDER BY position
        """
        params: tuple[Any, ...] = (run_id,)
        if limit is not None:
            sql += " LIMIT ?"
            params = (run_id, limit)
        rows = conn.execute(sql, params).fetchall()
        for row in rows:
            step = by_step_id.get(str(row["step_id"]))
            if step is None:
                continue
            step["events"].append(_event_from_row(row, run_id))

    def _load_run_events(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT step_id, node_id, kind, ts, payload_json
            FROM events
            WHERE run_id = ? AND scope = 'run'
            ORDER BY position
        """
        params: tuple[Any, ...] = (run_id,)
        if limit is not None:
            sql += " LIMIT ?"
            params = (run_id, limit)
        rows = conn.execute(sql, params).fetchall()
        return [_event_from_row(row, run_id) for row in rows]

    def _append_new_events(self, conn: sqlite3.Connection, run: Run) -> None:
        step_events = [event for step in run.state.steps for event in step.events]
        existing_step_events = self._event_count(conn, run.id, "step")
        for position, event in enumerate(step_events[existing_step_events:], start=existing_step_events):
            self._upsert_event(conn, run.id, "step", position, _encode_event(event))
        run_events = [event for event in run.events if not event.step_id]
        existing_run_events = self._event_count(conn, run.id, "run")
        for position, event in enumerate(run_events[existing_run_events:], start=existing_run_events):
            self._upsert_event(conn, run.id, "run", position, _encode_event(event))

    def _event_count(self, conn: sqlite3.Connection, run_id: str, scope: str) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS count FROM events WHERE run_id = ? AND scope = ?",
            (run_id, scope),
        ).fetchone()
        return int(row["count"] if row is not None else 0)

    def _delete_missing(
        self,
        conn: sqlite3.Connection,
        table: str,
        key_column: str,
        run_id: str,
        current_keys: list[str],
    ) -> None:
        if not current_keys:
            conn.execute(f"DELETE FROM {table} WHERE run_id = ?", (run_id,))
            return
        placeholders = ", ".join("?" for _ in current_keys)
        conn.execute(
            f"DELETE FROM {table} WHERE run_id = ? AND {key_column} NOT IN ({placeholders})",
            (run_id, *current_keys),
        )

    def _delete_event_positions(self, conn: sqlite3.Connection, run_id: str, scope: str, keep_before: int) -> None:
        conn.execute(
            "DELETE FROM events WHERE run_id = ? AND scope = ? AND position >= ?",
            (run_id, scope, keep_before),
        )


def _event_from_row(row: sqlite3.Row, run_id: str) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "step_id": str(row["step_id"]),
        "node_id": str(row["node_id"]),
        "kind": str(row["kind"]),
        "payload": _json_load(row["payload_json"], {}),
        "ts": float(row["ts"]),
    }


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _json_load(value: Any, default: Any) -> Any:
    if value is None:
        return default
    return json.loads(value)


def _stable_hash(value: Any) -> str:
    payload = _json_dump(_encode_value(value)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _checkpoint_kind(value: Any) -> CheckpointKind:
    kind = str(value)
    if kind not in {"turn_start", "node_boundary", "manual_save", "rollback_result"}:
        raise ValueError(f"invalid checkpoint kind: {kind!r}")
    return cast(CheckpointKind, kind)


class SQLiteToolInvocationJournal:
    def __init__(self, root: Path | str | None = None, db_name: str = "runs.sqlite3") -> None:
        if root is None:
            root = Path.home() / ".austere"
        root_path = Path(root).expanduser()
        if root_path.suffix in {".db", ".sqlite", ".sqlite3"}:
            self.db_path = root_path
        else:
            self.db_path = root_path / db_name
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def record_planned(self, record: ToolInvocationRecord) -> None:
        try:
            with self._connection() as conn:
                existing = conn.execute(
                    "SELECT status FROM tool_invocations WHERE invocation_id = ?",
                    (record.invocation_id,),
                ).fetchone()
                if existing is not None and str(existing["status"]) != ToolInvocationStatus.PLANNED.value:
                    return
                conn.execute(
                    """
                    INSERT INTO tool_invocations (
                        run_id, invocation_id, step_id, node_id, tool_call_id, batch_index, tool_name,
                        arguments_json, risk, provider, status, policy_json, approval_json, result_json,
                        attempt, created_at, updated_at, started_at, finished_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(invocation_id) DO UPDATE SET
                        run_id=excluded.run_id,
                        step_id=excluded.step_id,
                        node_id=excluded.node_id,
                        tool_call_id=excluded.tool_call_id,
                        batch_index=excluded.batch_index,
                        tool_name=excluded.tool_name,
                        arguments_json=excluded.arguments_json,
                        risk=excluded.risk,
                        provider=excluded.provider,
                        status=excluded.status,
                        policy_json=excluded.policy_json,
                        approval_json=excluded.approval_json,
                        result_json=excluded.result_json,
                        attempt=excluded.attempt,
                        updated_at=excluded.updated_at,
                        started_at=excluded.started_at,
                        finished_at=excluded.finished_at
                    """,
                    _record_params(record),
                )
                self._append_event(
                    conn,
                    record.run_id,
                    record.invocation_id,
                    record.status,
                    {"tool_name": record.tool_name},
                )
        except sqlite3.IntegrityError as exc:
            if "FOREIGN KEY" not in str(exc).upper():
                raise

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

    def record_finished(self, invocation_id: str, result: ToolResult) -> None:
        now = time.time()
        self._update(
            invocation_id,
            finished_status(result),
            result_json=_encode_tool_result(result),
            finished_at=now,
            updated_at=now,
        )

    def record_canceled(self, invocation_id: str, reason: str) -> None:
        result = ToolResult(status="denied", text=f"Tool execution was canceled: {reason}", metadata={"reason": reason})
        now = time.time()
        self._update(
            invocation_id,
            ToolInvocationStatus.CANCELED,
            result_json=_encode_tool_result(result),
            finished_at=now,
            updated_at=now,
        )

    def mark_unknown_after_crash(self, run_id: str) -> list[ToolInvocationRecord]:
        marked: list[ToolInvocationRecord] = []
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM tool_invocations
                WHERE run_id = ? AND status = ?
                ORDER BY created_at, batch_index
                """,
                (run_id, ToolInvocationStatus.STARTED.value),
            ).fetchall()
            for row in rows:
                result = ToolResult(
                    status="error",
                    text="Tool may have executed, but Austere crashed before the result was persisted.",
                    metadata={"unknown_after_crash": True},
                )
                now = time.time()
                conn.execute(
                    """
                    UPDATE tool_invocations
                    SET status = ?, result_json = ?, updated_at = ?, finished_at = ?
                    WHERE invocation_id = ?
                    """,
                    (
                        ToolInvocationStatus.UNKNOWN_AFTER_CRASH.value,
                        _json_dump(_encode_tool_result(result)),
                        now,
                        now,
                        str(row["invocation_id"]),
                    ),
                )
                self._append_event(
                    conn,
                    run_id,
                    str(row["invocation_id"]),
                    ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
                    {},
                )
                marked.append(
                    ToolInvocationRecord(
                        invocation_id=str(row["invocation_id"]),
                        run_id=str(row["run_id"]),
                        step_id=str(row["step_id"]),
                        node_id=str(row["node_id"]),
                        tool_call_id=str(row["tool_call_id"]),
                        batch_index=int(row["batch_index"]),
                        tool_name=str(row["tool_name"]),
                        arguments=_json_load(row["arguments_json"], {}) or {},
                        risk=RiskLevel(str(row["risk"])) if row["risk"] else None,
                        provider=str(row["provider"]),
                        status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
                        policy=decode_policy_result(_json_load(row["policy_json"], {})),
                        approval=decode_approval_result(_json_load(row["approval_json"], {})),
                        result=result,
                        attempt=int(row["attempt"]),
                        created_at=float(row["created_at"]),
                        updated_at=now,
                        started_at=float(row["started_at"]) if row["started_at"] is not None else None,
                        finished_at=now,
                    )
                )
        return marked

    def open_invocations(self, run_id: str) -> list[ToolInvocationRecord]:
        statuses = [
            ToolInvocationStatus.PLANNED.value,
            ToolInvocationStatus.POLICY_DECIDED.value,
            ToolInvocationStatus.APPROVAL_REQUIRED.value,
            ToolInvocationStatus.APPROVED.value,
            ToolInvocationStatus.STARTED.value,
        ]
        placeholders = ", ".join("?" for _ in statuses)
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT *
                FROM tool_invocations
                WHERE run_id = ? AND status IN ({placeholders})
                ORDER BY created_at, batch_index
                """,
                (run_id, *statuses),
            ).fetchall()
        return [_record_from_invocation_row(row) for row in rows]

    def records_for_run(self, run_id: str) -> list[ToolInvocationRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM tool_invocations
                WHERE run_id = ?
                ORDER BY created_at, batch_index
                """,
                (run_id,),
            ).fetchall()
        return [_record_from_invocation_row(row) for row in rows]

    def prune_after(self, run_id: str, *, created_after: float) -> None:
        with self._connection() as conn:
            conn.execute(
                "DELETE FROM tool_invocations WHERE run_id = ? AND created_at > ?",
                (run_id, created_after),
            )

    def get(self, invocation_id: str) -> ToolInvocationRecord | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
        return _record_from_invocation_row(row) if row is not None else None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tool_invocations (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    invocation_id TEXT PRIMARY KEY,
                    step_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    batch_index INTEGER NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    risk TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    status TEXT NOT NULL,
                    policy_json TEXT NOT NULL,
                    approval_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL
                );
                CREATE TABLE IF NOT EXISTS tool_invocation_events (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    invocation_id TEXT NOT NULL REFERENCES tool_invocations(invocation_id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    ts REAL NOT NULL,
                    PRIMARY KEY (invocation_id, position)
                );
                CREATE INDEX IF NOT EXISTS idx_tool_invocations_run_status
                    ON tool_invocations(run_id, status);
                """
            )

    def _update(self, invocation_id: str, status: ToolInvocationStatus, **fields: Any) -> None:
        if not fields:
            fields = {}
        fields.setdefault("updated_at", time.time())
        assignments = ["status = ?"]
        values: list[Any] = [status.value]
        json_fields = {"policy_json", "approval_json", "result_json"}
        for key, value in fields.items():
            assignments.append(f"{key} = ?")
            values.append(_json_dump(value) if key in json_fields else value)
        values.append(invocation_id)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT run_id FROM tool_invocations WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
            if row is None:
                return
            conn.execute(
                f"UPDATE tool_invocations SET {', '.join(assignments)} WHERE invocation_id = ?",
                tuple(values),
            )
            self._append_event(conn, str(row["run_id"]), invocation_id, status, {})

    def _append_event(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        invocation_id: str,
        status: ToolInvocationStatus,
        payload: dict[str, Any],
    ) -> None:
        row = conn.execute(
            "SELECT COUNT(*) AS count FROM tool_invocation_events WHERE invocation_id = ?",
            (invocation_id,),
        ).fetchone()
        position = int(row["count"] if row is not None else 0)
        conn.execute(
            """
            INSERT INTO tool_invocation_events (run_id, invocation_id, position, status, payload_json, ts)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, invocation_id, position, status.value, _json_dump(_encode_value(payload)), time.time()),
        )


def _record_params(record: ToolInvocationRecord) -> tuple[Any, ...]:
    return (
        record.run_id,
        record.invocation_id,
        record.step_id,
        record.node_id,
        record.tool_call_id,
        record.batch_index,
        record.tool_name,
        _json_dump(_encode_value(record.arguments)),
        record.risk.value if record.risk is not None else "",
        record.provider,
        record.status.value,
        _json_dump(encode_policy_result(record.policy)),
        _json_dump(encode_approval_result(record.approval)),
        _json_dump(_encode_tool_result(record.result)) if record.result is not None else _json_dump({}),
        record.attempt,
        record.created_at,
        record.updated_at,
        record.started_at,
        record.finished_at,
    )


def _record_from_invocation_row(row: sqlite3.Row) -> ToolInvocationRecord:
    risk_value = str(row["risk"] or "")
    return ToolInvocationRecord(
        invocation_id=str(row["invocation_id"]),
        run_id=str(row["run_id"]),
        step_id=str(row["step_id"]),
        node_id=str(row["node_id"]),
        tool_call_id=str(row["tool_call_id"]),
        batch_index=int(row["batch_index"]),
        tool_name=str(row["tool_name"]),
        arguments=_json_load(row["arguments_json"], {}) or {},
        risk=RiskLevel(risk_value) if risk_value else None,
        provider=str(row["provider"]),
        status=ToolInvocationStatus(str(row["status"])),
        policy=decode_policy_result(_json_load(row["policy_json"], {})),
        approval=decode_approval_result(_json_load(row["approval_json"], {})),
        result=_decode_optional_tool_result(_json_load(row["result_json"], {})),
        attempt=int(row["attempt"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        started_at=float(row["started_at"]) if row["started_at"] is not None else None,
        finished_at=float(row["finished_at"]) if row["finished_at"] is not None else None,
    )


def _decode_optional_tool_result(data: dict[str, Any]) -> ToolResult | None:
    if not data:
        return None
    return _decode_tool_result(data)


def _status_from_state(state: dict[str, Any]) -> str:
    data = state.get("data") or {}
    if state.get("done"):
        return "done"
    if bool(data.get("awaiting_human")) and not bool(data.get("human_input_ready")):
        return "waiting"
    return "incomplete"


def _workspaces_from_metadata(metadata: dict[str, Any]) -> tuple[str, ...]:
    workspaces = metadata.get("workspaces")
    if isinstance(workspaces, list) and workspaces:
        return tuple(str(path) for path in workspaces)
    cwd = metadata.get("cwd")
    if isinstance(cwd, str):
        return (cwd,)
    return ()


def _summary_from_run(run: Run) -> str:
    items = list(run.memory.items())
    for item in reversed(items):
        if item.kind == ItemKind.SUMMARY:
            return _compact_text(str(item.content or ""))
    for item in items:
        if item.kind != ItemKind.MESSAGE:
            continue
        content = item.content
        if not isinstance(content, dict) or content.get("role") != "user":
            continue
        text = content.get("content")
        if isinstance(text, str) and text.strip():
            return _compact_text(text)
    return ""
