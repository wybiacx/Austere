from __future__ import annotations

import gc
from dataclasses import replace

import pytest

from austere.core.artifacts import Artifact
from austere.core.persistence import GraphMetadata, SQLiteRunStore, run_data_store, snapshot_run
from austere.core.persistence.entity_cache import EntityEncodingCache
from austere.core.persistence.run_data_store import RunDataStore
from austere.core.runtime.event import Event, EventKind
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.sqlite_run_store import _make_run

METADATA = GraphMetadata(workspaces=("/workspace",))


def _save(store: SQLiteRunStore, run) -> None:
    store.save_checkpoint(run, graph_name="react", graph_metadata=METADATA)


def _marker(store: SQLiteRunStore, run, checkpoint_id: str, sequence: int):
    return store.save_run_checkpoint_marker(
        run,
        checkpoint_id=checkpoint_id,
        sequence=sequence,
        kind="turn_start",
        graph_name="react",
        graph_metadata=METADATA,
        summary=checkpoint_id,
        created_at=float(sequence),
    )


def _content(snapshot):
    return (snapshot.state, snapshot.history, snapshot.artifacts, snapshot.steps, snapshot.events)


def _reference(tmp_path, run):
    """What an uncached full rewrite of the same run persists."""
    store = SQLiteRunStore(tmp_path / "reference")
    _save(store, run)
    return _content(store.load(run.id))


@pytest.fixture
def encodes(monkeypatch):
    # Count real encodes with the test-wide verify mode off: verify re-encodes
    # every cache hit by design.
    monkeypatch.setattr(EntityEncodingCache, "verify", False)
    counts = {"history": 0, "step": 0, "event": 0, "artifact": 0}

    def counting(kind, encode):
        def wrapped(*args):
            counts[kind] += 1
            return encode(*args)

        return wrapped

    monkeypatch.setattr(run_data_store, "_history_entity", counting("history", run_data_store._history_entity))
    monkeypatch.setattr(run_data_store, "_step_entity", counting("step", run_data_store._step_entity))
    monkeypatch.setattr(run_data_store, "_event_entity", counting("event", run_data_store._event_entity))
    monkeypatch.setattr(RunDataStore, "_artifact_entity", counting("artifact", RunDataStore._artifact_entity))
    return counts


@pytest.fixture
def statements(monkeypatch):
    executed: list[str] = []
    connect = RunDataStore._connect

    def traced(self):
        conn = connect(self)
        conn.set_trace_callback(executed.append)
        return conn

    monkeypatch.setattr(RunDataStore, "_connect", traced)
    return executed


def _ref_inserts(executed: list[str], table: str) -> int:
    return sum(1 for statement in executed if statement.lstrip().startswith(f"INSERT INTO {table} "))


def test_unchanged_run_saves_without_encoding_or_rewriting_refs(tmp_path, encodes, statements):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("unchanged")
    _save(store, run)
    encodes.update(dict.fromkeys(encodes, 0))
    statements.clear()

    _save(store, run)

    assert encodes == {"history": 0, "step": 0, "event": 0, "artifact": 0}
    for table in ("current_history_refs", "current_artifact_refs", "current_step_refs", "current_event_refs"):
        assert _ref_inserts(statements, table) == 0
    assert _content(store.load(run.id)) == _reference(tmp_path, run)


def test_appended_history_writes_only_the_new_tail(tmp_path, encodes, statements):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("append")
    _save(store, run)
    encodes.update(dict.fromkeys(encodes, 0))
    statements.clear()

    run.history.append_message(llm_from_dict({"role": "user", "content": "next question"}))
    _save(store, run)

    assert encodes["history"] == 1
    assert _ref_inserts(statements, "current_history_refs") == 1
    assert _content(store.load(run.id)) == _reference(tmp_path, run)


def test_another_writer_forces_a_full_rewrite(tmp_path):
    first = SQLiteRunStore(tmp_path / "runs")
    second = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("two_writers")
    _save(first, run)

    other = _make_run("two_writers")
    other.history.append_message(llm_from_dict({"role": "user", "content": "written elsewhere"}))
    _save(second, other)
    run.history.append_message(llm_from_dict({"role": "user", "content": "written here"}))
    _save(first, run)

    assert _content(first.load(run.id)) == _reference(tmp_path, run)


