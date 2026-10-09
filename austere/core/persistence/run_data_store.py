from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from austere.core.orchestration.metadata import GraphMetadata
from austere.core.persistence.checkpoint import CheckpointKind, RunCheckpoint, RunCheckpointRecord, WorkspaceMutation
from austere.core.persistence.codec import (
    _decode_instruction_bundle,
    _decode_tool_result,
    _encode_artifact,
    _encode_event,
    _encode_history_item,
    _encode_instruction_bundle,
    _encode_run_state,
    _encode_step,
    _encode_tool_result,
    _encode_value,
)
from austere.core.persistence.errors import SnapshotVersionError
from austere.core.persistence.event_policy import is_durable_event
from austere.core.persistence.object_store import ContentObjectStore
from austere.core.persistence.snapshot import (
    SNAPSHOT_SCHEMA_VERSION,
    RunSnapshot,
    SnapshotGraph,
)
from austere.core.persistence.store import (
    _decode_workspace_mutation,
    _encode_workspace_mutation,
    validate_run_id,
)
from austere.core.runtime.run import Run
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import ToolResult, ToolTermination, ToolTerminationKind
from austere.core.tools.flow.journal import (
    ToolInvocationRecord,
    ToolInvocationStatus,
    decode_approval_result,
    decode_policy_result,
    encode_approval_result,
    encode_policy_result,
)

if TYPE_CHECKING:
    # 仅注解用途；模块级急切导入会依赖包外导入顺序，见 snapshot.py 的注释。
    from austere.core.instructions import InstructionBundle


