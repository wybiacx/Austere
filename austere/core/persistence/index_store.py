from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from austere.core.orchestration.metadata import GraphMetadata
from austere.core.persistence.errors import PersistenceError
from austere.core.persistence.snapshot import SNAPSHOT_SCHEMA_VERSION
from austere.core.persistence.store import SavedRunRecord, _record_matches_workspace_keys, validate_run_id

INDEX_SCHEMA_VERSION = 2

_MONOLITHIC_TABLES = {
    "run_state",
    "history_items",
    "artifacts",
    "steps",
    "events",
    "run_checkpoints",
    "checkpoint_history_store",
    "checkpoint_events",
    "workspace_mutations",
    "tool_invocations",
}


class RunIndexStore:
    def __init__(self, root: Path | str, db_name: str = "runs.sqlite3") -> None:
        root_path = Path(root).expanduser()
        if root_path.suffix in {".db", ".sqlite", ".sqlite3"}:
            self.db_path = root_path
            self.root = root_path.parent
        else:
            self.root = root_path
            self.db_path = root_path / db_name
        self.runs_root = self.root / "runs"
        self.root.mkdir(parents=True, exist_ok=True)
        self.runs_root.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def upsert_record(
        self,
        *,
        run_id: str,
        graph_name: str,
        graph_version: int,
        graph_metadata: GraphMetadata,
        created_at: float,
        updated_at: float,
        status: str,
        current_node: str,
        workspace: str,
        workspaces: tuple[str, ...],
        summary: str,
        data_dir: Path,
        preserve_deleted: bool = False,
    ) -> None:
        validate_run_id(run_id)
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, schema_version, graph_name, graph_version, graph_metadata_json,
                    created_at, updated_at, status, current_node, workspace, workspaces_json,
                    summary, data_dir, deleted_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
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
                    data_dir=excluded.data_dir,
                    deleted_at=NULL
                WHERE NOT ? OR runs.deleted_at IS NULL
                """,
                (
                    run_id,
                    SNAPSHOT_SCHEMA_VERSION,
                    graph_name,
                    graph_version,
                    _json_dump(graph_metadata.to_dict()),
                    created_at,
                    updated_at,
                    status,
                    current_node,
                    workspace,
                    _json_dump(list(workspaces)),
                    summary,
                    str(data_dir),
                    preserve_deleted,
                ),
            )

    def existing_created_at(self, run_id: str, *, default: float) -> float:
        with self._connection() as conn:
            row = conn.execute("SELECT created_at FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return float(row["created_at"]) if row is not None else default

    def list_records(self) -> list[SavedRunRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT run_id, schema_version, graph_name, status, current_node, created_at, updated_at,
                       workspace, workspaces_json, summary, data_dir
                FROM runs
                WHERE deleted_at IS NULL
                ORDER BY updated_at
                """
            ).fetchall()
        return [self._record_from_row(row) for row in rows]

    def list_resumable_records(self, workspace_keys: tuple[str, ...], *, limit: int) -> list[SavedRunRecord]:
        if limit <= 0:
            return []
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT run_id, schema_version, graph_name, status, current_node, created_at, updated_at,
                       workspace, workspaces_json, summary, data_dir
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
        records: list[SavedRunRecord] = []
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

    def delete_record(self, run_id: str) -> None:
        validate_run_id(run_id)
        with self._connection() as conn:
            conn.execute("UPDATE runs SET deleted_at = strftime('%s','now') WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM tool_invocation_routes WHERE run_id = ?", (run_id,))

    def run_exists(self, run_id: str) -> bool:
        with self._connection() as conn:
            row = conn.execute("SELECT 1 FROM runs WHERE run_id = ? AND deleted_at IS NULL", (run_id,)).fetchone()
        return row is not None

    def run_record_exists(self, run_id: str) -> bool:
        with self._connection() as conn:
            row = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return row is not None

    def run_states(self) -> dict[str, bool]:
        """Map every indexed run ID to whether its row is a deletion tombstone."""
        with self._connection() as conn:
            rows = conn.execute("SELECT run_id, deleted_at FROM runs").fetchall()
        return {str(row["run_id"]): row["deleted_at"] is not None for row in rows}

    def record_invocation_route(self, invocation_id: str, run_id: str) -> None:
        validate_run_id(run_id)
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO tool_invocation_routes (invocation_id, run_id)
                VALUES (?, ?)
                ON CONFLICT(invocation_id) DO UPDATE SET run_id=excluded.run_id
                """,
                (invocation_id, run_id),
            )

    def invocation_run_id(self, invocation_id: str) -> str | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT run_id FROM tool_invocation_routes WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
        return str(row["run_id"]) if row is not None else None

    def compact(self) -> None:
        conn = self._connect()
        try:
            conn.execute("PRAGMA optimize")
            conn.commit()
            conn.execute("VACUUM")
        finally:
            conn.close()

    def _record_from_row(self, row: sqlite3.Row) -> SavedRunRecord:
        schema_version = int(row["schema_version"])
        status = str(row["status"])
        error = ""
        if schema_version != SNAPSHOT_SCHEMA_VERSION:
            status = "corrupted"
            error = f"unsupported snapshot schema version: {schema_version}"
        return SavedRunRecord(
            run_id=str(row["run_id"]),
            graph_name=str(row["graph_name"] or "-"),
            status=status,  # type: ignore[arg-type]
            current_node=str(row["current_node"] or "-"),
            created_at=float(row["created_at"] or 0.0),
            updated_at=float(row["updated_at"] or 0.0),
            workspace=str(row["workspace"] or ""),
            snapshot_path=Path(str(row["data_dir"])) / "run.sqlite3",
            workspaces=tuple(str(path) for path in _json_load(row["workspaces_json"], [])),
            summary=str(row["summary"] or ""),
            error=error,
        )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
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
            existing_tables = {
                str(row["name"])
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            }
            obsolete = existing_tables & _MONOLITHIC_TABLES
            if obsolete and "austere_index_metadata" not in existing_tables:
                raise PersistenceError(
                    "obsolete SQLite run store schema: monolithic data tables are no longer supported; "
                    "checkpoint count markers and snapshot_json layouts require a fresh --run-store-path or migration"
                )
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS austere_index_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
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
                    data_dir TEXT NOT NULL,
                    deleted_at REAL
                );
                CREATE TABLE IF NOT EXISTS tool_invocation_routes (
                    invocation_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_updated_at ON runs(updated_at);
                CREATE INDEX IF NOT EXISTS idx_runs_status_updated_at ON runs(status, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_routes_run ON tool_invocation_routes(run_id);
                """
            )
            conn.execute(
                """
                INSERT INTO austere_index_metadata (key, value)
                VALUES ('schema_version', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (str(INDEX_SCHEMA_VERSION),),
            )


def _json_dump(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _json_load(value: Any, default: Any) -> Any:
    import json

    if value is None:
        return default
    return json.loads(value)
