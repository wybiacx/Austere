from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from austere.app.attachments import ingest_user_attachments
from austere.app.runtime import AgentRuntimeV2
from austere.app.views import build_replay_view
from austere.core.artifacts import Artifact
from austere.core.context.history_metadata import node_metadata
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import ImageBlock, LLMToolSchema
from austere.core.persistence import (
    FileMutationOperation,
    GraphMetadata,
    PersistenceError,
    RunCheckpoint,
    SnapshotVersionError,
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    WorkspaceMutation,
    restore_run,
    snapshot_run,
)
from austere.core.persistence.run_data_store import RunDataStore
from austere.core.prompts.model import PromptLayer
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.human import HumanStateKey
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from tests.llm_helpers import llm_from_dict, llm_text


def _make_run(run_id: str = "run_sqlite") -> Run:
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "make report"}))
    artifact = Artifact(
        id="artifact_1",
        name="report.txt",
        mime_type="text/plain",
        uri="/tmp/report.txt",
        content=b"report bytes",
        metadata={"source": "test"},
    )
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="make_artifact",
        arguments={"format": "txt"},
        result=ToolResult(
            status="ok",
            text="created report",
            data={"path": "/tmp/report.txt"},
            artifacts=[artifact.to_ref()],
            duration_ms=12,
        ),
    )
    history.append_artifact_ref(artifact.to_ref(), metadata=node_metadata(run_id, "tools"))
    history.append_tool_observation(observation, metadata=node_metadata(run_id, "tools", "step_1"))
    history.append_summary("<summary>report created</summary>")

    step_event = Event(
        run_id=run_id,
        step_id="step_1",
        node_id="tools",
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload={"name": "make_artifact", "arguments": {"format": "txt"}},
        ts=123.0,
    )
    graph_event = Event(
        run_id=run_id,
        step_id="",
        node_id="",
        kind=EventKind.RUN_PAUSED,
        payload={},
        ts=200.0,
    )
    step = Step(
        id="step_1",
        node_id="tools",
        inputs=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "user", "content": "make report"}]]
        ),
        output=StepOutput(tool_observations=[observation]),
        usage=Usage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
        duration_ms=20,
        events=[step_event],
    )
    run = Run(id=run_id, history=history)
    run.artifacts.put(artifact)
    run.state.current_node = "llm"
    run.state.steps.append(step)
    run.events.extend([step_event, graph_event])
    return run


def _encoded_user_message(text: str) -> dict:
    return {
        "role": "user",
        "content": [{"type": "text", "text": text}],
        "reasoning": None,
        "tool_calls": [],
        "tool_result": None,
        "metadata": {},
    }


def test_sqlite_run_store_default_root_uses_current_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)

    store = SQLiteRunStore()
    journal = SQLiteToolInvocationJournal()

    assert store.root == home / ".austere"
    assert journal.store.root == home / ".austere"