class RunDataStore:
    def __init__(self, run_dir: Path, run_id: str, *, create: bool = True) -> None:
        validate_run_id(run_id)
        self.run_dir = run_dir
        self.run_id = run_id
        self.db_path = run_dir / "run.sqlite3"
        self.objects = ContentObjectStore(run_dir / "objects", create=create)
        if create:
            run_dir.mkdir(parents=True, exist_ok=True)
            self._init_db()
        elif not self.db_path.exists():
            raise FileNotFoundError(self.db_path)

    @classmethod
    def open_existing(cls, run_dir: Path, run_id: str) -> RunDataStore:
        return cls(run_dir, run_id, create=False)

    def save_snapshot(self, snapshot: RunSnapshot) -> int:
        with self._connection() as conn:
            self._guard_write(conn)
            self._write_snapshot(conn, snapshot)
            return self._projection_saved(conn)

    def _write_snapshot(self, conn: sqlite3.Connection, snapshot: RunSnapshot) -> None:
        self._upsert_meta(
            conn,
            run_id=snapshot.run_id,
            graph_name=snapshot.graph.name,
            graph_version=snapshot.graph.version,
            graph_metadata=snapshot.graph.metadata,
            runtime_instructions=snapshot.runtime_instructions,
            created_at=snapshot.created_at,
            updated_at=snapshot.updated_at,
        )
        state_hash = self._upsert_state(conn, snapshot.state)
        self._set_current_state(conn, state_hash)
        self._replace_current_refs(
            conn,
            snapshot.history,
            snapshot.artifacts,
            snapshot.steps,
            _snapshot_events_with_step_scope(snapshot),
        )

    def save_run_projection(
        self,
        run: Run,
        *,
        graph_name: str,
        graph_version: int,
        graph_metadata: GraphMetadata,
        created_at: float,
        updated_at: float,
        runtime_instructions: InstructionBundle | None = None,
    ) -> int:
        with self._connection() as conn:
            self._guard_write(conn)
            self._upsert_meta(
                conn,
                run_id=run.id,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=graph_metadata,
                runtime_instructions=runtime_instructions,
                created_at=created_at,
                updated_at=updated_at,
            )
            state_hash = self._upsert_state(conn, _encode_run_state(run.state))
            self._set_current_state(conn, state_hash)
            history = [_encode_history_item(item) for item in run.history.items()]
            artifacts = [_encode_artifact(artifact, include_exempt_content=True) for artifact in run.artifacts.list()]
            steps = [_encode_step(step, input_mode="metadata") for step in run.state.steps]
            events = self._encoded_durable_events_from_run(run)
            self._replace_current_refs(conn, history, artifacts, steps, events)
            return self._projection_saved(conn)

    def _projection_saved(self, conn: sqlite3.Connection) -> int:
        from austere.core.persistence.rollback_sqlite import mark_index_dirty

        mark_index_dirty(conn)
        return int(conn.execute("SELECT revision FROM rollback_guard WHERE id=1").fetchone()[0])

    def load_snapshot(self) -> RunSnapshot:
        with self._connection() as conn:
            conn.execute("BEGIN")
            return self._load_snapshot(conn)

    def _load_snapshot(self, conn: sqlite3.Connection) -> RunSnapshot:
        meta = self._meta_row(conn)
        schema_version = int(meta["schema_version"])
        if schema_version != SNAPSHOT_SCHEMA_VERSION:
            raise SnapshotVersionError(f"unsupported snapshot schema version: {schema_version}")
        state_hash = self._current_state_hash(conn)
        state_row = conn.execute("SELECT state_json FROM state_entities WHERE entity_hash=?", (state_hash,)).fetchone()
        history = self._load_ref_entities(conn, "current_history_refs", self._history_from_row)
        artifacts = self._load_ref_entities(conn, "current_artifact_refs", self._artifact_from_row)
        steps = self._load_ref_entities(conn, "current_step_refs", self._step_from_row)
        self._attach_events(conn, "current_event_refs", steps)
        events = self._load_events(conn, "current_event_refs", scope="run")
        runtime_instructions = self._load_runtime_instructions(conn, meta["runtime_instructions_hash"])
        return RunSnapshot(
            schema_version=schema_version,
            run_id=self.run_id,
            graph=SnapshotGraph(
                name=str(meta["graph_name"]),
                version=int(meta["graph_version"]),
                metadata=GraphMetadata.from_dict(_json_load(meta["graph_metadata_json"], {}) or {}),
            ),
            created_at=float(meta["created_at"]),
            updated_at=float(meta["updated_at"]),
            state=_json_load(state_row["state_json"], {}) if state_row is not None else {},
            history=history,
            artifacts=artifacts,
            steps=steps,
            events=events,
            runtime_instructions=runtime_instructions,
        )

    def save_run_checkpoint(self, checkpoint: RunCheckpoint) -> None:
        with self._connection() as conn:
            self._guard_write(conn)
            self._write_checkpoint(conn, checkpoint)

    def _write_checkpoint(self, conn: sqlite3.Connection, checkpoint: RunCheckpoint) -> None:
        state_hash = self._upsert_state(conn, checkpoint.snapshot.state)
        self._upsert_checkpoint_row(
            conn,
            checkpoint_id=checkpoint.checkpoint_id,
            sequence=checkpoint.sequence,
            kind=checkpoint.kind,
            created_at=checkpoint.created_at,
            summary=checkpoint.summary,
            graph_name=checkpoint.snapshot.graph.name,
            graph_version=checkpoint.snapshot.graph.version,
            graph_metadata=checkpoint.graph_metadata,
            snapshot_graph_metadata=checkpoint.snapshot.graph.metadata,
            snapshot_runtime_instructions=checkpoint.snapshot.runtime_instructions,
            snapshot_created_at=checkpoint.snapshot.created_at,
            snapshot_updated_at=checkpoint.snapshot.updated_at,
            state_hash=state_hash,
        )
        self._replace_checkpoint_refs(
            conn,
            checkpoint.checkpoint_id,
            checkpoint.snapshot.history,
            checkpoint.snapshot.artifacts,
            checkpoint.snapshot.steps,
            _snapshot_events_with_step_scope(checkpoint.snapshot),
        )

    def save_run_checkpoint_marker(
        self,
        run: Run,
        *,
        checkpoint_id: str,
        sequence: int,
        kind: CheckpointKind,
        graph_name: str,
        graph_version: int,
        graph_metadata: GraphMetadata,
        summary: str,
        created_at: float,
        snapshot_created_at: float,
        runtime_instructions: InstructionBundle | None = None,
    ) -> RunCheckpointRecord:
        with self._connection() as conn:
            self._guard_write(conn)
            state_hash = self._upsert_state(conn, _encode_run_state(run.state))
            self._upsert_checkpoint_row(
                conn,
                checkpoint_id=checkpoint_id,
                sequence=sequence,
                kind=kind,
                created_at=created_at,
                summary=summary,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=graph_metadata,
                snapshot_graph_metadata=graph_metadata,
                snapshot_runtime_instructions=runtime_instructions,
                snapshot_created_at=snapshot_created_at,
                snapshot_updated_at=created_at,
                state_hash=state_hash,
            )
            history = [_encode_history_item(item) for item in run.history.items()]
            artifacts = [_encode_artifact(artifact, include_exempt_content=True) for artifact in run.artifacts.list()]
            steps = [_encode_step(step, input_mode="metadata") for step in run.state.steps]
            events = self._encoded_durable_events_from_run(run)
            self._replace_checkpoint_refs(conn, checkpoint_id, history, artifacts, steps, events)
        return RunCheckpointRecord(
            checkpoint_id=checkpoint_id,
            run_id=run.id,
            sequence=sequence,
            kind=kind,
            graph_metadata=graph_metadata,
            summary=summary,
            created_at=created_at,
        )

    def list_run_checkpoints(self) -> list[RunCheckpointRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT checkpoint_id, sequence, kind, created_at, summary, graph_metadata_json
                FROM run_checkpoints
                ORDER BY sequence
                """
            ).fetchall()
        return [
            RunCheckpointRecord(
                checkpoint_id=str(row["checkpoint_id"]),
                run_id=self.run_id,
                sequence=int(row["sequence"]),
                kind=_checkpoint_kind(row["kind"]),
                graph_metadata=GraphMetadata.from_dict(_json_load(row["graph_metadata_json"], {}) or {}),
                summary=str(row["summary"] or ""),
                created_at=float(row["created_at"]),
            )
            for row in rows
        ]

    def load_run_checkpoint(self, checkpoint_id: str) -> RunCheckpoint:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM run_checkpoints WHERE checkpoint_id = ?", (checkpoint_id,)).fetchone()
            if row is None:
                raise FileNotFoundError(checkpoint_id)
            history = self._load_ref_entities(
                conn, "checkpoint_history_refs", self._history_from_row, checkpoint_id=checkpoint_id
            )
            artifacts = self._load_ref_entities(
                conn, "checkpoint_artifact_refs", self._artifact_from_row, checkpoint_id=checkpoint_id
            )
            steps = self._load_ref_entities(
                conn,
                "checkpoint_step_refs",
                self._step_from_row,
                checkpoint_id=checkpoint_id,
            )
            self._attach_events(conn, "checkpoint_event_refs", steps, checkpoint_id=checkpoint_id)
            events = self._load_events(conn, "checkpoint_event_refs", scope="run", checkpoint_id=checkpoint_id)
            runtime_instructions = self._load_runtime_instructions(conn, row["snapshot_runtime_instructions_hash"])
        snapshot = RunSnapshot(
            schema_version=SNAPSHOT_SCHEMA_VERSION,
            run_id=self.run_id,
            graph=SnapshotGraph(
                name=str(row["graph_name"]),
                version=int(row["graph_version"]),
                metadata=GraphMetadata.from_dict(_json_load(row["snapshot_graph_metadata_json"], {}) or {}),
            ),
            created_at=float(row["snapshot_created_at"]),
            updated_at=float(row["snapshot_updated_at"]),
            state=self._load_state_by_hash(str(row["state_hash"])),
            history=history,
            artifacts=artifacts,
            steps=steps,
            events=events,
            runtime_instructions=runtime_instructions,
        )
        return RunCheckpoint(
            checkpoint_id=checkpoint_id,
            run_id=self.run_id,
            sequence=int(row["sequence"]),
            kind=_checkpoint_kind(row["kind"]),
            snapshot=snapshot,
            graph_metadata=GraphMetadata.from_dict(_json_load(row["graph_metadata_json"], {}) or {}),
            summary=str(row["summary"] or ""),
            created_at=float(row["created_at"]),
        )

    def next_checkpoint_sequence(self) -> int:
        with self._connection() as conn:
            row = conn.execute("SELECT COALESCE(MAX(sequence), 0) + 1 AS next_sequence FROM run_checkpoints").fetchone()
        return int(row["next_sequence"] if row is not None else 1)

    def record_workspace_mutation(self, mutation: WorkspaceMutation) -> None:
        with self._connection() as conn:
            self._guard_write(conn)
            conn.execute(
                """
                INSERT INTO workspace_mutations (
                    mutation_id, checkpoint_id, step_id, invocation_id, tool_name, operations_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mutation_id) DO NOTHING
                """,
                (
                    mutation.mutation_id,
                    mutation.checkpoint_id,
                    mutation.step_id,
                    mutation.invocation_id,
                    mutation.tool_name,
                    _json_dump(_encode_workspace_mutation(mutation)),
                    mutation.created_at,
                ),
            )

    def list_workspace_mutations(self, *, after_sequence: int = -1, strict: bool = False) -> list[WorkspaceMutation]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT m.operations_json
                FROM workspace_mutations AS m
                JOIN run_checkpoints AS c ON c.checkpoint_id = m.checkpoint_id
                WHERE c.sequence >= ?
                ORDER BY m.created_at
                """,
                (after_sequence,),
            ).fetchall()
        mutations: list[WorkspaceMutation] = []
        for row in rows:
            try:
                mutations.append(_decode_workspace_mutation(_json_load(row["operations_json"], {})))
            except Exception:
                if strict:
                    raise
                continue
        return mutations

    def prune_rollback_history(self, *, from_sequence: int) -> None:
        with self._connection() as conn:
            self._guard_write(conn)
            conn.execute(
                """
                DELETE FROM workspace_mutations
                WHERE checkpoint_id IN (
                    SELECT checkpoint_id FROM run_checkpoints WHERE sequence >= ?
                )
                """,
                (from_sequence,),
            )
            conn.execute("DELETE FROM run_checkpoints WHERE sequence > ?", (from_sequence,))
            self._delete_orphan_entities(conn)
        self.gc_objects()

    def compact(self) -> None:
        with self._connection() as conn:
            self._delete_orphan_entities(conn)
        self.gc_objects()
        conn = self._connect()
        try:
            conn.execute("PRAGMA optimize")
            conn.commit()
            conn.execute("VACUUM")
        finally:
            conn.close()

    def gc_objects(self) -> None:
        with self._connection() as conn:
            rows = conn.execute("SELECT content_hash FROM artifact_entities WHERE content_hash != ''").fetchall()
        self.objects.gc({str(row["content_hash"]) for row in rows})

    def record_planned(self, record: ToolInvocationRecord) -> None:
        with self._connection() as conn:
            self._guard_write(conn)
            existing = conn.execute(
                "SELECT status FROM tool_invocations WHERE invocation_id = ?",
                (record.invocation_id,),
            ).fetchone()
            if existing is not None and str(existing["status"]) != ToolInvocationStatus.PLANNED.value:
                return
            conn.execute(
                """
                INSERT INTO tool_invocations (
                    invocation_id, step_id, node_id, tool_call_id, batch_index, tool_name,
                    arguments_json, risk, provider, status, policy_json, approval_json, result_json,
                    continue_batch, continue_graph, attempt, created_at, updated_at, started_at, finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(invocation_id) DO UPDATE SET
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
                    continue_batch=excluded.continue_batch,
                    continue_graph=excluded.continue_graph,
                    attempt=excluded.attempt,
                    updated_at=excluded.updated_at,
                    started_at=excluded.started_at,
                    finished_at=excluded.finished_at
                """,
                _record_params(record),
            )
            self._append_invocation_event(conn, record.invocation_id, record.status, {"tool_name": record.tool_name})

    def update_invocation(self, invocation_id: str, status: ToolInvocationStatus, **fields: Any) -> None:
        fields.setdefault("updated_at", time.time())
        assignments = ["status = ?"]
        values: list[Any] = [status.value]
        json_fields = {"policy_json", "approval_json", "result_json"}
        for key, value in fields.items():
            assignments.append(f"{key} = ?")
            values.append(_json_dump(value) if key in json_fields else value)
        values.append(invocation_id)
        with self._connection() as conn:
            self._guard_write(conn)
            row = conn.execute(
                "SELECT 1 FROM tool_invocations WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
            if row is None:
                return
            conn.execute(f"UPDATE tool_invocations SET {', '.join(assignments)} WHERE invocation_id = ?", tuple(values))
            self._append_invocation_event(conn, invocation_id, status, {})

    def mark_unknown_after_crash(self) -> list[ToolInvocationRecord]:
        marked: list[ToolInvocationRecord] = []
        with self._connection() as conn:
            self._guard_write(conn)
            rows = conn.execute(
                "SELECT * FROM tool_invocations WHERE status = ? ORDER BY created_at, batch_index",
                (ToolInvocationStatus.STARTED.value,),
            ).fetchall()
            for row in rows:
                result = ToolResult(
                    status="error",
                    text="Tool may have executed, but Austere crashed before the result was persisted.",
                    termination=ToolTermination(kind=ToolTerminationKind.UNKNOWN_AFTER_CRASH),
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
                self._append_invocation_event(
                    conn,
                    str(row["invocation_id"]),
                    ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
                    {},
                )
                marked.append(
                    _record_from_invocation_row(
                        row,
                        self.run_id,
                        status=ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
                        result=result,
                        updated_at=now,
                        finished_at=now,
                    )
                )
        return marked

    def open_invocations(self) -> list[ToolInvocationRecord]:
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
                f"SELECT * FROM tool_invocations WHERE status IN ({placeholders}) ORDER BY created_at, batch_index",
                tuple(statuses),
            ).fetchall()
        return [_record_from_invocation_row(row, self.run_id) for row in rows]

    def invocation_records(self) -> list[ToolInvocationRecord]:
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM tool_invocations ORDER BY created_at, batch_index").fetchall()
        return [_record_from_invocation_row(row, self.run_id) for row in rows]

    def get_invocation(self, invocation_id: str) -> ToolInvocationRecord | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM tool_invocations WHERE invocation_id = ?", (invocation_id,)).fetchone()
        return _record_from_invocation_row(row, self.run_id) if row is not None else None

    def prune_invocations_after(self, *, created_after: float) -> None:
        with self._connection() as conn:
            self._guard_write(conn)
            conn.execute("DELETE FROM tool_invocations WHERE created_at > ?", (created_after,))

    def _replace_current_refs(
        self,
        conn: sqlite3.Connection,
        history: list[dict[str, Any]],
        artifacts: list[dict[str, Any]],
        steps: list[dict[str, Any]],
        events: list[dict[str, Any]],
    ) -> None:
        for table in ("current_event_refs", "current_step_refs", "current_artifact_refs", "current_history_refs"):
            conn.execute(f"DELETE FROM {table}")
        self._insert_refs(conn, "current_history_refs", history, self._upsert_history_entity, "item_id")
        self._insert_refs(conn, "current_artifact_refs", artifacts, self._upsert_artifact_entity, "artifact_id")
        self._insert_refs(
            conn,
            "current_step_refs",
            [_sqlite_step_dict(step) for step in steps],
            self._upsert_step_entity,
            "step_id",
        )
        self._insert_event_refs(conn, "current_event_refs", events)

    def _replace_checkpoint_refs(
        self,
        conn: sqlite3.Connection,
        checkpoint_id: str,
        history: list[dict[str, Any]],
        artifacts: list[dict[str, Any]],
        steps: list[dict[str, Any]],
        events: list[dict[str, Any]],
    ) -> None:
        for table in (
            "checkpoint_event_refs",
            "checkpoint_step_refs",
            "checkpoint_artifact_refs",
            "checkpoint_history_refs",
        ):
            conn.execute(f"DELETE FROM {table} WHERE checkpoint_id = ?", (checkpoint_id,))
        self._insert_refs(
            conn,
            "checkpoint_history_refs",
            history,
            self._upsert_history_entity,
            "item_id",
            checkpoint_id=checkpoint_id,
        )
        self._insert_refs(
            conn,
            "checkpoint_artifact_refs",
            artifacts,
            self._upsert_artifact_entity,
            "artifact_id",
            checkpoint_id=checkpoint_id,
        )
        self._insert_refs(
            conn,
            "checkpoint_step_refs",
            [_sqlite_step_dict(step) for step in steps],
            self._upsert_step_entity,
            "step_id",
            checkpoint_id=checkpoint_id,
        )
        self._insert_event_refs(conn, "checkpoint_event_refs", events, checkpoint_id=checkpoint_id)

    def _insert_refs(
        self,
        conn: sqlite3.Connection,
        table: str,
        values: list[dict[str, Any]],
        upsert,
        id_key: str,
        *,
        checkpoint_id: str | None = None,
    ) -> None:
        id_column = {"item_id": "item_id", "artifact_id": "artifact_id", "step_id": "step_id"}[id_key]
        for position, value in enumerate(values):
            entity_hash = upsert(conn, value)
            entity_id = str(value["id"])
            if checkpoint_id is None:
                conn.execute(
                    f"INSERT INTO {table} (position, {id_column}, entity_hash) VALUES (?, ?, ?)",
                    (position, entity_id, entity_hash),
                )
            else:
                conn.execute(
                    f"INSERT INTO {table} (checkpoint_id, position, {id_column}, entity_hash) VALUES (?, ?, ?, ?)",
                    (checkpoint_id, position, entity_id, entity_hash),
                )

    def _insert_event_refs(
        self,
        conn: sqlite3.Connection,
        table: str,
        events: list[dict[str, Any]],
        *,
        checkpoint_id: str | None = None,
    ) -> None:
        position_by_scope = {"step": 0, "run": 0}
        for event in events:
            if not is_durable_event(event):
                continue
            scope = "step" if str(event.get("step_id", "")) else "run"
            position = position_by_scope[scope]
            position_by_scope[scope] += 1
            entity_hash = self._upsert_event_entity(conn, event)
            if checkpoint_id is None:
                conn.execute(
                    f"INSERT INTO {table} (scope, position, entity_hash) VALUES (?, ?, ?)",
                    (scope, position, entity_hash),
                )
            else:
                conn.execute(
                    f"INSERT INTO {table} (checkpoint_id, scope, position, entity_hash) VALUES (?, ?, ?, ?)",
                    (checkpoint_id, scope, position, entity_hash),
                )

    def _upsert_meta(self, conn: sqlite3.Connection, **values: Any) -> None:
        conn.execute(
            """
            INSERT INTO run_meta (
                run_id, schema_version, graph_name, graph_version, graph_metadata_json,
                runtime_instructions_hash, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                schema_version=excluded.schema_version,
                graph_name=excluded.graph_name,
                graph_version=excluded.graph_version,
                graph_metadata_json=excluded.graph_metadata_json,
                runtime_instructions_hash=excluded.runtime_instructions_hash,
                created_at=excluded.created_at,
                updated_at=excluded.updated_at
            """,
            (
                values["run_id"],
                SNAPSHOT_SCHEMA_VERSION,
                values["graph_name"],
                values["graph_version"],
                _json_dump(values["graph_metadata"].to_dict()),
                self._upsert_runtime_instructions(conn, values.get("runtime_instructions")),
                values["created_at"],
                values["updated_at"],
            ),
        )

    def _upsert_state(self, conn: sqlite3.Connection, state: dict[str, Any]) -> str:
        entity_hash = _stable_hash(state)
        conn.execute(
            "INSERT INTO state_entities (entity_hash, state_json) VALUES (?, ?) ON CONFLICT(entity_hash) DO NOTHING",
            (entity_hash, _json_dump(state)),
        )
        return entity_hash

    def _upsert_runtime_instructions(
        self,
        conn: sqlite3.Connection,
        bundle: InstructionBundle | None,
    ) -> str | None:
        if bundle is None:
            return None
        encoded = _encode_instruction_bundle(bundle)
        instruction_hash = _stable_hash({"kind": "runtime_instructions", "content": encoded})
        conn.execute(
            """
            INSERT INTO runtime_instruction_entities (instruction_hash, instruction_json)
            VALUES (?, ?)
            ON CONFLICT(instruction_hash) DO NOTHING
            """,
            (instruction_hash, _json_dump(encoded)),
        )
        return instruction_hash

    def _load_runtime_instructions(
        self,
        conn: sqlite3.Connection,
        instruction_hash: Any,
    ) -> InstructionBundle | None:
        if not instruction_hash:
            return None
        row = conn.execute(
            "SELECT instruction_json FROM runtime_instruction_entities WHERE instruction_hash = ?",
            (str(instruction_hash),),
        ).fetchone()
        if row is None:
            raise SnapshotVersionError(f"missing runtime instruction entity: {instruction_hash}")
        return _decode_instruction_bundle(_json_load(row["instruction_json"], {}))

    def _set_current_state(self, conn: sqlite3.Connection, state_hash: str) -> None:
        conn.execute("DELETE FROM current_state")
        conn.execute("INSERT INTO current_state (state_hash) VALUES (?)", (state_hash,))

    def _upsert_history_entity(self, conn: sqlite3.Connection, item: dict[str, Any]) -> str:
        entity_hash = _stable_hash({"kind": "history", **item})
        conn.execute(
            """
            INSERT INTO history_entities (entity_hash, item_id, kind, ts, metadata_json, content_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_hash) DO NOTHING
            """,
            (
                entity_hash,
                str(item["id"]),
                str(item.get("kind", "")),
                float(item.get("ts", 0.0)),
                _json_dump(item.get("metadata") or {}),
                _json_dump(item.get("content")),
            ),
        )
        return entity_hash

    def _upsert_artifact_entity(self, conn: sqlite3.Connection, artifact: dict[str, Any]) -> str:
        metadata = artifact.get("metadata") or {}
        content = artifact.get("content")
        if metadata.get("source") == "user_attachment" and isinstance(content, bytes):
            content_hash = self.objects.put_bytes(content)
            metadata = {**metadata, "content_encoding": "bytes"}
        else:
            content_hash = self.objects.put_json(content)
        entity = {
            "id": str(artifact["id"]),
            "name": str(artifact.get("name", "")),
            "kind": str(artifact.get("kind", "file")),
            "mime_type": str(artifact.get("mime_type", "")),
            "uri": str(artifact.get("uri", "")),
            "metadata": metadata,
            "content_hash": content_hash,
        }
        entity_hash = _stable_hash({"kind": "artifact", **entity})
        conn.execute(
            """
            INSERT INTO artifact_entities (
                entity_hash, artifact_id, name, kind, mime_type, uri, metadata_json, content_hash
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_hash) DO NOTHING
            """,
            (
                entity_hash,
                entity["id"],
                entity["name"],
                entity["kind"],
                entity["mime_type"],
                entity["uri"],
                _json_dump(entity["metadata"]),
                content_hash,
            ),
        )
        return entity_hash

    def _upsert_step_entity(self, conn: sqlite3.Connection, step: dict[str, Any]) -> str:
        entity_hash = _stable_hash({"kind": "step", **step})
        conn.execute(
            """
            INSERT INTO step_entities (
                entity_hash, step_id, node_id, inputs_json, output_json, usage_json, duration_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_hash) DO NOTHING
            """,
            (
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

    def _upsert_event_entity(self, conn: sqlite3.Connection, event: dict[str, Any]) -> str:
        entity_hash = _stable_hash({"kind": "event", **event})
        conn.execute(
            """
            INSERT INTO event_entities (entity_hash, step_id, node_id, kind, ts, payload_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_hash) DO NOTHING
            """,
            (
                entity_hash,
                str(event.get("step_id", "")),
                str(event.get("node_id", "")),
                str(event.get("kind", "")),
                float(event.get("ts", 0.0)),
                _json_dump(event.get("payload") or {}),
            ),
        )
        return entity_hash

    def _upsert_checkpoint_row(self, conn: sqlite3.Connection, **values: Any) -> None:
        conn.execute(
            """
            INSERT INTO run_checkpoints (
                checkpoint_id, sequence, kind, created_at, summary, graph_name, graph_version,
                graph_metadata_json, snapshot_graph_metadata_json, snapshot_created_at,
                snapshot_runtime_instructions_hash,
                snapshot_updated_at, state_hash
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(checkpoint_id) DO UPDATE SET
                sequence=excluded.sequence,
                kind=excluded.kind,
                created_at=excluded.created_at,
                summary=excluded.summary,
                graph_name=excluded.graph_name,
                graph_version=excluded.graph_version,
                graph_metadata_json=excluded.graph_metadata_json,
                snapshot_graph_metadata_json=excluded.snapshot_graph_metadata_json,
                snapshot_created_at=excluded.snapshot_created_at,
                snapshot_runtime_instructions_hash=excluded.snapshot_runtime_instructions_hash,
                snapshot_updated_at=excluded.snapshot_updated_at,
                state_hash=excluded.state_hash
            """,
            (
                values["checkpoint_id"],
                values["sequence"],
                values["kind"],
                values["created_at"],
                values["summary"],
                values["graph_name"],
                values["graph_version"],
                _json_dump(values["graph_metadata"].to_dict()),
                _json_dump(values["snapshot_graph_metadata"].to_dict()),
                values["snapshot_created_at"],
                self._upsert_runtime_instructions(conn, values.get("snapshot_runtime_instructions")),
                values["snapshot_updated_at"],
                values["state_hash"],
            ),
        )

    def _load_ref_entities(
        self,
        conn: sqlite3.Connection,
        table: str,
        decode,
        *,
        checkpoint_id: str | None = None,
    ) -> list[dict[str, Any]]:
        entity_table = {
            "current_history_refs": "history_entities",
            "checkpoint_history_refs": "history_entities",
            "current_artifact_refs": "artifact_entities",
            "checkpoint_artifact_refs": "artifact_entities",
            "current_step_refs": "step_entities",
            "checkpoint_step_refs": "step_entities",
        }[table]
        where = ""
        params: tuple[Any, ...] = ()
        if checkpoint_id is not None:
            where = "WHERE r.checkpoint_id = ?"
            params = (checkpoint_id,)
        rows = conn.execute(
            f"""
            SELECT e.*
            FROM {table} AS r
            JOIN {entity_table} AS e ON e.entity_hash = r.entity_hash
            {where}
            ORDER BY r.position
            """,
            params,
        ).fetchall()
        return [decode(row) for row in rows]

    def _history_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["item_id"]),
            "kind": str(row["kind"]),
            "content": _json_load(row["content_json"], None),
            "metadata": _json_load(row["metadata_json"], {}),
            "ts": float(row["ts"]),
        }

    def _artifact_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        metadata = _json_load(row["metadata_json"], {})
        content_hash = str(row["content_hash"])
        if metadata.get("content_encoding") == "bytes":
            content = self.objects.read_bytes(content_hash)
        else:
            content = self.objects.read_json(content_hash)
        return {
            "id": str(row["artifact_id"]),
            "name": str(row["name"]),
            "kind": str(row["kind"]),
            "mime_type": str(row["mime_type"]),
            "uri": str(row["uri"]),
            "content": content,
            "metadata": metadata,
        }

    def _step_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["step_id"]),
            "node_id": str(row["node_id"]),
            "inputs": _json_load(row["inputs_json"], {}),
            "output": _json_load(row["output_json"], {}),
            "usage": _json_load(row["usage_json"], {}),
            "duration_ms": int(row["duration_ms"]),
            "events": [],
        }

    def _load_events(
        self,
        conn: sqlite3.Connection,
        table: str,
        *,
        scope: str,
        checkpoint_id: str | None = None,
    ) -> list[dict[str, Any]]:
        where = "WHERE r.scope = ?"
        params: tuple[Any, ...] = (scope,)
        if checkpoint_id is not None:
            where += " AND r.checkpoint_id = ?"
            params = (scope, checkpoint_id)
        rows = conn.execute(
            f"""
            SELECT e.step_id, e.node_id, e.kind, e.ts, e.payload_json
            FROM {table} AS r
            JOIN event_entities AS e ON e.entity_hash = r.entity_hash
            {where}
            ORDER BY r.position
            """,
            params,
        ).fetchall()
        return [_event_from_row(row, self.run_id) for row in rows]

    def _attach_events(
        self,
        conn: sqlite3.Connection,
        table: str,
        steps: list[dict[str, Any]],
        *,
        checkpoint_id: str | None = None,
    ) -> None:
        by_step_id = {str(step["id"]): step for step in steps}
        for event in self._load_events(conn, table, scope="step", checkpoint_id=checkpoint_id):
            step = by_step_id.get(str(event["step_id"]))
            if step is not None:
                step["events"].append(event)

    def _load_state_by_hash(self, state_hash: str) -> dict[str, Any]:
        with self._connection() as conn:
            row = conn.execute("SELECT state_json FROM state_entities WHERE entity_hash = ?", (state_hash,)).fetchone()
        return _json_load(row["state_json"], {}) if row is not None else {}

    def _current_state_hash(self, conn: sqlite3.Connection) -> str:
        row = conn.execute("SELECT state_hash FROM current_state LIMIT 1").fetchone()
        return str(row["state_hash"]) if row is not None else ""

    def _meta_row(self, conn: sqlite3.Connection) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM run_meta WHERE run_id = ?", (self.run_id,)).fetchone()
        if row is None:
            raise FileNotFoundError(self.run_id)
        return row

    def _encoded_durable_events_from_run(self, run: Run) -> list[dict[str, Any]]:
        events = [_encode_event(event) for step in run.state.steps for event in step.events]
        events.extend(_encode_event(event) for event in run.events if not event.step_id)
        return [event for event in events if is_durable_event(event)]

    def _delete_orphan_entities(self, conn: sqlite3.Connection) -> None:
        refs = {
            "history_entities": ("current_history_refs", "checkpoint_history_refs"),
            "artifact_entities": ("current_artifact_refs", "checkpoint_artifact_refs"),
            "step_entities": ("current_step_refs", "checkpoint_step_refs"),
            "event_entities": ("current_event_refs", "checkpoint_event_refs"),
        }
        for table, ref_tables in refs.items():
            clauses = " UNION ".join(f"SELECT entity_hash FROM {ref_table}" for ref_table in ref_tables)
            conn.execute(f"DELETE FROM {table} WHERE entity_hash NOT IN ({clauses})")
        conn.execute(
            """
            DELETE FROM state_entities
            WHERE entity_hash NOT IN (
                SELECT state_hash FROM current_state
                UNION
                SELECT state_hash FROM run_checkpoints
            )
            """
        )
        conn.execute(
            """
            DELETE FROM runtime_instruction_entities
            WHERE instruction_hash NOT IN (
                SELECT runtime_instructions_hash FROM run_meta WHERE runtime_instructions_hash IS NOT NULL
                UNION
                SELECT snapshot_runtime_instructions_hash
                FROM run_checkpoints
                WHERE snapshot_runtime_instructions_hash IS NOT NULL
            )
            """
        )

    def _append_invocation_event(
        self,
        conn: sqlite3.Connection,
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
            INSERT INTO tool_invocation_events (invocation_id, position, status, payload_json, ts)
            VALUES (?, ?, ?, ?, ?)
            """,
            (invocation_id, position, status.value, _json_dump(_encode_value(payload)), time.time()),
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
                self._ensure_tool_invocation_control_columns(conn)
                from austere.core.persistence.rollback_sqlite import ensure_schema

                ensure_schema(conn)
                yield conn
        finally:
            conn.close()

    def _guard_write(self, conn: sqlite3.Connection) -> None:
        from austere.core.persistence.rollback_sqlite import guard_write

        guard_write(conn)

    def _ensure_tool_invocation_control_columns(self, conn: sqlite3.Connection) -> None:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tool_invocations'"
        ).fetchone()
        if table is None:
            return
        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(tool_invocations)").fetchall()}
        if "continue_batch" not in columns:
            conn.execute("ALTER TABLE tool_invocations ADD COLUMN continue_batch INTEGER")
        if "continue_graph" not in columns:
            conn.execute("ALTER TABLE tool_invocations ADD COLUMN continue_graph INTEGER")

    def _init_db(self) -> None:
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS run_meta (
                    run_id TEXT PRIMARY KEY,
                    schema_version INTEGER NOT NULL,
                    graph_name TEXT NOT NULL,
                    graph_version INTEGER NOT NULL,
                    graph_metadata_json TEXT NOT NULL,
                    runtime_instructions_hash TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_instruction_entities (
                    instruction_hash TEXT PRIMARY KEY,
                    instruction_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS state_entities (
                    entity_hash TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS current_state (
                    state_hash TEXT NOT NULL REFERENCES state_entities(entity_hash)
                );
                CREATE TABLE IF NOT EXISTS history_entities (
                    entity_hash TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    ts REAL NOT NULL,
                    metadata_json TEXT NOT NULL,
                    content_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS artifact_entities (
                    entity_hash TEXT PRIMARY KEY,
                    artifact_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    uri TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    content_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS step_entities (
                    entity_hash TEXT PRIMARY KEY,
                    step_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    inputs_json TEXT NOT NULL,
                    output_json TEXT NOT NULL,
                    usage_json TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS event_entities (
                    entity_hash TEXT PRIMARY KEY,
                    step_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    ts REAL NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS current_history_refs (
                    position INTEGER PRIMARY KEY,
                    item_id TEXT NOT NULL,
                    entity_hash TEXT NOT NULL REFERENCES history_entities(entity_hash)
                );
                CREATE TABLE IF NOT EXISTS current_artifact_refs (
                    position INTEGER PRIMARY KEY,
                    artifact_id TEXT NOT NULL,
                    entity_hash TEXT NOT NULL REFERENCES artifact_entities(entity_hash)
                );
                CREATE TABLE IF NOT EXISTS current_step_refs (
                    position INTEGER PRIMARY KEY,
                    step_id TEXT NOT NULL,
                    entity_hash TEXT NOT NULL REFERENCES step_entities(entity_hash)
                );
                CREATE TABLE IF NOT EXISTS current_event_refs (
                    scope TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    entity_hash TEXT NOT NULL REFERENCES event_entities(entity_hash),
                    PRIMARY KEY (scope, position)
                );
                CREATE TABLE IF NOT EXISTS run_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    sequence INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    summary TEXT NOT NULL,
                    graph_name TEXT NOT NULL,
                    graph_version INTEGER NOT NULL,
                    graph_metadata_json TEXT NOT NULL,
                    snapshot_graph_metadata_json TEXT NOT NULL,
                    snapshot_created_at REAL NOT NULL,
                    snapshot_runtime_instructions_hash TEXT,
                    snapshot_updated_at REAL NOT NULL,
                    state_hash TEXT NOT NULL REFERENCES state_entities(entity_hash)
                );
                CREATE TABLE IF NOT EXISTS checkpoint_history_refs (
                    checkpoint_id TEXT NOT NULL REFERENCES run_checkpoints(checkpoint_id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    item_id TEXT NOT NULL,
                    entity_hash TEXT NOT NULL REFERENCES history_entities(entity_hash),
                    PRIMARY KEY (checkpoint_id, position)
                );
                CREATE TABLE IF NOT EXISTS checkpoint_artifact_refs (
                    checkpoint_id TEXT NOT NULL REFERENCES run_checkpoints(checkpoint_id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    artifact_id TEXT NOT NULL,
                    entity_hash TEXT NOT NULL REFERENCES artifact_entities(entity_hash),
                    PRIMARY KEY (checkpoint_id, position)
                );
                CREATE TABLE IF NOT EXISTS checkpoint_step_refs (
                    checkpoint_id TEXT NOT NULL REFERENCES run_checkpoints(checkpoint_id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    step_id TEXT NOT NULL,
                    entity_hash TEXT NOT NULL REFERENCES step_entities(entity_hash),
                    PRIMARY KEY (checkpoint_id, position)
                );
                CREATE TABLE IF NOT EXISTS checkpoint_event_refs (
                    checkpoint_id TEXT NOT NULL REFERENCES run_checkpoints(checkpoint_id) ON DELETE CASCADE,
                    scope TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    entity_hash TEXT NOT NULL REFERENCES event_entities(entity_hash),
                    PRIMARY KEY (checkpoint_id, scope, position)
                );
                CREATE TABLE IF NOT EXISTS workspace_mutations (
                    mutation_id TEXT PRIMARY KEY,
                    checkpoint_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    invocation_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    operations_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tool_invocations (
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
                    continue_batch INTEGER,
                    continue_graph INTEGER,
                    attempt INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL
                );
                CREATE TABLE IF NOT EXISTS tool_invocation_events (
                    invocation_id TEXT NOT NULL REFERENCES tool_invocations(invocation_id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    ts REAL NOT NULL,
                    PRIMARY KEY (invocation_id, position)
                );
                CREATE INDEX IF NOT EXISTS idx_checkpoints_sequence ON run_checkpoints(sequence);
                CREATE INDEX IF NOT EXISTS idx_tool_invocations_status ON tool_invocations(status);
                """
            )


