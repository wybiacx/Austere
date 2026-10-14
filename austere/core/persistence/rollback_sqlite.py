"""SQLite rollback writes share the owning run database transaction."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from austere.core.persistence.checkpoint import RunCheckpoint
from austere.core.persistence.errors import PersistenceError, RollbackProgressConflictError
from austere.core.persistence.rollback_operation import RollbackOperation, RollbackPendingError, compact_terminal
from austere.core.persistence.snapshot import RunSnapshot

if TYPE_CHECKING:
    from austere.core.persistence.run_data_store import RunDataStore

ROLLBACK_MARKER_NAME = "rollback.marker"


def ensure_marker(run_dir: Path) -> None:
    """Startup index repair opens only marked run databases.

    The marker must be durable before the first rollback row exists, otherwise a
    crash could leave an unmarked run whose index projection is dirty.
    """
    marker = run_dir / ROLLBACK_MARKER_NAME
    if marker.exists():
        return
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    if os.name != "nt":
        dir_fd = os.open(run_dir, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


def has_marker(run_dir: Path) -> bool:
    return (run_dir / ROLLBACK_MARKER_NAME).exists()


def ensure_schema(conn: sqlite3.Connection) -> None:
    # Every object is idempotent: an interrupted migration may have left only
    # part of the schema behind. SAVEPOINT also works inside an existing write.
    names = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE name IN "
            "('rollback_guard','rollback_operations','one_pending_rollback')"
        )
    }
    if (
        len(names) == 3
        and conn.execute("SELECT 1 FROM rollback_guard WHERE id=1").fetchone()
        and "progress_json" in {row[1] for row in conn.execute("PRAGMA table_info(rollback_operations)")}
    ):
        return
    conn.execute("SAVEPOINT rollback_schema")
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS rollback_guard (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL)"
        )
        conn.execute("INSERT OR IGNORE INTO rollback_guard VALUES (1, 0)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS rollback_operations (operation_id TEXT PRIMARY KEY, "
            "phase TEXT NOT NULL, version INTEGER NOT NULL, payload_json TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS one_pending_rollback ON rollback_operations ((1)) "
            "WHERE phase IN ('prepared', 'restoring')"
        )
        if "progress_json" not in {row[1] for row in conn.execute("PRAGMA table_info(rollback_operations)")}:
            conn.execute("ALTER TABLE rollback_operations ADD COLUMN progress_json TEXT NOT NULL DEFAULT '{}'")
        conn.execute("RELEASE rollback_schema")
    except BaseException:
        conn.execute("ROLLBACK TO rollback_schema")
        conn.execute("RELEASE rollback_schema")
        raise


def guard_write(conn: sqlite3.Connection, expected: int | None = None) -> None:
    query = (
        "UPDATE rollback_guard SET revision=revision+1 WHERE id=1 AND NOT EXISTS "
        "(SELECT 1 FROM rollback_operations WHERE phase IN ('prepared','restoring'))"
    )
    params = ()
    if expected is not None:
        query += " AND revision=?"
        params = (expected,)
    if conn.execute(query, params).rowcount != 1:
        raise RollbackPendingError("rollback recovery is pending or the saved run changed; reload before writing")


def current_revision(data: RunDataStore) -> int:
    with data._connection() as conn:
        return int(conn.execute("SELECT revision FROM rollback_guard WHERE id=1").fetchone()[0])


def has_pending(data: RunDataStore) -> bool:
    with data._connection() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM rollback_operations WHERE phase IN ('prepared', 'restoring') LIMIT 1"
            ).fetchone()
            is not None
        )


def read_operation(data: RunDataStore) -> RollbackOperation | None:
    with data._connection() as conn:
        row = conn.execute(
            "SELECT payload_json, progress_json FROM rollback_operations ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    return RollbackOperation.from_dict({**json.loads(row[0]), **json.loads(row[1])}) if row else None


def _read(conn: sqlite3.Connection, operation_id: str) -> RollbackOperation:
    row = conn.execute(
        "SELECT payload_json, progress_json FROM rollback_operations WHERE operation_id=?", (operation_id,)
    ).fetchone()
    if row is None:
        raise PersistenceError("rollback operation not found")
    return RollbackOperation.from_dict({**json.loads(row[0]), **json.loads(row[1])})


_PROGRESS_FIELDS = (
    "phase",
    "cursor",
    "intent",
    "version",
    "errors",
    "warnings",
    "cleanup_paths",
    "index_dirty",
    "gc_pending",
    "result_checkpoint_id",
    "intent_state",
)


def _write(
    conn: sqlite3.Connection, operation: RollbackOperation, *, insert: bool = False, replace_plan: bool = False
) -> None:
    progress = json.dumps({key: getattr(operation, key) for key in _PROGRESS_FIELDS}, ensure_ascii=False)
    if insert or replace_plan:
        payload = operation.to_dict()
        for key in _PROGRESS_FIELDS:
            payload.pop(key)
        payload = json.dumps(payload, ensure_ascii=False)
    if insert:
        conn.execute(
            "INSERT INTO rollback_operations (operation_id, phase, version, payload_json, progress_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (operation.operation_id, operation.phase, operation.version, payload, progress),
        )
        return
    query = "UPDATE rollback_operations SET phase=?, version=?, progress_json=?"
    values = (operation.phase, operation.version, progress)
    if replace_plan:
        query += ", payload_json=?"
        values += (payload,)
    query += " WHERE operation_id=? AND version=?"
    values += (operation.operation_id, operation.version - 1)
    if conn.execute(query, values).rowcount != 1:
        raise RollbackProgressConflictError("rollback progress changed; reload before retrying")


def prepare(data: RunDataStore, operation: RollbackOperation) -> RollbackOperation:
    ensure_marker(data.run_dir)
    with data._connection() as conn:
        guard_write(conn, operation.revision)
        # Only the current recovery operation is needed. Keep unresolved
        # cleanup evidence, but do not retain discarded snapshots in old rows.
        for row in conn.execute("SELECT operation_id FROM rollback_operations").fetchall():
            previous = _read(conn, row[0])
            if previous.pending or previous.cleanup_paths or previous.index_dirty or previous.gc_pending:
                raise RollbackPendingError("previous rollback cleanup is incomplete; retry it first")
        conn.execute("DELETE FROM rollback_operations")
        data._write_snapshot(conn, operation.original)
        operation = replace(operation, revision=operation.revision + 1)
        _write(conn, operation, insert=True)
    return operation


def update(data: RunDataStore, operation: RollbackOperation) -> RollbackOperation:
    with data._connection() as conn:
        operation = replace(operation, version=operation.version + 1)
        _write(conn, operation)
    return operation


def _latest_operation(conn: sqlite3.Connection) -> RollbackOperation | None:
    row = conn.execute("SELECT operation_id FROM rollback_operations ORDER BY rowid DESC LIMIT 1").fetchone()
    return _read(conn, row[0]) if row else None


def _set_index_dirty(conn: sqlite3.Connection, dirty: bool) -> None:
    # Autosave needs only progress, not the frozen history/artifact payload.
    row = conn.execute(
        "SELECT operation_id, phase, version, progress_json FROM rollback_operations ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    if row is None or row[1] in {"prepared", "restoring"}:
        return
    progress = json.loads(row[3])
    if not dirty and not progress.get("index_dirty", True):
        return
    progress.update(index_dirty=dirty, version=row[2] + 1)
    if (
        conn.execute(
            "UPDATE rollback_operations SET version=?, progress_json=? WHERE operation_id=? AND version=?",
            (progress["version"], json.dumps(progress, ensure_ascii=False), row[0], row[2]),
        ).rowcount
        != 1
    ):
        raise RollbackProgressConflictError("rollback progress changed; reload before retrying")


def mark_index_dirty(conn: sqlite3.Connection) -> None:
    """Keep ordinary projection writes repairable after a terminal rollback."""
    _set_index_dirty(conn, True)


def acknowledge_index(conn: sqlite3.Connection, expected: RollbackOperation | None = None) -> RollbackOperation | None:
    """Called while the published projection is still protected by its write lock."""
    if expected is None:
        _set_index_dirty(conn, False)
        return None
    operation = _latest_operation(conn)
    # Another projection/index publication may only advance these two fields.
    # Its latest projection is already indexed under this lock; keep unrelated
    # concurrent cleanup changes behind the existing progress conflict check.
    if operation is None or operation != replace(
        expected, version=operation.version, index_dirty=operation.index_dirty
    ):
        raise RollbackProgressConflictError("rollback progress changed; reload before retrying")
    if operation is not None and not operation.pending and operation.index_dirty:
        operation = replace(operation, index_dirty=False, version=operation.version + 1)
        _write(conn, operation)
    return operation


def _projection_fingerprint(conn: sqlite3.Connection) -> str:
    # Entity hashes include the stored content. Use SQLite's normalized refs,
    # since a raw snapshot may still contain transient events or full inputs.
    projection = {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY {order}")]
        for table, order in (
            ("run_meta", "run_id"),
            ("current_state", "state_hash"),
            ("current_history_refs", "position"),
            ("current_artifact_refs", "position"),
            ("current_step_refs", "position"),
            ("current_event_refs", "scope, position"),
        )
    }
    return hashlib.sha256(json.dumps(projection, separators=(",", ":")).encode()).hexdigest()


def save_reconciled_projection(
    data: RunDataStore, expected: RollbackOperation, snapshot: RunSnapshot
) -> RollbackOperation:
    """Publish recovered history and its retryable index work together."""
    with data._connection() as conn:
        guard_write(conn)
        operation = _read(conn, expected.operation_id)
        if operation.phase != "abandoned":
            raise PersistenceError("rollback has not been abandoned")
        if snapshot.run_id != expected.run_id or _projection_fingerprint(conn) != expected.projection_fingerprint:
            raise PersistenceError("saved run changed during abandonment; reload before continuing")
        data._write_snapshot(conn, snapshot)
        operation = replace(operation, index_dirty=True, version=operation.version + 1)
        _write(conn, operation)
    return operation


def finish(
    data: RunDataStore, operation: RollbackOperation, snapshot: RunSnapshot, *, abandon: bool = False
) -> RollbackOperation:
    with data._connection() as conn:
        # Acquire the writer lock before inspecting state. A stale projection
        # must never be installed over a different committed timeline.
        conn.execute("UPDATE rollback_guard SET revision=revision WHERE id=1")
        current = _read(conn, operation.operation_id)
        if not current.pending:
            return current
        if current.version != operation.version:
            raise PersistenceError("rollback progress changed; reload before retrying")
        revision = conn.execute("SELECT revision FROM rollback_guard WHERE id=1").fetchone()[0]
        if revision != operation.revision:
            raise PersistenceError("saved run changed during rollback")
        if not abandon and (operation.cursor != len(operation.operations) or operation.intent):
            raise PersistenceError("rollback file recovery is incomplete")
        data._write_snapshot(conn, snapshot)
        result_id = ""
        if not abandon:
            conn.executemany(
                "DELETE FROM workspace_mutations WHERE mutation_id=?", [(m.mutation_id,) for m in operation.mutations]
            )
            conn.execute("DELETE FROM run_checkpoints WHERE sequence>?", (operation.checkpoint.sequence,))
            conn.executemany(
                "DELETE FROM tool_invocations WHERE invocation_id=?", [(i,) for i in operation.invocation_ids]
            )
            sequence = int(conn.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM run_checkpoints").fetchone()[0])
            result_id = f"{sequence:06d}-{operation.operation_id[:8]}"
            data._write_checkpoint(
                conn,
                RunCheckpoint(
                    checkpoint_id=result_id,
                    run_id=operation.run_id,
                    sequence=sequence,
                    kind="rollback_result",
                    snapshot=snapshot,
                    graph_metadata=snapshot.graph.metadata,
                    created_at=snapshot.updated_at,
                ),
            )
        operation = replace(
            operation,
            phase="abandoned" if abandon else "committed",
            version=operation.version + 1,
            result_checkpoint_id=result_id,
            cleanup_paths=() if abandon else operation.output_paths,
            index_dirty=True,
            gc_pending=not abandon,
            errors=(),
            intent=False,
            projection_fingerprint=_projection_fingerprint(conn) if abandon else "",
        )
        # Recovery preimages are needed only while pending. Retain the target
        # history and an audit of paths/hashes, not the discarded conversation.
        operation = compact_terminal(operation, snapshot)
        _write(conn, operation, replace_plan=True)
        conn.execute("UPDATE rollback_guard SET revision=revision+1 WHERE id=1")
    return operation


@contextmanager
def operation_lock(run_dir: Path) -> Iterator[None]:
    """OS lock is released on process exit; no stale lock-file ownership."""
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "rollback.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RollbackPendingError("another rollback recovery is active") from exc
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RollbackPendingError("another rollback recovery is active") from exc
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)
