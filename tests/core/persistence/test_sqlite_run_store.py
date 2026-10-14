from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.persistence import (
    GraphMetadata,
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    restore_run,
    snapshot_run,
)
from austere.core.persistence.index_store import RunIndexStore
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import HumanStateKey
from austere.core.runtime.run import Run
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.sqlite_run_store import _encoded_user_message, _make_run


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


def _count_startup_scan(monkeypatch, root, run_count, *, orphan=None):
    store = SQLiteRunStore(root)
    for index in range(run_count):
        metadata = GraphMetadata(workspaces=("/w",))
        store.save(snapshot_run(_make_run(f"clean_{index}"), graph_name="react", graph_metadata=metadata))
    if orphan is not None:
        with sqlite3.connect(store.db_path) as conn:
            conn.execute("DELETE FROM runs WHERE run_id = ?", (orphan,))
    opened: list[str] = []
    index_connections: list[None] = []
    original_open = SQLiteRunStore._open_data_store
    original_connect = RunIndexStore._connect

    def counting_open(self, run_id):
        opened.append(run_id)
        return original_open(self, run_id)

    def counting_connect(self):
        index_connections.append(None)
        return original_connect(self)

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteRunStore, "_open_data_store", counting_open)
        patch.setattr(RunIndexStore, "_connect", counting_connect)
        reopened = SQLiteRunStore(root)
    return reopened, opened, len(index_connections)


def test_sqlite_run_store_startup_scan_cost_does_not_grow_with_clean_history(monkeypatch, tmp_path):
    _, small_opened, small_connections = _count_startup_scan(monkeypatch, tmp_path / "small", 1)
    _, large_opened, large_connections = _count_startup_scan(monkeypatch, tmp_path / "large", 6)

    assert small_opened == large_opened == []
    assert small_connections == large_connections


def test_sqlite_run_store_startup_scan_opens_only_orphan_run_database(monkeypatch, tmp_path):
    reopened, opened, _ = _count_startup_scan(monkeypatch, tmp_path / "runs", 4, orphan="clean_2")

    assert opened == ["clean_2"]
    assert reopened.index.run_exists("clean_2")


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


def test_sqlite_run_store_record_summary_falls_back_to_first_user_message(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "please inspect the parser\nand summarize risks"}))
    snapshot = snapshot_run(Run(id="run_summary_fallback", history=history), graph_name="react")
    store.save(snapshot)

    records = store.list_records()

    assert records[0].summary == "please inspect the parser and summarize risks"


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
