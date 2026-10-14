"""持久化服务：快照/检查点写路径与存档列表、加载辅助。

``load_run`` 的有序编排在 lifecycle.py；这里只承载可独立的步骤。写路径
（``save_run`` / ``checkpoint_run`` / ``create_run_checkpoint``）先要求回滚
恢复已解决、再把待投递的 abandon 通知写入 run，与门面方法的语义一致。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import replace

from austere.app.runtime.options import RuntimeOptions
from austere.app.runtime.run_keys import flush_abandon_notices
from austere.app.runtime.state import RunSlot, RuntimeResources
from austere.app.runtime.workspace import WorkspaceService
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm.messages import llm_message_text
from austere.core.persistence import (
    IncrementalRunStore,
    RunCheckpoint,
    RunCheckpointRecord,
    RunSnapshot,
    SavedRunRecord,
    snapshot_run,
)
from austere.core.runtime.run import Run


def _checkpoint_summary(snapshot: RunSnapshot) -> str:
    for item in reversed(snapshot.history):
        if item.get("kind") == "message":
            content = item.get("content")
            if isinstance(content, dict) and content.get("role") == "user":
                text = _snapshot_message_text(content)
                if text.strip():
                    return " ".join(text.split())[:160]
    return ""


def _checkpoint_summary_from_run(run: Run) -> str:
    for item in reversed(list(run.history.items())):
        if item.kind != HistoryItemKind.MESSAGE:
            continue
        content = item.content
        if content.role != "user":
            continue
        text = llm_message_text(content)
        if text.strip():
            return " ".join(text.split())[:160]
    return ""


def input_checkpoint_summary(user_input: str) -> str:
    return " ".join(user_input.split())[:160]


def _snapshot_message_text(content: dict) -> str:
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


class PersistenceService:
    """Snapshots, checkpoints and the saved-run listing of the current run.

    Every write path first requires rollback recovery to be resolved and
    flushes pending abandon notices into the run, so internal callers get the
    same guards as the facade methods it backs.
    """

    def __init__(
        self,
        options: RuntimeOptions,
        slot: RunSlot,
        resources: RuntimeResources,
        workspace: WorkspaceService,
        *,
        require_resolved: Callable[[], None],
        load_run: Callable[[str], RunSnapshot],
    ) -> None:
        self._options = options
        self._slot = slot
        self._resources = resources
        self._workspace = workspace
        self._require_resolved = require_resolved
        self._load_run = load_run
        # Id of the checkpoint new workspace mutations attach to.
        self.active_checkpoint_id = ""
        self.latest_run_used_workspace_fallback = False

    def snapshot(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
        return self._snapshot_run(self._slot.run, graph_name=graph_name, graph_version=graph_version)

    def _snapshot_run(
        self,
        run: Run,
        *,
        graph_name: str = "plannable_react",
        graph_version: int = 1,
    ) -> RunSnapshot:
        return snapshot_run(
            run,
            graph_name=graph_name,
            graph_version=graph_version,
            graph_metadata=self._workspace.snapshot_metadata(),
            runtime_instructions=self._workspace.snapshot_instructions(),
        )

    def save_run(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
        self._require_resolved()
        flush_abandon_notices(self._slot.run)
        snapshot_ = self.snapshot(graph_name=graph_name, graph_version=graph_version)
        self._resources.run_store.save(snapshot_)
        self.create_run_checkpoint(kind="manual_save", snapshot=snapshot_, projection_saved=True)
        return snapshot_

    def checkpoint_run(
        self,
        _run: Run | None = None,
        *,
        graph_name: str = "plannable_react",
        graph_version: int = 1,
    ) -> None:
        self._require_resolved()
        flush_abandon_notices(_run or self._slot.run)
        if self._options.autosave:
            run = _run or self._slot.run
            snapshot_: RunSnapshot | None = None
            if isinstance(self._resources.run_store, IncrementalRunStore):
                self._resources.run_store.save_checkpoint(
                    run,
                    graph_name=graph_name,
                    graph_version=graph_version,
                    graph_metadata=self._workspace.snapshot_metadata(),
                    runtime_instructions=self._workspace.snapshot_instructions(),
                )
                return
            else:
                snapshot_ = self._snapshot_run(run, graph_name=graph_name, graph_version=graph_version)
                self._resources.run_store.save(snapshot_)
            self.create_run_checkpoint(
                kind="node_boundary",
                graph_name=graph_name,
                graph_version=graph_version,
                snapshot=snapshot_,
                projection_saved=True,
            )

    def create_run_checkpoint(
        self,
        *,
        kind: str,
        graph_name: str = "plannable_react",
        graph_version: int = 1,
        snapshot: RunSnapshot | None = None,
        projection_saved: bool = False,
        summary: str | None = None,
    ) -> RunCheckpointRecord | None:
        self._require_resolved()
        if snapshot is None:
            flush_abandon_notices(self._slot.run)
        if not self._options.autosave and kind != "manual_save":
            return None
        if isinstance(self._resources.run_store, IncrementalRunStore) and snapshot is None:
            if not projection_saved:
                self._resources.run_store.save_checkpoint(
                    self._slot.run,
                    graph_name=graph_name,
                    graph_version=graph_version,
                    graph_metadata=self._workspace.snapshot_metadata(),
                    runtime_instructions=self._workspace.snapshot_instructions(),
                )
            sequence = self._next_checkpoint_sequence(self._slot.run.id)
            created_at = time.time()
            record = self._resources.run_store.save_run_checkpoint_marker(
                self._slot.run,
                checkpoint_id=f"{sequence:06d}-{uuid.uuid4().hex[:8]}",
                sequence=sequence,
                kind=kind,  # type: ignore[arg-type]
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=self._workspace.snapshot_metadata(),
                runtime_instructions=self._workspace.snapshot_instructions(),
                summary=summary if summary is not None else _checkpoint_summary_from_run(self._slot.run),
                created_at=created_at,
            )
            self.active_checkpoint_id = record.checkpoint_id
            return record
        snapshot = snapshot or self.snapshot(graph_name=graph_name, graph_version=graph_version)
        if not projection_saved:
            self._resources.run_store.save(snapshot)
        sequence = self._next_checkpoint_sequence(snapshot.run_id)
        checkpoint = RunCheckpoint(
            checkpoint_id=f"{sequence:06d}-{uuid.uuid4().hex[:8]}",
            run_id=snapshot.run_id,
            sequence=sequence,
            kind=kind,
            snapshot=snapshot,
            graph_metadata=snapshot.graph.metadata,
            summary=summary if summary is not None else _checkpoint_summary(snapshot),
        )
        self._resources.run_store.save_run_checkpoint(checkpoint)
        self.active_checkpoint_id = checkpoint.checkpoint_id
        return RunCheckpointRecord.from_checkpoint(checkpoint)

    def _next_checkpoint_sequence(self, run_id: str) -> int:
        return self._resources.run_store.next_run_checkpoint_sequence(run_id)

    def list_checkpoints(self, run_id: str | None = None) -> list[RunCheckpointRecord]:
        return self._resources.run_store.list_run_checkpoints(run_id or self._slot.run.id)

    def latest_turn_checkpoint(self) -> RunCheckpointRecord | None:
        for checkpoint in reversed(self.list_checkpoints()):
            if checkpoint.kind == "turn_start":
                return checkpoint
        return None

    def list_saved_runs(self) -> list[RunSnapshot]:
        return self._resources.run_store.list()

    def list_saved_run_records(self) -> list[SavedRunRecord]:
        return self._resources.run_store.list_records()

    def list_resumable_run_records(self, *, limit: int) -> list[SavedRunRecord]:
        return self._resources.run_store.list_resumable_records(
            tuple(self._workspace.current_workspace_keys()), limit=limit
        )

    def list_loadable_run_records(self) -> list[SavedRunRecord]:
        records = [
            record
            for record in self.list_saved_run_records()
            if record.status != "corrupted" and self._workspace.record_matches_current_workspace(record)
        ]
        records.sort(key=lambda record: record.updated_at, reverse=True)
        return records

    def delete_saved_run(self, run_id: str) -> None:
        self._resources.run_store.delete(run_id)

    def prune_done_runs(self) -> int:
        count = 0
        for record in self.list_saved_run_records():
            if record.status != "done":
                continue
            self._resources.run_store.delete(record.run_id)
            count += 1
        return count

    def sync_loaded_snapshot_to_latest_rollback(
        self,
        snapshot: RunSnapshot,
        checkpoints: list[RunCheckpointRecord],
    ) -> RunSnapshot:
        rollback_checkpoint = next(
            (checkpoint for checkpoint in reversed(checkpoints) if checkpoint.kind == "rollback_result"),
            None,
        )
        if rollback_checkpoint is None:
            return snapshot
        rollback_snapshot = self._resources.run_store.load_run_checkpoint(
            rollback_checkpoint.run_id,
            rollback_checkpoint.checkpoint_id,
        ).snapshot
        baseline_ids = {str(item.get("id", "")) for item in rollback_snapshot.history}
        repaired_history = [
            item
            for item in snapshot.history
            if str(item.get("id", "")) in baseline_ids or float(item.get("ts", 0.0)) >= rollback_checkpoint.created_at
        ]
        if len(repaired_history) == len(snapshot.history):
            return snapshot
        repaired = replace(snapshot, history=repaired_history, updated_at=time.time())
        self._resources.run_store.save(repaired)
        return repaired

    def load_latest_run(self) -> RunSnapshot:
        records = [record for record in self.list_saved_run_records() if record.status != "corrupted"]
        if not records:
            raise FileNotFoundError("no saved runs")
        workspace_matches = [record for record in records if self._workspace.record_matches_current_workspace(record)]
        candidates = workspace_matches or records
        latest = max(candidates, key=lambda record: record.updated_at)
        used_fallback = not bool(workspace_matches)
        snapshot = self._load_run(latest.run_id)
        self.latest_run_used_workspace_fallback = used_fallback
        return snapshot