def _record_params(record: ToolInvocationRecord) -> tuple[Any, ...]:
    return (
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
        _optional_bool_to_int(record.continue_batch),
        _optional_bool_to_int(record.continue_graph),
        record.attempt,
        record.created_at,
        record.updated_at,
        record.started_at,
        record.finished_at,
    )


def _record_from_invocation_row(
    row: sqlite3.Row,
    run_id: str,
    *,
    status: ToolInvocationStatus | None = None,
    result: ToolResult | None = None,
    updated_at: float | None = None,
    finished_at: float | None = None,
) -> ToolInvocationRecord:
    risk_value = str(row["risk"] or "")
    return ToolInvocationRecord(
        invocation_id=str(row["invocation_id"]),
        run_id=run_id,
        step_id=str(row["step_id"]),
        node_id=str(row["node_id"]),
        tool_call_id=str(row["tool_call_id"]),
        batch_index=int(row["batch_index"]),
        tool_name=str(row["tool_name"]),
        arguments=_json_load(row["arguments_json"], {}) or {},
        risk=RiskLevel(risk_value) if risk_value else None,
        provider=str(row["provider"]),
        status=status or ToolInvocationStatus(str(row["status"])),
        policy=decode_policy_result(_json_load(row["policy_json"], {})),
        approval=decode_approval_result(_json_load(row["approval_json"], {})),
        result=result or _decode_optional_tool_result(_json_load(row["result_json"], {})),
        continue_batch=_optional_int_to_bool(row["continue_batch"]),
        continue_graph=_optional_int_to_bool(row["continue_graph"]),
        attempt=int(row["attempt"]),
        created_at=float(row["created_at"]),
        updated_at=updated_at if updated_at is not None else float(row["updated_at"]),
        started_at=float(row["started_at"]) if row["started_at"] is not None else None,
        finished_at=(
            finished_at
            if finished_at is not None
            else (float(row["finished_at"]) if row["finished_at"] is not None else None)
        ),
    )