def test_sqlite_run_store_round_trips_run_state_memory_steps_events_and_artifacts(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run(), graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    store.save(snapshot)
    loaded = store.load("run_sqlite")
    restored = restore_run(loaded)

    assert loaded.graph.name == "react"
    assert restored.state.current_node == "llm"
    assert [item.kind for item in restored.history.items()] == [
        HistoryItemKind.MESSAGE,
        HistoryItemKind.ARTIFACT,
        HistoryItemKind.TOOL_RESULT,
        HistoryItemKind.SUMMARY,
    ]
    assert restored.artifacts.get("artifact_1").content == b"report bytes"
    assert restored.state.steps[0].inputs.llm_messages == []
    assert restored.state.steps[0].inputs.llm_tools is None
    assert restored.state.steps[0].inputs.estimated_tokens == 0
    assert restored.state.steps[0].events == []
    assert [event.kind for event in restored.events] == [EventKind.RUN_PAUSED]
    assert store.db_path == tmp_path / "runs" / "runs.sqlite3"
    assert store.run_db_path("run_sqlite") == tmp_path / "runs" / "runs" / "run_sqlite" / "run.sqlite3"
    assert store.run_db_path("run_sqlite").exists()
    with sqlite3.connect(store.db_path) as conn:
        root_tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "history_entities" not in root_tables
    assert "tool_invocations" not in root_tables

    records = store.list_records()
    assert [(record.run_id, record.graph_name, record.status) for record in records] == [
        ("run_sqlite", "react", "incomplete")
    ]
    assert records[0].workspace == "/workspace"
    assert records[0].workspaces == ("/workspace",)
    assert records[0].summary == "<summary>report created</summary>"
    assert [item.run_id for item in store.list()] == ["run_sqlite"]

    store.delete("run_sqlite")
    assert store.list() == []
    with pytest.raises(FileNotFoundError):
        store.load("run_sqlite")


def test_sqlite_run_store_round_trips_turn_finished_event(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("turn_finished_sqlite")
    run.events.append(
        Event(
            run_id=run.id,
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 87000, "outcome": "ok"},
            ts=300.0,
        )
    )
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    restored = restore_run(store.load(run.id))

    assert [event.kind for event in restored.events] == [EventKind.RUN_PAUSED, EventKind.TURN_FINISHED]
    turn_event = restored.events[-1]
    assert turn_event.step_id == ""
    assert turn_event.payload == {"duration_ms": 87000, "outcome": "ok"}
    assert turn_event.ts == 300.0


def test_sqlite_checkpoint_marker_carries_turn_finished_event(tmp_path):
    # turn N 的 turn_start checkpoint 在 turn N-1 的事件 append 之后创建，
    # rollback 恢复的快照必须携带既往轮次的 turn 完成标记。
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("turn_finished_marker")
    run.events.append(
        Event(
            run_id=run.id,
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 5000, "outcome": "stopped"},
            ts=300.0,
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    store.save_run_checkpoint_marker(
        run,
        checkpoint_id="cp_turn",
        sequence=1,
        kind="turn_start",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="next turn",
        created_at=10.0,
    )

    restored = restore_run(store.load_run_checkpoint(run.id, "cp_turn").snapshot)

    turn_events = [event for event in restored.events if event.kind is EventKind.TURN_FINISHED]
    assert [event.payload["outcome"] for event in turn_events] == ["stopped"]


def test_sqlite_run_store_round_trips_background_notified_events(tmp_path):
    # Both scopes are durable: the tool-batch channel emits step-scoped, the
    # begin_turn/wake channels run-scoped. restore_run merges step events back
    # into run.events, so replay sees both without scanning steps.
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("bg_notified_sqlite")
    payload = {"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]}
    step_scope = Event(
        run_id=run.id,
        step_id="step_1",
        node_id="tools",
        kind=EventKind.BACKGROUND_TASK_NOTIFIED,
        payload=payload,
        ts=305.0,
    )
    run.state.steps[0].events.append(step_scope)
    run.events.append(step_scope)
    run.events.append(
        Event(
            run_id=run.id,
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload=payload,
            ts=310.0,
        )
    )
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    restored = restore_run(store.load(run.id))

    notified = [event for event in restored.events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED]
    assert {event.step_id for event in notified} == {"", "step_1"}
    assert all(event.payload == payload for event in notified)
    step_events = [
        event for event in restored.state.steps[0].events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED
    ]
    assert len(step_events) == 1


def test_snapshot_paths_keep_step_scoped_durable_events_and_replay_branch(tmp_path):
    # save(snapshot) 与 save_run_checkpoint(快照路径,服务手动 /save 与
    # rollback)必须与 run-based autosave 路径持久化同一组 step-scope
    # durable 事件——否则同一个 run 从 checkpoint 恢复会从 event-backed
    # 回放翻到语义回放,与 autosave 恢复不一致。NODE_FAILED 属于
    # _REPLAY_EVENT_KINDS,是这次分支翻转的最小触发器。
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("snapshot_step_durable")
    failed = Event(
        run_id=run.id,
        step_id="step_1",
        node_id="llm",
        kind=EventKind.NODE_FAILED,
        payload={"error": "RuntimeError: boom"},
        ts=305.0,
    )
    run.state.steps[0].events.append(failed)
    run.events.append(failed)
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    store.save(snapshot)
    restored = restore_run(store.load(run.id))
    assert any(event.kind is EventKind.NODE_FAILED for event in restored.state.steps[0].events)
    assert build_replay_view(restored).event_backed is True

    store.save_run_checkpoint(
        RunCheckpoint(
            checkpoint_id="cp_1",
            run_id=run.id,
            sequence=1,
            kind="manual_save",
            snapshot=snapshot,
            graph_metadata=snapshot.graph.metadata,
        )
    )
    from_checkpoint = restore_run(store.load_run_checkpoint(run.id, "cp_1").snapshot)
    assert any(event.kind is EventKind.NODE_FAILED for event in from_checkpoint.events)
    assert build_replay_view(from_checkpoint).event_backed is True


def test_sqlite_run_store_does_not_restore_tool_output_delta_events(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_live_delta")
    live_event = Event(
        run_id=run.id,
        step_id="step_1",
        node_id="tools",
        kind=EventKind.TOOL_OUTPUT_DELTA,
        payload={"name": "bash", "stream": "stdout", "text": "unique-live-delta-output"},
        ts=201.0,
    )
    run.state.steps[0].events.append(live_event)
    run.events.append(live_event)

    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))
    restored = restore_run(store.load("run_live_delta"))

    assert all(event.kind != EventKind.TOOL_OUTPUT_DELTA for event in restored.events)
    assert all(
        event.kind != EventKind.TOOL_OUTPUT_DELTA
        for step in restored.state.steps
        for event in step.events
    )
    assert EventKind.RUN_PAUSED in {event.kind for event in restored.events}


def test_sqlite_run_store_save_replaces_snapshot_projection_rows(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    store.save(snapshot_run(_make_run("replace_projection"), graph_name="react"))
    clean_memory = HistoryStore()
    clean_memory.append_message(llm_from_dict({"role": "user", "content": "clean"}))
    clean_run = Run(id="replace_projection", history=clean_memory)
    clean_run.state.current_node = "human"

    store.save(snapshot_run(clean_run, graph_name="react"))

    loaded = store.load("replace_projection")
    assert [item["content"] for item in loaded.history] == [_encoded_user_message("clean")]
    assert loaded.artifacts == []
    assert loaded.steps == []
    assert loaded.events == []
    with sqlite3.connect(store.run_db_path("replace_projection")) as conn:
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("current_history_refs", "current_artifact_refs", "current_step_refs", "current_event_refs")
        }
    assert counts == {
        "current_history_refs": 1,
        "current_artifact_refs": 0,
        "current_step_refs": 0,
        "current_event_refs": 0,
    }


def test_sqlite_run_store_repairs_orphan_run_index_after_crash_window(monkeypatch, tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(
        _make_run("orphan_repair"),
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/w",)),
    )

    def fail_upsert(**_kwargs):
        raise RuntimeError("crash after data commit")

    monkeypatch.setattr(store.index, "upsert_record", fail_upsert)

    with pytest.raises(RuntimeError, match="crash after data commit"):
        store.save(snapshot)

    assert store.run_db_path("orphan_repair").exists()
    assert store.index.run_record_exists("orphan_repair") is False

    repaired = SQLiteRunStore(tmp_path / "runs")

    assert repaired.index.run_exists("orphan_repair") is True
    assert repaired.load("orphan_repair").run_id == "orphan_repair"
    assert [record.run_id for record in repaired.list_records()] == ["orphan_repair"]


def test_sqlite_run_store_load_missing_per_run_db_does_not_create_empty_db(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run("missing_db"), graph_name="react")
    store.save(snapshot)
    db_path = store.run_db_path("missing_db")
    db_path.unlink()

    with pytest.raises(FileNotFoundError):
        store.load("missing_db")

    assert not db_path.exists()


def test_sqlite_run_store_compact_entrypoint_runs(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    store.save(snapshot_run(_make_run("compact_run"), graph_name="react"))

    store.compact()
    store.vacuum()

    assert store.load("compact_run").run_id == "compact_run"


def test_sqlite_run_store_lists_resumable_records_from_sqlite(tmp_path):
    workspace = tmp_path / "workspace"
    other_workspace = tmp_path / "other"
    workspace.mkdir()
    other_workspace.mkdir()
    store = SQLiteRunStore(tmp_path / "sqlite")

    older = _make_run("older_waiting")
    older.state.current_node = "human"
    older.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    store.save(
        snapshot_run(
            older,
            graph_name="react",
            graph_metadata=GraphMetadata(workspaces=(str(workspace.resolve()),)),
        )
    )
    newer = _make_run("newer_incomplete")
    newer.state.current_node = "llm"
    store.save(
        snapshot_run(
            newer,
            graph_name="react",
            graph_metadata=GraphMetadata(workspaces=(str(workspace.resolve()),)),
        )
    )
    done = _make_run("done")
    done.state.done = True
    store.save(
        snapshot_run(
            done,
            graph_name="react",
            graph_metadata=GraphMetadata(workspaces=(str(workspace.resolve()),)),
        )
    )
    elsewhere = _make_run("elsewhere")
    elsewhere.state.current_node = "llm"
    store.save(
        snapshot_run(
            elsewhere,
            graph_name="react",
            graph_metadata=GraphMetadata(workspaces=(str(other_workspace.resolve()),)),
        )
    )
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE runs SET updated_at = 1 WHERE run_id = 'older_waiting'")
        conn.execute("UPDATE runs SET updated_at = 2 WHERE run_id = 'newer_incomplete'")

    records = store.list_resumable_records((str(workspace.resolve()),), limit=5)

    assert [record.run_id for record in records] == ["newer_incomplete", "older_waiting"]


def test_sqlite_incremental_checkpoint_round_trips_runtime_instructions(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_runtime_instructions")
    instructions = InstructionBundle(
        layers=(
            PromptLayer(
                name="instructions.environment",
                role="system",
                content="current date: 2099-01-01",
                priority=10,
                source="runtime",
                tags=frozenset({"instructions", "environment"}),
            ),
        )
    )

    store.save_checkpoint(
        run,
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        runtime_instructions=instructions,
    )

    restored = store.load(run.id)

    assert restored.runtime_instructions == instructions
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        conn.row_factory = sqlite3.Row
        meta = conn.execute(
            "SELECT runtime_instructions_hash FROM run_meta WHERE run_id = ?",
            (run.id,),
        ).fetchone()
        entities = conn.execute(
            "SELECT instruction_hash, instruction_json FROM runtime_instruction_entities"
        ).fetchall()
    assert meta["runtime_instructions_hash"] == entities[0]["instruction_hash"]
    assert len(entities) == 1


def test_sqlite_runtime_instruction_checkpoints_reuse_instruction_entities(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_runtime_instruction_checkpoints")
    instructions = InstructionBundle(
        layers=(
            PromptLayer(
                name="instructions.environment",
                role="system",
                content="current date: 2099-01-01",
                priority=10,
                source="runtime",
                tags=frozenset({"instructions", "environment"}),
            ),
        )
    )

    store.save_checkpoint(
        run,
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        runtime_instructions=instructions,
    )
    store.save_run_checkpoint_marker(
        run,
        checkpoint_id="000001-test",
        sequence=1,
        kind="node_boundary",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        runtime_instructions=instructions,
    )
    store.save_run_checkpoint_marker(
        run,
        checkpoint_id="000002-test",
        sequence=2,
        kind="node_boundary",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        runtime_instructions=instructions,
    )

    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        conn.row_factory = sqlite3.Row
        entity_count = conn.execute("SELECT COUNT(*) AS count FROM runtime_instruction_entities").fetchone()["count"]
        checkpoint_rows = conn.execute(
            """
            SELECT snapshot_runtime_instructions_hash
            FROM run_checkpoints
            ORDER BY sequence
            """
        ).fetchall()

    assert entity_count == 1
    assert len(checkpoint_rows) == 2
    assert len({row["snapshot_runtime_instructions_hash"] for row in checkpoint_rows}) == 1


def test_run_data_store_rejects_legacy_v4_snapshot(tmp_path):
    run_id = "run_legacy_runtime_instructions"
    run_dir = tmp_path / "runs" / run_id
    run_dir.mkdir(parents=True)
    db_path = run_dir / "run.sqlite3"
    state = {
        "iteration": 0,
        "current_node": None,
        "done": True,
        "pending_tool_calls": [],
        "data": {},
    }
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE run_meta (
                run_id TEXT PRIMARY KEY,
                schema_version INTEGER NOT NULL,
                graph_name TEXT NOT NULL,
                graph_version INTEGER NOT NULL,
                graph_metadata_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE state_entities (
                entity_hash TEXT PRIMARY KEY,
                state_json TEXT NOT NULL
            );
            CREATE TABLE current_state (
                state_hash TEXT NOT NULL REFERENCES state_entities(entity_hash)
            );
            CREATE TABLE history_entities (
                entity_hash TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                ts REAL NOT NULL,
                metadata_json TEXT NOT NULL,
                content_json TEXT NOT NULL
            );
            CREATE TABLE artifact_entities (
                entity_hash TEXT PRIMARY KEY,
                artifact_id TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                uri TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                content_hash TEXT NOT NULL
            );
            CREATE TABLE step_entities (
                entity_hash TEXT PRIMARY KEY,
                step_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                inputs_json TEXT NOT NULL,
                output_json TEXT NOT NULL,
                usage_json TEXT NOT NULL,
                duration_ms INTEGER NOT NULL
            );
            CREATE TABLE event_entities (
                entity_hash TEXT PRIMARY KEY,
                step_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                ts REAL NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE current_history_refs (
                position INTEGER PRIMARY KEY,
                item_id TEXT NOT NULL,
                entity_hash TEXT NOT NULL REFERENCES history_entities(entity_hash)
            );
            CREATE TABLE current_artifact_refs (
                position INTEGER PRIMARY KEY,
                artifact_id TEXT NOT NULL,
                entity_hash TEXT NOT NULL REFERENCES artifact_entities(entity_hash)
            );
            CREATE TABLE current_step_refs (
                position INTEGER PRIMARY KEY,
                step_id TEXT NOT NULL,
                entity_hash TEXT NOT NULL REFERENCES step_entities(entity_hash)
            );
            CREATE TABLE current_event_refs (
                scope TEXT NOT NULL,
                position INTEGER NOT NULL,
                entity_hash TEXT NOT NULL REFERENCES event_entities(entity_hash),
                PRIMARY KEY (scope, position)
            );
            CREATE TABLE run_checkpoints (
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
                snapshot_updated_at REAL NOT NULL,
                state_hash TEXT NOT NULL REFERENCES state_entities(entity_hash)
            );
            """
        )
        conn.execute(
            """
            INSERT INTO run_meta (
                run_id, schema_version, graph_name, graph_version, graph_metadata_json, created_at, updated_at
            )
            VALUES (?, 4, 'react', 1, '{}', 1.0, 1.0)
            """,
            (run_id,),
        )
        conn.execute(
            "INSERT INTO state_entities (entity_hash, state_json) VALUES ('state_1', ?)",
            (json.dumps(state),),
        )
        conn.execute("INSERT INTO current_state (state_hash) VALUES ('state_1')")

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version: 4"):
        RunDataStore.open_existing(run_dir, run_id).load_snapshot()


def test_sqlite_tool_invocation_journal_round_trips_and_appends_events(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_journal")
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    journal = SQLiteToolInvocationJournal(store)
    record = ToolInvocationRecord(
        invocation_id="run_journal:step_1:call_1:1",
        run_id="run_journal",
        step_id="step_1",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="make_artifact",
        arguments={"format": "txt"},
        risk=RiskLevel.WRITES_FS,
        provider="local",
    )

    journal.record_planned(record)
    journal.record_started(record.invocation_id)
    journal.record_finished(
        record.invocation_id,
        ToolResult(status="ok", text="done"),
        continue_batch=True,
        continue_graph=True,
    )

    restored = journal.get(record.invocation_id)
    assert restored is not None
    assert restored.status == ToolInvocationStatus.COMPLETED
    assert restored.result.text == "done"
    assert restored.continue_batch is True
    assert restored.continue_graph is True
    assert restored.risk == RiskLevel.WRITES_FS
    assert restored.arguments == {"format": "txt"}

    with sqlite3.connect(store.run_db_path("run_journal")) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM tool_invocation_events WHERE invocation_id = ?",
            (record.invocation_id,),
        ).fetchone()[0]
    assert count == 3


def test_sqlite_tool_invocation_journal_cascades_when_run_is_deleted(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_journal_delete")
    store.save_checkpoint(run, graph_name="react")
    journal = SQLiteToolInvocationJournal(store)
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id="run_journal_delete:step_1:call_1:1",
            run_id="run_journal_delete",
            step_id="step_1",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="make_artifact",
            arguments={"format": "txt"},
        )
    )

    store.delete("run_journal_delete")

    assert not store.run_db_path("run_journal_delete").exists()
    assert journal.records_for_run("run_journal_delete") == []
    assert journal.open_invocations("run_journal_delete") == []
    assert journal.mark_unknown_after_crash("run_journal_delete") == []
    journal.prune_after("run_journal_delete", created_after=0.0)
    assert not store.run_db_path("run_journal_delete").exists()


def test_sqlite_tool_invocation_journal_record_planned_propagates_persistence_errors(monkeypatch, tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("run_journal_error")
    store.save_checkpoint(run, graph_name="react")
    journal = SQLiteToolInvocationJournal(store)

    def fail_route(_invocation_id, _run_id):
        raise RuntimeError("route write failed")

    monkeypatch.setattr(store.index, "record_invocation_route", fail_route)

    with pytest.raises(RuntimeError, match="route write failed"):
        journal.record_planned(
            ToolInvocationRecord(
                invocation_id="run_journal_error:step_1:call_1:1",
                run_id="run_journal_error",
                step_id="step_1",
                node_id="tools",
                tool_call_id="call_1",
                batch_index=0,
                tool_name="echo",
                arguments={},
            )
        )


def test_sqlite_run_store_records_done_waiting_and_incomplete_statuses(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    done = _make_run("done")
    done.state.done = True
    done.state.current_node = None
    waiting = _make_run("waiting")
    waiting.state.current_node = "human"
    waiting.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    incomplete = _make_run("incomplete")

    store.save(snapshot_run(done))
    store.save(snapshot_run(waiting))
    store.save(snapshot_run(incomplete))

    statuses = {record.run_id: record.status for record in store.list_records()}

    assert statuses == {
        "done": "done",
        "waiting": "waiting",
        "incomplete": "incomplete",
    }


def test_sqlite_run_store_rejects_path_like_run_ids(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")

    for run_id in ("../outside", "/tmp/outside", "nested/run", ".", ""):
        with pytest.raises(ValueError, match="invalid run id"):
            store.load(run_id)


def test_sqlite_run_store_rolls_back_failed_save(monkeypatch, tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run("partial"))

    def fail(_self, _snapshot):
        raise RuntimeError("fail after run metadata")

    monkeypatch.setattr("austere.core.persistence.run_data_store.RunDataStore.save_snapshot", fail)

    with pytest.raises(RuntimeError, match="fail after run metadata"):
        store.save(snapshot)

    with pytest.raises(FileNotFoundError):
        store.load("partial")


def test_sqlite_run_store_marks_unsupported_schema_version_as_corrupted(tmp_path):
    store = SQLiteRunStore(tmp_path / "sqlite")
    store.save(snapshot_run(_make_run("old_schema"), graph_name="sqlite"))
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE runs SET schema_version = 999 WHERE run_id = 'old_schema'")

    records = [record for record in store.list_records() if record.run_id == "old_schema"]

    assert len(records) == 1
    assert records[0].status == "corrupted"
    assert "unsupported snapshot schema version: 999" in records[0].error
    assert records[0].graph_name == "sqlite"


def test_sqlite_run_store_rejects_obsolete_checkpoint_schema(tmp_path):
    db_path = tmp_path / "runs.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE runs (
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
            CREATE TABLE artifacts (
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
            CREATE TABLE run_checkpoints (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                checkpoint_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                kind TEXT NOT NULL,
                created_at REAL NOT NULL,
                summary TEXT NOT NULL,
                graph_metadata_json TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                PRIMARY KEY (run_id, checkpoint_id)
            );
            """
        )

    with pytest.raises(PersistenceError, match="obsolete SQLite run store schema"):
        SQLiteRunStore(db_path)


def test_sqlite_run_store_rejects_count_marker_checkpoint_schema(tmp_path):
    db_path = tmp_path / "runs.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE runs (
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
            CREATE TABLE artifacts (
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
            CREATE TABLE run_checkpoints (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                checkpoint_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                kind TEXT NOT NULL,
                created_at REAL NOT NULL,
                summary TEXT NOT NULL,
                graph_name TEXT NOT NULL,
                graph_version INTEGER NOT NULL,
                graph_metadata_json TEXT NOT NULL,
                snapshot_created_at REAL NOT NULL,
                snapshot_updated_at REAL NOT NULL,
                state_json TEXT NOT NULL,
                memory_count INTEGER NOT NULL,
                artifact_count INTEGER NOT NULL,
                step_count INTEGER NOT NULL,
                step_event_count INTEGER NOT NULL,
                run_event_count INTEGER NOT NULL,
                PRIMARY KEY (run_id, checkpoint_id)
            );
            """
        )

    with pytest.raises(PersistenceError, match="checkpoint count markers"):
        SQLiteRunStore(db_path)


def test_sqlite_run_store_incremental_checkpoint_appends_new_runtime_rows(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("checkpoint")

    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    run.history.append_message(llm_from_dict({"role": "user", "content": "second"}))
    run_event = Event(
        run_id="checkpoint",
        step_id="",
        node_id="",
        kind=EventKind.RUN_COMPLETED,
        payload={},
        ts=300.0,
    )
    run.events.append(run_event)
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    restored = restore_run(store.load("checkpoint"))

    assert [llm_text(item.content) for item in restored.history.items(kind=HistoryItemKind.MESSAGE)] == [
        "make report",
        "second",
    ]
    assert [event.kind for event in restored.events] == [
        EventKind.RUN_PAUSED,
        EventKind.RUN_COMPLETED,
    ]
    assert store.list_records()[0].summary == "<summary>report created</summary>"
    assert restored.state.steps[0].inputs.llm_messages == []


def test_sqlite_run_store_round_trips_checkpoints_and_workspace_mutations(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("rollback_sqlite")
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    store.save(snapshot)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_1",
        run_id=run.id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="make report",
        created_at=10.0,
    )
    store.save_run_checkpoint(checkpoint)
    mutation = WorkspaceMutation(
        mutation_id="mut_1",
        run_id=run.id,
        checkpoint_id="cp_1",
        step_id="step_1",
        invocation_id="inv_1",
        tool_name="write_file",
        operations=(
            FileMutationOperation(
                path="/workspace/report.txt",
                operation_type="create",
                existed_before=False,
                before_hash="",
                after_hash="abc",
                before_content=None,
                before_mode=None,
                after_mode=0o644,
            ),
        ),
        created_at=11.0,
    )
    store.record_workspace_mutation(mutation)

    assert store.load_run_checkpoint(run.id, "cp_1").summary == "make report"
    assert store.list_run_checkpoints(run.id)[0].checkpoint_id == "cp_1"
    restored_mutation = store.list_workspace_mutations(run.id, after_sequence=0)[0]

    assert restored_mutation.mutation_id == "mut_1"
    assert restored_mutation.operations[0].path == "/workspace/report.txt"

    store.delete(run.id)

    assert store.list_run_checkpoints(run.id) == []
    assert store.list_workspace_mutations(run.id) == []


def test_sqlite_run_store_checkpoint_markers_reconstruct_boundary_snapshots(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("marker_checkpoint")
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    first = store.save_run_checkpoint_marker(
        run,
        checkpoint_id="cp_1",
        sequence=1,
        kind="node_boundary",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="first",
        created_at=10.0,
    )

    run.history.append_message(llm_from_dict({"role": "user", "content": "second"}))
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    store.save_run_checkpoint_marker(
        run,
        checkpoint_id="cp_2",
        sequence=2,
        kind="node_boundary",
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="second",
        created_at=20.0,
    )

    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(run_checkpoints)").fetchall()}
        memory_refs = conn.execute(
            "SELECT COUNT(*) FROM checkpoint_history_refs WHERE checkpoint_id = ?",
            ("cp_1",),
        ).fetchone()[0]
        step_refs = conn.execute(
            "SELECT COUNT(*) FROM checkpoint_step_refs WHERE checkpoint_id = ?",
            ("cp_1",),
        ).fetchone()[0]
        run_event_refs = conn.execute(
            "SELECT COUNT(*) FROM checkpoint_event_refs WHERE checkpoint_id = ? AND scope = 'run'",
            ("cp_1",),
        ).fetchone()[0]
        history_entities = conn.execute("SELECT COUNT(*) FROM history_entities").fetchone()[0]
        step_entities = conn.execute("SELECT COUNT(*) FROM step_entities").fetchone()[0]

    first_snapshot = store.load_run_checkpoint(run.id, first.checkpoint_id).snapshot
    second_snapshot = store.load_run_checkpoint(run.id, "cp_2").snapshot

    assert "snapshot_json" not in columns
    assert "memory_count" not in columns
    assert (memory_refs, step_refs, run_event_refs) == (4, 1, 1)
    assert (history_entities, step_entities) == (5, 1)
    assert [item["content"] for item in first_snapshot.history if item["kind"] == "message"] == [
        _encoded_user_message("make report")
    ]
    assert first_snapshot.steps[0]["inputs"]["llm_messages"] == []
    assert first_snapshot.steps[0]["inputs"]["llm_tools"] is None
    assert "messages" not in first_snapshot.steps[0]["inputs"]
    assert "tools" not in first_snapshot.steps[0]["inputs"]
    assert [item["content"] for item in second_snapshot.history if item["kind"] == "message"] == [
        _encoded_user_message("make report"),
        _encoded_user_message("second"),
    ]
    assert store.next_run_checkpoint_sequence(run.id) == 3


def test_sqlite_run_store_checkpoint_snapshot_is_independent_of_current_projection(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    checkpoint_run = _make_run("independent_checkpoint")
    checkpoint_snapshot = snapshot_run(
        checkpoint_run,
        graph_name="react",
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
    )
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_independent",
        run_id=checkpoint_snapshot.run_id,
        sequence=1,
        kind="turn_start",
        snapshot=checkpoint_snapshot,
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="checkpoint",
        created_at=10.0,
    )

    store.save(checkpoint_snapshot)
    store.save_run_checkpoint(checkpoint)
    current_memory = HistoryStore()
    current_memory.append_message(llm_from_dict({"role": "user", "content": "current only"}))
    current_run = Run(id=checkpoint_snapshot.run_id, history=current_memory)
    current_run.state.current_node = "human"
    store.save(snapshot_run(current_run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    loaded = store.load_run_checkpoint(checkpoint_snapshot.run_id, checkpoint.checkpoint_id).snapshot
    current = store.load(checkpoint_snapshot.run_id)

    assert [item["content"] for item in current.history] == [_encoded_user_message("current only")]
    assert [item["content"] for item in loaded.history if item["kind"] == "message"] == [
        _encoded_user_message("make report")
    ]
    assert loaded.steps[0]["id"] == "step_1"


def test_sqlite_run_store_rejects_checkpoint_for_unsaved_run(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("checkpoint_only")
    snapshot = snapshot_run(run, graph_name="react")
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_unsaved",
        run_id=snapshot.run_id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
    )

    with pytest.raises(FileNotFoundError):
        store.save_run_checkpoint(checkpoint)

    assert store.list_records() == []


def test_sqlite_run_store_rejects_checkpoint_marker_for_unsaved_run(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("marker_only")

    with pytest.raises(FileNotFoundError):
        store.save_run_checkpoint_marker(
            run,
            checkpoint_id="cp_marker_only",
            sequence=1,
            kind="node_boundary",
            graph_name="react",
        )

    assert store.list_records() == []


def test_sqlite_run_store_checkpoint_preserves_snapshot_graph_metadata(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("checkpoint_graph_metadata")
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(cwd="/snapshot"))
    store.save(snapshot)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_graph_metadata",
        run_id=snapshot.run_id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
        graph_metadata=GraphMetadata(cwd="/checkpoint"),
    )

    store.save_run_checkpoint(checkpoint)
    loaded = store.load_run_checkpoint(snapshot.run_id, checkpoint.checkpoint_id)

    assert loaded.graph_metadata == GraphMetadata(cwd="/checkpoint")
    assert loaded.snapshot.graph.metadata == GraphMetadata(cwd="/snapshot")


def test_sqlite_run_store_checkpoint_artifact_entities_are_content_addressed(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="artifact_versions", history=HistoryStore())
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))

    first_snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    first_snapshot.artifacts.append(
        {
            "id": "a1",
            "name": "report.txt",
            "kind": "file",
            "mime_type": "text/plain",
            "uri": "/tmp/report.txt",
            "content": "v1",
            "metadata": {},
        }
    )
    second_snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    second_snapshot.artifacts.append(
        {
            "id": "a1",
            "name": "report.txt",
            "kind": "file",
            "mime_type": "text/plain",
            "uri": "/tmp/report.txt",
            "content": "v2",
            "metadata": {},
        }
    )

    store.save_run_checkpoint(
        RunCheckpoint(
            checkpoint_id="cp_v1",
            run_id=run.id,
            sequence=1,
            kind="turn_start",
            snapshot=first_snapshot,
            graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        )
    )
    store.save_run_checkpoint(
        RunCheckpoint(
            checkpoint_id="cp_v2",
            run_id=run.id,
            sequence=2,
            kind="turn_start",
            snapshot=second_snapshot,
            graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        )
    )

    first = store.load_run_checkpoint(run.id, "cp_v1").snapshot
    second = store.load_run_checkpoint(run.id, "cp_v2").snapshot

    assert first.artifacts[0]["id"] == "a1"
    assert second.artifacts[0]["id"] == "a1"
    assert first.artifacts[0]["content"] == "v1"
    assert second.artifacts[0]["content"] == "v2"


def test_sqlite_incremental_artifact_upsert_updates_current_projection(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="artifact_current", history=HistoryStore())
    run.artifacts.put(
        Artifact(
            id="a1",
            name="report.txt",
            mime_type="text/plain",
            uri="/tmp/report.txt",
            content="v1",
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    run.artifacts.put(
        Artifact(
            id="a1",
            name="report.txt",
            mime_type="text/plain",
            uri="/tmp/report.txt",
            content="v2",
            metadata={"version": 2},
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))

    loaded = store.load(run.id)

    assert loaded.artifacts[0]["content"] == "v2"
    assert loaded.artifacts[0]["metadata"] == {"version": 2}


def test_sqlite_user_attachment_artifact_content_survives_missing_source_file(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="user_attachment", history=HistoryStore())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    run.history.append_message(ingest_user_attachments("describe", [image_path], run.artifacts))
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    image_path.unlink()

    restored = restore_run(store.load(run.id))
    message = next(restored.history.items()).content
    resolved = resolve_artifact_images_for_llm([message], restored.artifacts)
    image_block = next(block for block in resolved[0].content if isinstance(block, ImageBlock))

    assert image_block.source == "base64"
    assert image_block.mime_type == "image/png"
    assert restored.artifacts.get(image_block.artifact_id).content == b"png bytes"


def test_sqlite_save_snapshot_preserves_user_attachment_content(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="snapshot_user_attachment", history=HistoryStore())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    run.history.append_message(ingest_user_attachments("describe", [image_path], run.artifacts))
    store.save(snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",))))
    image_path.unlink()

    restored = restore_run(store.load(run.id))
    message = next(restored.history.items()).content
    resolved = resolve_artifact_images_for_llm([message], restored.artifacts)
    image_block = next(block for block in resolved[0].content if isinstance(block, ImageBlock))

    assert image_block.source == "base64"
    assert restored.artifacts.get(image_block.artifact_id).content == b"png bytes"


def test_sqlite_compact_removes_objects_for_orphan_artifact_entities(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="artifact_gc", history=HistoryStore())
    run.artifacts.put(
        Artifact(
            id="a1",
            name="report.txt",
            mime_type="text/plain",
            uri="/tmp/report.txt",
            content="v1",
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        first_hash = conn.execute("SELECT content_hash FROM artifact_entities").fetchone()[0]

    run.artifacts.put(
        Artifact(
            id="a1",
            name="report.txt",
            mime_type="text/plain",
            uri="/tmp/report.txt",
            content="v2",
        )
    )
    store.save_checkpoint(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        hashes = {row[0] for row in conn.execute("SELECT content_hash FROM artifact_entities")}
        current_hash = conn.execute(
            """
            SELECT e.content_hash
            FROM current_artifact_refs AS r
            JOIN artifact_entities AS e ON e.entity_hash = r.entity_hash
            """
        ).fetchone()[0]

    assert len(hashes) == 2
    assert first_hash != current_hash
    assert (tmp_path / "runs" / "runs" / run.id / "objects" / "sha256" / first_hash[:2] / first_hash).exists()

    store.compact()

    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        remaining_hashes = {row[0] for row in conn.execute("SELECT content_hash FROM artifact_entities")}
    assert remaining_hashes == {current_hash}
    assert not (tmp_path / "runs" / "runs" / run.id / "objects" / "sha256" / first_hash[:2] / first_hash).exists()
    assert (tmp_path / "runs" / "runs" / run.id / "objects" / "sha256" / current_hash[:2] / current_hash).exists()


def test_agent_runtime_v2_checkpoint_uses_incremental_sqlite_store(tmp_path):
    class CheckpointOnlySQLiteRunStore(SQLiteRunStore):
        def save(self, snapshot):
            raise AssertionError("full snapshot save should not be used for checkpoints")

    store = CheckpointOnlySQLiteRunStore(tmp_path / "runs")
    runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        autosave=True,
        run_store=store,
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "checkpoint only"}))

    def fail_snapshot(**_kwargs):
        raise AssertionError("full runtime snapshot should not be used for SQLite autosave checkpoints")

    runtime.snapshot = fail_snapshot
    runtime.checkpoint_run()
    loaded = restore_run(store.load(runtime.run.id))

    assert llm_text(list(loaded.history.items())[0].content) == "checkpoint only"
    assert runtime.list_checkpoints() == []


def test_sqlite_autosave_skips_node_boundary_and_lightweights_step_inputs(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        autosave=True,
        run_store=store,
    )
    long_text = "long-context-" + ("x" * 10_000)
    for index in range(3):
        runtime.history.append_message(llm_from_dict({"role": "user", "content": f"{long_text}-{index}"}))
        runtime.run.state.steps.append(
            Step(
                id=f"step_{index}",
                node_id="llm",
                inputs=ContextWindow(
                    llm_messages=[
                        llm_from_dict(message) for message in [{"role": "user", "content": f"{long_text}-{index}"}]
                    ],
                    llm_tools=[
                        LLMToolSchema(name="large_tool", description=long_text, input_schema={"type": "object"})
                    ],
                    estimated_tokens=100 + index,
                    truncation_report=TruncationReport(
                        original_tokens=200 + index,
                        final_tokens=100 + index,
                        overflow_tokens=index,
                        strategy="adaptive",
                    ),
                ),
                output=StepOutput(text=f"ok {index}"),
                usage=Usage(total_tokens=1),
            )
        )
        runtime.checkpoint_run()

    loaded = restore_run(store.load(runtime.run.id))

    assert runtime.list_checkpoints() == []
    assert loaded.state.steps[-1].inputs.llm_messages == []
    assert loaded.state.steps[-1].inputs.llm_tools is None
    assert loaded.state.steps[-1].inputs.estimated_tokens == 102
    assert loaded.state.steps[-1].inputs.truncation_report is not None
    assert loaded.state.steps[-1].inputs.truncation_report.original_tokens == 202
    with sqlite3.connect(store.run_db_path(runtime.run.id)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM run_checkpoints").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM checkpoint_step_refs").fetchone()[0] == 0
        inputs_json = conn.execute(
            """
            SELECT inputs_json
            FROM step_entities AS s
            JOIN current_step_refs AS r ON r.entity_hash = s.entity_hash
            ORDER BY r.position DESC
            LIMIT 1
            """
        ).fetchone()[0]
    assert long_text not in inputs_json


def test_agent_runtime_v2_uses_injected_sqlite_store_and_latest_workspace_match(tmp_path):
    first_workspace = tmp_path / "first"
    second_workspace = tmp_path / "second"
    first_workspace.mkdir()
    second_workspace.mkdir()
    store = SQLiteRunStore(tmp_path / "runs")
    first = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        instruction_cwd=first_workspace,
        run_store=store,
    )
    first.history.append_message(llm_from_dict({"role": "user", "content": "first"}))
    first_saved = first.save_run()
    second = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        instruction_cwd=second_workspace,
        run_store=store,
    )
    second.history.append_message(llm_from_dict({"role": "user", "content": "second"}))
    second.save_run()

    restored = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        instruction_cwd=first_workspace,
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == first_saved.run_id
    assert restored.latest_run_used_workspace_fallback is False
    assert llm_text(list(restored.history.items())[0].content) == "first"


def test_agent_runtime_v2_latest_skips_unsupported_sqlite_schema_version(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = SQLiteRunStore(tmp_path / "runs")
    bad = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        instruction_cwd=workspace,
        run_store=store,
    )
    bad.history.append_message(llm_from_dict({"role": "user", "content": "bad"}))
    bad_saved = bad.save_run()
    good = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        instruction_cwd=workspace,
        run_store=store,
    )
    good.history.append_message(llm_from_dict({"role": "user", "content": "good"}))
    good_saved = good.save_run()
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE runs SET schema_version = 999, updated_at = updated_at + 100 WHERE run_id = ?",
            (bad_saved.run_id,),
        )

    restored = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        instruction_cwd=workspace,
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == good_saved.run_id
    assert llm_text(list(restored.history.items())[0].content) == "good"


def test_sqlite_run_store_checkpoint_load_rejects_unsupported_run_schema(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("checkpoint_old_schema")
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    store.save(snapshot)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_old_schema",
        run_id=run.id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
        graph_metadata=GraphMetadata(workspaces=("/workspace",)),
        summary="checkpoint",
    )
    store.save_run_checkpoint(checkpoint)
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        conn.execute("UPDATE run_meta SET schema_version = 999")

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version"):
        store.load_run_checkpoint(run.id, checkpoint.checkpoint_id)


def test_sqlite_run_store_rejects_old_per_run_schema_before_history_refs(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("old_per_run_schema")
    store.save(snapshot_run(run))
    with sqlite3.connect(store.run_db_path(run.id)) as conn:
        conn.execute("UPDATE run_meta SET schema_version = 3")
        conn.execute("DROP TABLE current_history_refs")

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version: 3"):
        store.load(run.id)


def test_sqlite_restored_run_replay_synthesizes_events_when_only_durable_events_remain(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run("replay"))
    store.save(snapshot)
    run = restore_run(store.load("replay"))

    view = build_replay_view(run)

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == [
        "ReplayUserPrompt",
        "ReplayEvent",
        "ReplayEvent",
        "ReplaySummary",
    ]
    assert [entry.event.kind for entry in view.entries if type(entry).__name__ == "ReplayEvent"] == [
        EventKind.TOOL_CALL_STARTED,
        EventKind.TOOL_CALL_COMPLETED,
    ]
    assert [event.kind for event in run.events] == [EventKind.RUN_PAUSED]
