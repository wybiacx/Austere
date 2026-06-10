from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from austere.core.persistence.codec import snapshot_from_dict, snapshot_to_dict
from austere.core.persistence.errors import SnapshotDecodeError, SnapshotVersionError
from austere.core.persistence.snapshot import SNAPSHOT_SCHEMA_VERSION, RunSnapshot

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

    def delete(self, run_id: str) -> None: ...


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


@dataclass
class FileRunStore:
    root: Path | str = Path.home() / ".austere"

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser()

    def save(self, snapshot: RunSnapshot) -> None:
        run_dir = self._run_dir(snapshot.run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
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

    def delete(self, run_id: str) -> None:
        run_dir = self._run_dir(run_id)
        snapshot = run_dir / "snapshot.json"
        tmp = run_dir / "snapshot.json.tmp"
        if snapshot.exists():
            snapshot.unlink()
        if tmp.exists():
            tmp.unlink()
        try:
            run_dir.rmdir()
        except FileNotFoundError:
            return
        except OSError:
            return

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
        text = content.get("content")
        if isinstance(text, str) and text.strip():
            return _compact_text(text)
    return ""


def _compact_text(text: str, limit: int = 160) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def validate_run_id(run_id: str) -> None:
    if not run_id or run_id in {".", ".."}:
        raise ValueError(f"invalid run id: {run_id!r}")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", run_id):
        raise ValueError(f"invalid run id: {run_id!r}")
