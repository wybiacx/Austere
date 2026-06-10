from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from austere.core.context.memory_store import ItemKind
from austere.core.persistence.codec import (
    _encode_artifact,
    _encode_event,
    _encode_memory_item,
    _encode_run_state,
    _encode_step,
    _encode_value,
)
from austere.core.persistence.errors import SnapshotVersionError
from austere.core.persistence.snapshot import SNAPSHOT_SCHEMA_VERSION, RunSnapshot, SnapshotGraph
from austere.core.persistence.store import (
    RunStore,
    SavedRunRecord,
    _compact_text,
    _record_from_snapshot,
    validate_run_id,
)
from austere.core.runtime.run import Run


@dataclass
class SQLiteRunStore:
    root: Path | str = Path.home() / ".austere"
    legacy_store: RunStore | None = None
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
            self._save_memory_items(conn, snapshot)
            self._save_artifacts(conn, snapshot)
            self._save_steps(conn, snapshot)
            self._save_events(conn, snapshot)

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
        try:
            return self._load_sqlite(run_id)
        except FileNotFoundError:
            if self.legacy_store is None:
                raise
        snapshot = self.legacy_store.load(run_id)
        self.save(snapshot)
        return snapshot

    def list(self) -> list[RunSnapshot]:
        snapshots: list[RunSnapshot] = []
        sqlite_ids = self._sqlite_run_ids()
        for run_id in sorted(sqlite_ids):
            try:
                snapshots.append(self._load_sqlite(run_id))
            except (FileNotFoundError, SnapshotVersionError):
                continue
        if self.legacy_store is not None:
            for snapshot in self.legacy_store.list():
                if snapshot.run_id not in sqlite_ids:
                    snapshots.append(snapshot)
        return snapshots

    def list_records(self) -> list[SavedRunRecord]:
        records: list[SavedRunRecord] = []
        sqlite_ids: set[str] = set()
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
            sqlite_ids.add(str(row["run_id"]))
            schema_version = int(row["schema_version"])
            status = row["status"]
            error = ""
            if schema_version != SNAPSHOT_SCHEMA_VERSION:
                status = "corrupted"
                error = f"unsupported snapshot schema version: {schema_version}"
            records.append(
                SavedRunRecord(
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
            )
        if self.legacy_store is not None:
            for record in self.legacy_store.list_records():
                if record.run_id not in sqlite_ids:
                    records.append(record)
        return records

    def delete(self, run_id: str) -> None:
        validate_run_id(run_id)
        with self._connection() as conn:
            conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
        if self.legacy_store is not None:
            self.legacy_store.delete(run_id)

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
                CREATE INDEX IF NOT EXISTS idx_runs_updated_at ON runs(updated_at);
                CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
                CREATE INDEX IF NOT EXISTS idx_memory_run_position ON memory_items(run_id, position);
                CREATE INDEX IF NOT EXISTS idx_steps_run_position ON steps(run_id, position);
                CREATE INDEX IF NOT EXISTS idx_events_run_scope_position ON events(run_id, scope, position);
                """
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

    def _load_memory_items(self, conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT item_id, kind, ts, metadata_json, content_json
            FROM memory_items
            WHERE run_id = ?
            ORDER BY position
            """,
            (run_id,),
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
            conn.execute(
                """
                INSERT INTO artifacts (
                    run_id, artifact_id, name, kind, mime_type, uri, metadata_json, content_blob
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, artifact_id) DO UPDATE SET
                    name=excluded.name,
                    kind=excluded.kind,
                    mime_type=excluded.mime_type,
                    uri=excluded.uri,
                    metadata_json=excluded.metadata_json,
                    content_blob=excluded.content_blob
                """,
                (
                    snapshot.run_id,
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

    def _load_artifacts(self, conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT artifact_id, name, kind, mime_type, uri, metadata_json, content_blob
            FROM artifacts
            WHERE run_id = ?
            ORDER BY artifact_id
            """,
            (run_id,),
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

    def _append_new_artifacts(self, conn: sqlite3.Connection, run: Run) -> None:
        existing = {
            str(row["artifact_id"])
            for row in conn.execute("SELECT artifact_id FROM artifacts WHERE run_id = ?", (run.id,)).fetchall()
        }
        for artifact in run.artifacts.list():
            if artifact.id in existing:
                continue
            encoded = _encode_artifact(artifact)
            conn.execute(
                """
                INSERT INTO artifacts (
                    run_id, artifact_id, name, kind, mime_type, uri, metadata_json, content_blob
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id,
                    encoded["id"],
                    str(encoded.get("name", "")),
                    str(encoded.get("kind", "file")),
                    str(encoded.get("mime_type", "")),
                    str(encoded.get("uri", "")),
                    _json_dump(encoded.get("metadata") or {}),
                    _json_dump(encoded.get("content")).encode("utf-8"),
                ),
            )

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

    def _load_steps(self, conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT step_id, node_id, inputs_json, output_json, usage_json, duration_ms
            FROM steps
            WHERE run_id = ?
            ORDER BY position
            """,
            (run_id,),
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

    def _attach_step_events(self, conn: sqlite3.Connection, run_id: str, steps: list[dict[str, Any]]) -> None:
        by_step_id = {str(step["id"]): step for step in steps}
        rows = conn.execute(
            """
            SELECT step_id, node_id, kind, ts, payload_json
            FROM events
            WHERE run_id = ? AND scope = 'step'
            ORDER BY position
            """,
            (run_id,),
        ).fetchall()
        for row in rows:
            step = by_step_id.get(str(row["step_id"]))
            if step is None:
                continue
            step["events"].append(_event_from_row(row, run_id))

    def _load_run_events(self, conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT step_id, node_id, kind, ts, payload_json
            FROM events
            WHERE run_id = ? AND scope = 'run'
            ORDER BY position
            """,
            (run_id,),
        ).fetchall()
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
