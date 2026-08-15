"""持久化簇：快照/检查点写路径（F）与存档列表、加载辅助（H）。

``load_run`` 的有序编排本体留在 core.py；这里只承载可独立的步骤。
跨簇回调（``rt.snapshot`` / ``rt.create_run_checkpoint`` /
``rt.list_saved_run_records`` / ``rt.load_run``）一律走实例方法：测试用
实例属性赋值遮蔽这些方法（如 test_runtime_reminders 对
``create_run_checkpoint``），只有实例查找才能被拦截。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import replace
from typing import TYPE_CHECKING

from austere.app.runtime import instructions as instructions_mod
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

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2


def snapshot(rt: AgentRuntimeV2, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
    return _snapshot_run(rt, rt.run, graph_name=graph_name, graph_version=graph_version)


def _snapshot_run(
    rt: AgentRuntimeV2,
    run: Run,
    *,
    graph_name: str = "plannable_react",
    graph_version: int = 1,
) -> RunSnapshot:
    return snapshot_run(
        run,
        graph_name=graph_name,
        graph_version=graph_version,
        graph_metadata=rt._snapshot_metadata(),
        runtime_instructions=instructions_mod.snapshot_runtime_instructions(rt),
    )


def save_run(rt: AgentRuntimeV2, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
    snapshot_ = rt.snapshot(graph_name=graph_name, graph_version=graph_version)
    rt.run_store.save(snapshot_)
    rt.create_run_checkpoint(kind="manual_save", snapshot=snapshot_, projection_saved=True)
    return snapshot_


def checkpoint_run(
    rt: AgentRuntimeV2,
    _run: Run | None = None,
    *,
    graph_name: str = "plannable_react",
    graph_version: int = 1,
) -> None:
    if rt.autosave:
        run = _run or rt.run
        snapshot_: RunSnapshot | None = None
        if isinstance(rt.run_store, IncrementalRunStore):
            rt.run_store.save_checkpoint(
                run,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=rt._snapshot_metadata(),
                runtime_instructions=instructions_mod.snapshot_runtime_instructions(rt),
            )
            return
        else:
            snapshot_ = _snapshot_run(rt, run, graph_name=graph_name, graph_version=graph_version)
            rt.run_store.save(snapshot_)
        rt.create_run_checkpoint(
            kind="node_boundary",
            graph_name=graph_name,
            graph_version=graph_version,
            snapshot=snapshot_,
            projection_saved=True,
        )


def create_run_checkpoint(
    rt: AgentRuntimeV2,
    *,
    kind: str,
    graph_name: str = "plannable_react",
    graph_version: int = 1,
    snapshot: RunSnapshot | None = None,
    projection_saved: bool = False,
    summary: str | None = None,
) -> RunCheckpointRecord | None:
    if not rt.autosave and kind != "manual_save":
        return None
    if isinstance(rt.run_store, IncrementalRunStore) and snapshot is None:
        if not projection_saved:
            rt.run_store.save_checkpoint(
                rt.run,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=rt._snapshot_metadata(),
                runtime_instructions=instructions_mod.snapshot_runtime_instructions(rt),
            )
        sequence = _next_checkpoint_sequence(rt, rt.run.id)
        created_at = time.time()
        record = rt.run_store.save_run_checkpoint_marker(
            rt.run,
            checkpoint_id=f"{sequence:06d}-{uuid.uuid4().hex[:8]}",
            sequence=sequence,
            kind=kind,  # type: ignore[arg-type]
            graph_name=graph_name,
            graph_version=graph_version,
            graph_metadata=rt._snapshot_metadata(),
            runtime_instructions=instructions_mod.snapshot_runtime_instructions(rt),
            summary=summary if summary is not None else _checkpoint_summary_from_run(rt.run),
            created_at=created_at,
        )
        rt._active_checkpoint_id = record.checkpoint_id
        return record
    snapshot = snapshot or rt.snapshot(graph_name=graph_name, graph_version=graph_version)
    if not projection_saved:
        rt.run_store.save(snapshot)
    sequence = _next_checkpoint_sequence(rt, snapshot.run_id)
    checkpoint = RunCheckpoint(
        checkpoint_id=f"{sequence:06d}-{uuid.uuid4().hex[:8]}",
        run_id=snapshot.run_id,
        sequence=sequence,
        kind=kind,
        snapshot=snapshot,
        graph_metadata=snapshot.graph.metadata,
        summary=summary if summary is not None else _checkpoint_summary(snapshot),
    )
    rt.run_store.save_run_checkpoint(checkpoint)
    rt._active_checkpoint_id = checkpoint.checkpoint_id
    return RunCheckpointRecord.from_checkpoint(checkpoint)


def _next_checkpoint_sequence(rt: AgentRuntimeV2, run_id: str) -> int:
    return rt.run_store.next_run_checkpoint_sequence(run_id)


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


def list_checkpoints(rt: AgentRuntimeV2, run_id: str | None = None) -> list[RunCheckpointRecord]:
    return rt.run_store.list_run_checkpoints(run_id or rt.run.id)


def latest_turn_checkpoint(rt: AgentRuntimeV2) -> RunCheckpointRecord | None:
    for checkpoint in reversed(rt.list_checkpoints()):
        if checkpoint.kind == "turn_start":
            return checkpoint
    return None


def list_saved_runs(rt: AgentRuntimeV2) -> list[RunSnapshot]:
    return rt.run_store.list()


def list_saved_run_records(rt: AgentRuntimeV2) -> list[SavedRunRecord]:
    return rt.run_store.list_records()


def list_resumable_run_records(rt: AgentRuntimeV2, *, limit: int) -> list[SavedRunRecord]:
    return rt.run_store.list_resumable_records(tuple(instructions_mod.current_workspace_keys(rt)), limit=limit)


def list_loadable_run_records(rt: AgentRuntimeV2) -> list[SavedRunRecord]:
    records = [
        record
        for record in rt.list_saved_run_records()
        if record.status != "corrupted" and instructions_mod.record_matches_current_workspace(rt, record)
    ]
    records.sort(key=lambda record: record.updated_at, reverse=True)
    return records


def delete_saved_run(rt: AgentRuntimeV2, run_id: str) -> None:
    rt.run_store.delete(run_id)


def prune_done_runs(rt: AgentRuntimeV2) -> int:
    count = 0
    for record in rt.list_saved_run_records():
        if record.status != "done":
            continue
        rt.run_store.delete(record.run_id)
        count += 1
    return count


def sync_loaded_snapshot_to_latest_rollback(
    rt: AgentRuntimeV2,
    snapshot: RunSnapshot,
    checkpoints: list[RunCheckpointRecord],
) -> RunSnapshot:
    rollback_checkpoint = next(
        (checkpoint for checkpoint in reversed(checkpoints) if checkpoint.kind == "rollback_result"),
        None,
    )
    if rollback_checkpoint is None:
        return snapshot
    rollback_snapshot = rt.run_store.load_run_checkpoint(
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
    rt.run_store.save(repaired)
    return repaired


def load_latest_run(rt: AgentRuntimeV2) -> RunSnapshot:
    records = [record for record in rt.list_saved_run_records() if record.status != "corrupted"]
    if not records:
        raise FileNotFoundError("no saved runs")
    workspace_matches = [record for record in records if instructions_mod.record_matches_current_workspace(rt, record)]
    candidates = workspace_matches or records
    latest = max(candidates, key=lambda record: record.updated_at)
    used_fallback = not bool(workspace_matches)
    snapshot = rt.load_run(latest.run_id)
    rt.latest_run_used_workspace_fallback = used_fallback
    return snapshot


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
