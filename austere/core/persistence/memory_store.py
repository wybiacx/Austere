"""In-process run store: snapshots, checkpoints and workspace mutations in dicts."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from austere.core.orchestration.metadata import GraphMetadata, require_graph_metadata
from austere.core.persistence.checkpoint import CheckpointKind, RunCheckpoint, RunCheckpointRecord, WorkspaceMutation
from austere.core.persistence.codec import snapshot_run
from austere.core.persistence.rollback_memory import MemoryRollbackMixin
from austere.core.persistence.snapshot import RunSnapshot
from austere.core.persistence.store import IncrementalRunStore, SavedRunRecord
from austere.core.runtime.run import Run

if TYPE_CHECKING:
    from austere.core.instructions import InstructionBundle


class InMemoryRunStore(MemoryRollbackMixin, IncrementalRunStore):
    def __init__(self) -> None:
        self._init_rollback()
        self._snapshots: dict[str, RunSnapshot] = {}
        self._checkpoints: dict[str, list[RunCheckpoint]] = {}
        self._mutations: dict[str, list[WorkspaceMutation]] = {}

    def save(self, snapshot: RunSnapshot) -> None:
        self._guard_memory_write(snapshot.run_id)
        self._snapshots[snapshot.run_id] = snapshot

    def save_checkpoint(
        self,
        run: Run,
        *,
        graph_name: str = "",
        graph_version: int = 1,
        graph_metadata: GraphMetadata | None = None,
        runtime_instructions: InstructionBundle | None = None,
    ) -> None:
        existing = self._snapshots.get(run.id)
        self.save(
            snapshot_run(
                run,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=graph_metadata,
                runtime_instructions=runtime_instructions,
                created_at=existing.created_at if existing is not None else None,
            )
        )

    def load(self, run_id: str) -> RunSnapshot:
        try:
            return self._snapshots[run_id]
        except KeyError as exc:
            raise FileNotFoundError(run_id) from exc

    def list(self) -> list[RunSnapshot]:
        return list(self._snapshots.values())

    def list_records(self) -> list[SavedRunRecord]:
        return [_memory_record(snapshot) for snapshot in self._snapshots.values()]

    def list_resumable_records(self, workspace_keys: tuple[str, ...], *, limit: int) -> list[SavedRunRecord]:
        records = [
            record
            for record in self.list_records()
            if (record.status == "waiting" or (record.status == "incomplete" and record.current_node != "-"))
            and _memory_record_matches_workspace_keys(record, workspace_keys)
        ]
        records.sort(key=lambda record: record.updated_at, reverse=True)
        return records[:limit]

    def delete(self, run_id: str) -> None:
        self._rollback_operations.pop(run_id, None)
        self._rollback_revisions.pop(run_id, None)
        self._snapshots.pop(run_id, None)
        self._checkpoints.pop(run_id, None)
        self._mutations.pop(run_id, None)

    def save_run_checkpoint(self, checkpoint: RunCheckpoint) -> None:
        self._guard_memory_write(checkpoint.run_id)
        checkpoints = self._checkpoints.setdefault(checkpoint.run_id, [])
        self._checkpoints[checkpoint.run_id] = [
            existing for existing in checkpoints if existing.checkpoint_id != checkpoint.checkpoint_id
        ]
        self._checkpoints[checkpoint.run_id].append(checkpoint)
        self._checkpoints[checkpoint.run_id].sort(key=lambda item: item.sequence)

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
        created = time.time() if created_at is None else created_at
        existing = self._snapshots.get(run.id)
        metadata = require_graph_metadata(graph_metadata, owner="InMemoryRunStore checkpoint graph_metadata")
        checkpoint = RunCheckpoint(
            checkpoint_id=checkpoint_id,
            run_id=run.id,
            sequence=sequence,
            kind=kind,
            snapshot=snapshot_run(
                run,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=metadata,
                runtime_instructions=runtime_instructions,
                created_at=existing.created_at if existing is not None else created,
                updated_at=created,
            ),
            graph_metadata=metadata,
            summary=summary,
            created_at=created,
        )
        self.save_run_checkpoint(checkpoint)
        return RunCheckpointRecord.from_checkpoint(checkpoint)

    def list_run_checkpoints(self, run_id: str) -> list[RunCheckpointRecord]:
        return [RunCheckpointRecord.from_checkpoint(checkpoint) for checkpoint in self._checkpoints.get(run_id, [])]

    def load_run_checkpoint(self, run_id: str, checkpoint_id: str) -> RunCheckpoint:
        for checkpoint in self._checkpoints.get(run_id, []):
            if checkpoint.checkpoint_id == checkpoint_id:
                return checkpoint
        raise FileNotFoundError(checkpoint_id)

    def next_run_checkpoint_sequence(self, run_id: str) -> int:
        checkpoints = self.list_run_checkpoints(run_id)
        if not checkpoints:
            return 1
        return max(checkpoint.sequence for checkpoint in checkpoints) + 1

    def record_workspace_mutation(self, mutation: WorkspaceMutation) -> None:
        self._guard_memory_write(mutation.run_id)
        mutations = self._mutations.setdefault(mutation.run_id, [])
        if not any(existing.mutation_id == mutation.mutation_id for existing in mutations):
            mutations.append(mutation)

    def list_workspace_mutations(
        self, run_id: str, *, after_sequence: int = -1, strict: bool = False
    ) -> list[WorkspaceMutation]:
        checkpoint_sequences = {
            checkpoint.checkpoint_id: checkpoint.sequence for checkpoint in self.list_run_checkpoints(run_id)
        }
        return [
            mutation
            for mutation in self._mutations.get(run_id, [])
            if checkpoint_sequences.get(mutation.checkpoint_id, -1) >= after_sequence
        ]

    def prune_rollback_history(self, run_id: str, *, from_sequence: int) -> None:
        self._guard_memory_write(run_id)
        checkpoint_sequences = {
            checkpoint.checkpoint_id: checkpoint.sequence for checkpoint in self.list_run_checkpoints(run_id)
        }
        self._mutations[run_id] = [
            mutation
            for mutation in self._mutations.get(run_id, [])
            if 0 <= checkpoint_sequences.get(mutation.checkpoint_id, -1) < from_sequence
        ]
        self._checkpoints[run_id] = [
            checkpoint for checkpoint in self._checkpoints.get(run_id, []) if checkpoint.sequence <= from_sequence
        ]


def _memory_record(snapshot: RunSnapshot) -> SavedRunRecord:
    state = snapshot.state
    data = state.get("data") or {}
    status = "done" if state.get("done") else "incomplete"
    if bool(data.get("awaiting_human")) and not bool(data.get("human_input_ready")):
        status = "waiting"
    metadata = snapshot.graph.metadata
    workspace_values = metadata.workspaces or ((metadata.cwd,) if metadata.cwd else ())
    return SavedRunRecord(
        run_id=snapshot.run_id,
        graph_name=snapshot.graph.name or "-",
        status=status,
        current_node=str(state.get("current_node") or "-"),
        created_at=snapshot.created_at,
        updated_at=snapshot.updated_at,
        workspace=workspace_values[0] if workspace_values else "",
        snapshot_path=Path("<memory>") / snapshot.run_id,
        workspaces=workspace_values,
    )


def _memory_record_matches_workspace_keys(record: SavedRunRecord, workspace_keys: tuple[str, ...]) -> bool:
    if not workspace_keys:
        return True
    record_workspaces = record.workspaces or ((record.workspace,) if record.workspace else ())
    return any(
        str(Path(workspace).expanduser().resolve(strict=False)) in workspace_keys for workspace in record_workspaces
    )