def _decode_optional_tool_result(data: dict[str, Any]) -> ToolResult | None:
    if not data:
        return None
    return _decode_tool_result(data)


def _optional_bool_to_int(value: bool | None) -> int | None:
    return None if value is None else int(value)


def _optional_int_to_bool(value: Any) -> bool | None:
    return None if value is None else bool(value)


def _event_from_row(row: sqlite3.Row, run_id: str) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "step_id": str(row["step_id"]),
        "node_id": str(row["node_id"]),
        "kind": str(row["kind"]),
        "payload": _json_load(row["payload_json"], {}),
        "ts": float(row["ts"]),
    }


def _snapshot_events_with_step_scope(snapshot: RunSnapshot) -> list[dict[str, Any]]:
    """Merge step-embedded events into a snapshot's event list for storage.

    ``snapshot_run`` keeps only graph-level events at the top level; the
    step-scoped ones ride inside each encoded step. SQLite step entities have
    no events column — step events survive exclusively as scope="step" event
    refs — so the snapshot save paths must surface them here, mirroring what
    ``_encoded_durable_events_from_run`` does on the run-based paths (steps
    first, then graph-level; the durable filter applies downstream).
    """
    events: list[dict[str, Any]] = [dict(event) for step in snapshot.steps for event in step.get("events", ())]
    events.extend(snapshot.events)
    return events