def test_snapshot_save_invalidates_the_cached_refs(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("snapshot_save")
    _save(store, run)
    rewound = _make_run("snapshot_save")
    store.save(snapshot_run(rewound, graph_name="react", graph_metadata=METADATA))

    run.history.append_message(llm_from_dict({"role": "user", "content": "after snapshot save"}))
    _save(store, run)

    assert _content(store.load(run.id)) == _reference(tmp_path, run)


def test_event_appended_to_a_saved_step_is_persisted(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("step_event")
    _save(store, run)

    step = run.state.steps[0]
    step.events.append(
        Event(
            run_id=run.id,
            step_id=step.id,
            node_id=step.node_id,
            kind=EventKind.PHASE_TRANSITION,
            payload={"to": "llm"},
            ts=5.0,
        )
    )
    _save(store, run)

    loaded = store.load(run.id)
    assert [event["kind"] for event in loaded.steps[0]["events"]] == [EventKind.PHASE_TRANSITION.value]
    assert _content(loaded) == _reference(tmp_path, run)


def test_replaced_artifact_with_the_same_id_is_persisted(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("artifact_replace")
    _save(store, run)

    run.artifacts.put(replace(run.artifacts.get("artifact_1"), content=b"rewritten bytes"))
    _save(store, run)

    assert _content(store.load(run.id)) == _reference(tmp_path, run)


def test_cached_artifact_is_re_stored_for_a_run_missing_its_object(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    first = _make_run("artifact_owner")
    _save(store, first)
    second = _make_run("artifact_borrower")
    shared = first.artifacts.get("artifact_1")
    second.artifacts.put(shared)
    _save(store, second)

    restored = store.load(second.id)

    assert restored.artifacts == _reference(tmp_path, second)[2]


def test_marker_copies_the_shared_prefix_from_current_refs(tmp_path, statements):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("marker_copy")
    _save(store, run)
    statements.clear()

    _marker(store, run, "cp_1", 1)

    assert _ref_inserts(statements, "checkpoint_history_refs") == 1  # one INSERT ... SELECT
    checkpoint = _content(store.load_run_checkpoint(run.id, "cp_1").snapshot)
    assert checkpoint == _content(store.load(run.id))

    run.history.append_message(llm_from_dict({"role": "user", "content": "after marker"}))
    _marker(store, run, "cp_2", 2)

    assert _content(store.load_run_checkpoint(run.id, "cp_2").snapshot) == _reference(tmp_path, run)
    assert _content(store.load_run_checkpoint(run.id, "cp_1").snapshot) == checkpoint


def test_saves_after_prune_and_compact_stay_complete(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("prune_compact")
    _save(store, run)
    _marker(store, run, "cp_1", 1)
    run.history.append_message(llm_from_dict({"role": "user", "content": "second turn"}))
    _save(store, run)
    _marker(store, run, "cp_2", 2)

    store.prune_rollback_history(run.id, from_sequence=1)
    store.compact()
    run.history.append_message(llm_from_dict({"role": "user", "content": "third turn"}))
    _save(store, run)

    assert _content(store.load(run.id)) == _reference(tmp_path, run)


def test_verify_mode_rejects_an_entity_mutated_in_place(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("mutated")
    _save(store, run)

    item = next(iter(run.history.items()))
    item.content = llm_from_dict({"role": "user", "content": "silently rewritten"})

    with pytest.raises(AssertionError, match="mutated in place"):
        _save(store, run)


def test_cache_entries_die_with_their_entities(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("lifetime")
    _save(store, run)
    assert len(store.projection_cache.entities) > 0

    del run
    gc.collect()

    assert len(store.projection_cache.entities) == 0


def test_added_artifact_round_trips_through_cached_saves(tmp_path):
    artifact = Artifact(id="standalone", name="a.txt", mime_type="text/plain", uri="", content="text")
    store = SQLiteRunStore(tmp_path / "runs")
    run = _make_run("standalone")
    run.artifacts.put(artifact)
    _save(store, run)
    _save(store, run)

    assert _content(store.load(run.id)) == _reference(tmp_path, run)