def _sqlite_step_dict(step: dict[str, Any]) -> dict[str, Any]:
    encoded = dict(step)
    encoded["inputs"] = _sqlite_context_window_dict(encoded.get("inputs"))
    return encoded


def _sqlite_context_window_dict(inputs: Any) -> dict[str, Any]:
    data = inputs if isinstance(inputs, dict) else {}
    calibrated = data.get("calibrated_tokens")
    return {
        "llm_messages": [],
        "llm_tools": None,
        "estimated_tokens": int(data.get("estimated_tokens") or 0),
        "estimator_version": int(data.get("estimator_version") or 0),
        "model_source": str(data.get("model_source") or ""),
        "calibrated_tokens": int(calibrated) if calibrated is not None else None,
        "truncation_report": _encode_value(data.get("truncation_report"))
        if data.get("truncation_report") is not None
        else None,
    }


def _stable_hash(value: Any) -> str:
    payload = _json_dump(_encode_value(value)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _checkpoint_kind(value: Any) -> CheckpointKind:
    kind = str(value)
    if kind not in {"turn_start", "node_boundary", "manual_save", "rollback_result"}:
        raise ValueError(f"invalid checkpoint kind: {kind!r}")
    return cast(CheckpointKind, kind)


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _json_load(value: Any, default: Any) -> Any:
    if value is None:
        return default
    return json.loads(value)
