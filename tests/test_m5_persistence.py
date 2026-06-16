from __future__ import annotations

import json

import pytest

from austere.app.attachments import ingest_user_attachments
from austere.core.artifacts import Artifact, ArtifactRef
from austere.core.context.memory_store import ItemKind, MemoryStore
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import ImageBlock, LLMToolSchema, llm_message_text, tool_observation_to_llm_message
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import Edge, Graph
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.persistence import (
    FileMutationOperation,
    FileRunStore,
    FileToolInvocationJournal,
    RunCheckpoint,
    SnapshotDecodeError,
    SnapshotVersionError,
    WorkspaceMutation,
    restore_run,
    snapshot_run,
    snapshot_to_dict,
)
from austere.core.persistence.snapshot import RunSnapshot
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.call import ToolCall
from austere.core.tools.journal import ToolInvocationRecord, ToolInvocationStatus
from austere.core.tools.observation import ToolObservation
from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.result import ToolResult
from tests.llm_helpers import llm_from_dict


def _make_run() -> Run:
    memory = MemoryStore()
    memory.append_message(llm_from_dict({"role": "user", "content": "make report"}))
    memory.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "make_artifact", "arguments": "{}"},
                    }
                ],
            }
        ),
        metadata={"node_id": "llm", "step_id": "step_1", "run_id": "run_m5"},
    )
    artifact = Artifact(
        id="artifact_1",
        name="report.txt",
        mime_type="text/plain",
        uri="/tmp/report.txt",
        content=b"report bytes",
        metadata={"source": "test"},
    )
    ref = artifact.to_ref()
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="make_artifact",
        arguments={"format": "txt"},
        result=ToolResult(
            status="ok",
            text="created report",
            data={"path": "/tmp/report.txt"},
            artifacts=[ref],
            duration_ms=12,
            metadata={"policy_decision": "allow"},
        ),
    )
    memory.append_artifact_ref(ref, metadata={"node_id": "tools", "run_id": "run_m5"})
    memory.append_tool_observation(
        observation,
        metadata={"node_id": "tools", "step_id": "step_2", "run_id": "run_m5"},
    )
    memory.append_summary("<summary>report created</summary>")

    event = Event(
        run_id="run_m5",
        step_id="step_2",
        node_id="tools",
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload={"name": "make_artifact", "arguments": {"format": "txt"}},
        ts=123.0,
    )
    step = Step(
        id="step_2",
        node_id="tools",
        inputs=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "user", "content": "make report"}]],
            llm_tools=[LLMToolSchema(name="make_artifact", description="", input_schema={"type": "object"})],
            estimated_tokens=42,
            truncation_report=TruncationReport(
                original_tokens=42,
                final_tokens=42,
                overflow_tokens=0,
                strategy="test",
            ),
        ),
        output=StepOutput(
            text="",
            tool_observations=[observation],
            outcome="",
        ),
        usage=Usage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
        duration_ms=20,
        events=[event],
    )

    run = Run(id="run_m5", memory=memory)
    run.artifacts.put(artifact)
    run.state.iteration = 3
    run.state.current_node = "llm"
    run.state.done = False
    run.state.pending_tool_calls = [ToolCall(id="call_2", name="echo", arguments='{"text": "resume"}')]
    run.state.data = {"force_compact": True, "bytes_value": b"x"}
    run.state.steps.append(step)
    run.events.append(event)
    return run


def test_m5_snapshot_round_trips_run_state_memory_steps_events_and_artifacts():
    run = _make_run()

    snapshot = snapshot_run(run, graph_name="react", graph_version=1)
    encoded = snapshot_to_dict(snapshot)
    json.dumps(encoded)
    encoded_inputs = encoded["steps"][0]["inputs"]
    assert "messages" not in encoded_inputs
    assert "tools" not in encoded_inputs
    assert encoded_inputs["llm_messages"][0]["role"] == "user"
    assert encoded_inputs["llm_tools"][0]["name"] == "make_artifact"
    restored = restore_run(snapshot)

    assert restored.id == run.id
    assert restored.state.iteration == 3
    assert restored.state.current_node == "llm"
    assert restored.state.done is False
    assert restored.state.pending_tool_calls == [ToolCall(id="call_2", name="echo", arguments='{"text": "resume"}')]
    assert restored.state.data["force_compact"] is True
    assert restored.state.data["bytes_value"] == b"x"

    items = list(restored.memory.items())
    assert [item.kind for item in items] == [
        ItemKind.MESSAGE,
        ItemKind.MESSAGE,
        ItemKind.ARTIFACT,
        ItemKind.TOOL_RESULT,
        ItemKind.SUMMARY,
    ]
    assert restored.memory.latest_summary().content == "<summary>report created</summary>"
    tool_item = list(restored.memory.items(kind=ItemKind.TOOL_RESULT))[0]
    assert llm_message_text(tool_observation_to_llm_message(tool_item.content)).startswith("created report")
    assert isinstance(tool_item.content.result.artifacts[0], ArtifactRef)

    artifact = restored.artifacts.get("artifact_1")
    assert artifact is not None
    assert artifact.content == b"report bytes"
    assert restored.state.steps[0].inputs.truncation_report.strategy == "test"
    assert restored.state.steps[0].events[0].kind == EventKind.TOOL_CALL_COMPLETED
    assert restored.events[0].payload["arguments"] == {"format": "txt"}


def test_m5_unserializable_tool_data_degrades_to_none():
    memory = MemoryStore()
    observation = ToolObservation(
        tool_call_id="call",
        tool_name="object_tool",
        arguments={},
        result=ToolResult(status="ok", text="ok", data=object()),
    )
    memory.append_tool_observation(observation)
    restored = restore_run(snapshot_run(Run(id="run_object", memory=memory)))

    restored_observation = list(restored.memory.items(kind=ItemKind.TOOL_RESULT))[0].content
    assert restored_observation.result.data is None
    assert restored_observation.result.text == "ok"


def test_m5_file_run_store_saves_loads_lists_and_deletes(tmp_path):
    store = FileRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run(), graph_name="react")

    store.save(snapshot)

    loaded = store.load("run_m5")
    assert loaded.run_id == "run_m5"
    assert loaded.graph.name == "react"
    assert [item.run_id for item in store.list()] == ["run_m5"]

    store.delete("run_m5")
    assert store.list() == []


def test_m5_file_run_store_preserves_user_attachment_content_from_snapshot(tmp_path):
    store = FileRunStore(tmp_path / "runs")
    run = Run(id="file_user_attachment", memory=MemoryStore())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    run.memory.append_message(ingest_user_attachments("describe", [image_path], run.artifacts))
    store.save(snapshot_run(run, graph_name="react"))
    image_path.unlink()

    restored = restore_run(store.load(run.id))
    message = next(restored.memory.items()).content
    resolved = resolve_artifact_images_for_llm([message], restored.artifacts)
    image_block = next(block for block in resolved[0].content if isinstance(block, ImageBlock))

    assert image_block.source == "base64"
    assert restored.artifacts.get(image_block.artifact_id).content == b"png bytes"


def test_m5_file_tool_invocation_journal_round_trips_lifecycle(tmp_path):
    journal = FileToolInvocationJournal(tmp_path / "runs")
    record = ToolInvocationRecord(
        invocation_id="run_file_journal:step_1:call_1:1",
        run_id="run_file_journal",
        step_id="step_1",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="bash",
        arguments={"command": "echo ok"},
        risk=RiskLevel.RUNS_CODE,
        provider="local",
    )

    journal.record_planned(record)
    journal.record_started(record.invocation_id)
    journal.record_finished(record.invocation_id, ToolResult(status="ok", text="ok"))

    restored = journal.get(record.invocation_id)
    assert restored is not None
    assert restored.status == ToolInvocationStatus.COMPLETED
    assert restored.result.text == "ok"
    assert restored.arguments == {"command": "echo ok"}
    assert restored.risk == RiskLevel.RUNS_CODE
    assert [item.invocation_id for item in journal.records_for_run("run_file_journal")] == [record.invocation_id]

    journal_path = tmp_path / "runs" / "run_file_journal" / "tool_invocations.jsonl"
    assert len(journal_path.read_text(encoding="utf-8").splitlines()) == 3


def test_file_run_store_round_trips_checkpoints_and_workspace_mutations(tmp_path):
    store = FileRunStore(tmp_path / "runs")
    run = _make_run()
    snapshot = snapshot_run(run, graph_name="react")
    store.save(snapshot)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_file",
        run_id=run.id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
        summary="make report",
    )
    store.save_run_checkpoint(checkpoint)
    store.record_workspace_mutation(
        WorkspaceMutation(
            mutation_id="mut_file",
            run_id=run.id,
            checkpoint_id=checkpoint.checkpoint_id,
            step_id="step_1",
            invocation_id="inv_1",
            tool_name="update_file",
            operations=(
                FileMutationOperation(
                    path=str(tmp_path / "report.txt"),
                    operation_type="update",
                    existed_before=True,
                    before_hash="before",
                    after_hash="after",
                    before_content=b"old",
                    before_mode=0o644,
                    after_mode=0o644,
                ),
            ),
        )
    )

    assert store.load_run_checkpoint(run.id, "cp_file").checkpoint_id == "cp_file"
    mutation = store.list_workspace_mutations(run.id, after_sequence=0)[0]

    assert mutation.tool_name == "update_file"
    assert mutation.operations[0].before_content == b"old"


def test_file_run_store_checkpoint_load_rejects_unsupported_snapshot_schema(tmp_path):
    store = FileRunStore(tmp_path / "runs")
    run = _make_run()
    snapshot = snapshot_run(run, graph_name="react")
    store.save(snapshot)
    checkpoint = RunCheckpoint(
        checkpoint_id="cp_old_schema",
        run_id=run.id,
        sequence=1,
        kind="turn_start",
        snapshot=snapshot,
        summary="make report",
    )
    store.save_run_checkpoint(checkpoint)
    checkpoint_path = next((tmp_path / "runs" / run.id / "checkpoints").glob("*-cp_old_schema.json"))
    data = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    data["snapshot"]["schema_version"] = 999
    checkpoint_path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version"):
        store.load_run_checkpoint(run.id, checkpoint.checkpoint_id)


def test_m5_file_tool_invocation_journal_marks_started_unknown_after_crash(tmp_path):
    journal = FileToolInvocationJournal(tmp_path / "runs")
    record = ToolInvocationRecord(
        invocation_id="run_file_unknown:step_1:call_1:1",
        run_id="run_file_unknown",
        step_id="step_1",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="bash",
        arguments={"command": "touch x"},
        risk=RiskLevel.RUNS_CODE,
        provider="local",
    )
    journal.record_planned(record)
    journal.record_started(record.invocation_id)

    marked = journal.mark_unknown_after_crash("run_file_unknown")

    assert [record.invocation_id for record in marked] == ["run_file_unknown:step_1:call_1:1"]
    restored = journal.get(record.invocation_id)
    assert restored.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH
    assert restored.result.status == "error"
    assert restored.result.metadata["unknown_after_crash"] is True


def test_m5_file_run_store_delete_removes_tool_invocation_sidecar(tmp_path):
    store = FileRunStore(tmp_path / "runs")
    snapshot = snapshot_run(Run(id="run_with_journal", memory=MemoryStore()), graph_name="react")
    store.save(snapshot)
    journal = FileToolInvocationJournal(tmp_path / "runs")
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id="run_with_journal:step_1:call_1:1",
            run_id="run_with_journal",
            step_id="step_1",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "echo ok"},
        )
    )

    store.delete("run_with_journal")

    assert not (tmp_path / "runs" / "run_with_journal").exists()


def test_m5_file_run_store_lists_records_and_marks_corrupted_snapshots(tmp_path):
    store = FileRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run(), graph_name="react", graph_metadata={"workspaces": ["/workspace"]})
    store.save(snapshot)
    bad_dir = tmp_path / "runs" / "bad-run"
    bad_dir.mkdir(parents=True)
    (bad_dir / "snapshot.json").write_text("{not json", encoding="utf-8")

    records = store.list_records()

    assert [(record.run_id, record.status) for record in records] == [
        ("bad-run", "corrupted"),
        ("run_m5", "incomplete"),
    ]
    assert records[0].error
    assert records[1].graph_name == "react"
    assert records[1].workspace == "/workspace"
    assert records[1].workspaces == ("/workspace",)
    assert records[1].summary == "<summary>report created</summary>"
    assert [snapshot.run_id for snapshot in store.list()] == ["run_m5"]


def test_m5_file_run_store_record_summary_falls_back_to_first_user_message(tmp_path):
    store = FileRunStore(tmp_path / "runs")
    memory = MemoryStore()
    memory.append_message(llm_from_dict({"role": "user", "content": "please inspect the parser\nand summarize risks"}))
    snapshot = snapshot_run(Run(id="run_summary_fallback", memory=memory), graph_name="react")
    store.save(snapshot)

    records = store.list_records()

    assert records[0].summary == "please inspect the parser and summarize risks"


def test_m5_file_run_store_load_reports_decode_and_version_errors(tmp_path):
    store = FileRunStore(tmp_path / "runs")
    bad_dir = tmp_path / "runs" / "bad-json"
    bad_dir.mkdir(parents=True)
    (bad_dir / "snapshot.json").write_text("{bad", encoding="utf-8")

    with pytest.raises(SnapshotDecodeError, match="failed to read saved run"):
        store.load("bad-json")

    version_dir = tmp_path / "runs" / "bad-version"
    version_dir.mkdir(parents=True)
    version_snapshot = snapshot_to_dict(snapshot_run(_make_run()))
    version_snapshot["run_id"] = "bad-version"
    version_snapshot["schema_version"] = 999
    (version_dir / "snapshot.json").write_text(json.dumps(version_snapshot), encoding="utf-8")

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version"):
        store.load("bad-version")


def test_m5_file_run_store_delete_does_not_remove_unknown_files(tmp_path):
    store = FileRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run(), graph_name="react")
    store.save(snapshot)
    run_dir = tmp_path / "runs" / "run_m5"
    extra = run_dir / "keep.txt"
    extra.write_text("do not delete", encoding="utf-8")

    store.delete("run_m5")

    assert extra.exists()
    assert run_dir.exists()
    assert store.list() == []


def test_m5_file_run_store_rejects_path_like_run_ids(tmp_path):
    store = FileRunStore(tmp_path / "runs")

    for run_id in ("../outside", "/tmp/outside", "nested/run", ".", ""):
        with pytest.raises(ValueError, match="invalid run id"):
            store.load(run_id)


def test_m5_restore_rejects_unknown_schema_version():
    snapshot = RunSnapshot(schema_version=999, run_id="run_bad")

    with pytest.raises(SnapshotVersionError):
        restore_run(snapshot)


def test_m5_restore_rejects_legacy_step_inputs_with_tools_but_no_llm_messages():
    snapshot = snapshot_to_dict(snapshot_run(_make_run()))
    inputs = snapshot["steps"][0]["inputs"]
    inputs.pop("llm_messages")
    inputs.pop("llm_tools")
    inputs["messages"] = []
    inputs["tools"] = [{"type": "function", "function": {"name": "make_artifact"}}]

    with pytest.raises(SnapshotVersionError, match="expected llm_messages/llm_tools"):
        restore_run(snapshot)


def test_m5_snapshot_does_not_double_store_step_scoped_events():
    run = _make_run()
    run_completed = Event(
        run_id="run_m5",
        step_id="",
        node_id="",
        kind=EventKind.RUN_COMPLETED,
        payload={},
        ts=200.0,
    )
    run.events.append(run_completed)

    snapshot = snapshot_run(run)

    # Top-level events must only contain graph-level events (step_id == "").
    # Step-scoped events live inside their owning Step.
    assert [event["kind"] for event in snapshot.events] == [EventKind.RUN_COMPLETED.value]
    assert all(not event["step_id"] for event in snapshot.events)

    restored = restore_run(snapshot)
    kinds = [event.kind for event in restored.events]
    assert EventKind.TOOL_CALL_COMPLETED in kinds  # came from step.events
    assert EventKind.RUN_COMPLETED in kinds  # came from top-level
    assert kinds.count(EventKind.TOOL_CALL_COMPLETED) == 1  # no duplication


def test_m5_restore_is_backwards_compatible_with_legacy_full_event_list():
    # Build a snapshot dict in the legacy shape (every event at top level,
    # including step-scoped ones) and assert restore_run does not duplicate.
    snapshot = snapshot_run(_make_run())
    legacy_dict = snapshot_to_dict(snapshot)
    step_event_data = legacy_dict["steps"][0]["events"][0]
    legacy_dict["events"] = [step_event_data]  # mimic old codec output

    restored = restore_run(legacy_dict)
    kinds = [event.kind for event in restored.events]
    assert kinds.count(EventKind.TOOL_CALL_COMPLETED) == 1


class TextNode:
    def __init__(self, id: str, text: str):
        self.id = id
        self.text = text
        self.calls = 0

    async def run(self, ctx: NodeContext) -> NodeResult:
        self.calls += 1
        return NodeResult(
            llm_messages=[llm_from_dict({"role": "assistant", "content": self.text})],
            output_text=self.text,
        )


class FailOnceNode:
    id = "fail"

    async def run(self, ctx: NodeContext) -> NodeResult:
        if not ctx.state.data.get("failed_once"):
            ctx.state.data["failed_once"] = True
            raise RuntimeError("boom")
        return NodeResult(
            llm_messages=[llm_from_dict({"role": "assistant", "content": "recovered"})],
            output_text="recovered",
        )


@pytest.mark.asyncio
async def test_m5_graph_engine_checkpoint_restores_next_node_boundary():
    run = Run(id="run_resume", memory=MemoryStore())
    start = TextNode("start", "start")
    middle = TextNode("middle", "middle")
    end = TextNode("end", "end")
    graph = Graph(
        nodes={"start": start, "middle": middle, "end": end},
        entry="start",
        edges=[Edge("start", "middle"), Edge("middle", "end")],
    )
    snapshots = []

    with pytest.raises(RuntimeError, match="max_auto_steps=1"):
        await GraphEngine(max_auto_steps=1).run(
            graph,
            run,
            checkpoint=lambda current_run: snapshots.append(snapshot_run(current_run)),
        )

    assert snapshots[-1].state["current_node"] == "middle"
    restored = restore_run(snapshots[-1])

    await GraphEngine(max_auto_steps=5).run(graph, restored)

    assert restored.state.done is True
    assert [step.node_id for step in restored.state.steps] == ["start", "middle", "end"]
    assert start.calls == 1
    assert middle.calls == 1
    assert end.calls == 1


@pytest.mark.asyncio
async def test_m5_graph_engine_completed_run_does_not_rerun():
    node = TextNode("only", "done")
    graph = Graph(nodes={"only": node}, entry="only")
    run = Run(id="run_done", memory=MemoryStore())

    await GraphEngine(max_auto_steps=2).run(graph, run)
    restored = restore_run(snapshot_run(run))
    await GraphEngine(max_auto_steps=2).run(graph, restored)

    assert node.calls == 1
    assert [step.node_id for step in restored.state.steps] == ["only"]


@pytest.mark.asyncio
async def test_m5_failed_node_snapshot_retries_same_node():
    run = Run(id="run_failed", memory=MemoryStore())
    graph = Graph(nodes={"fail": FailOnceNode()}, entry="fail")
    snapshots = []

    with pytest.raises(RuntimeError, match="boom"):
        await GraphEngine(max_auto_steps=2).run(
            graph,
            run,
            checkpoint=lambda current_run: snapshots.append(snapshot_run(current_run)),
        )

    assert snapshots[-1].state["current_node"] == "fail"
    assert snapshots[-1].state["done"] is False
    restored = restore_run(snapshots[-1])

    await GraphEngine(max_auto_steps=2).run(graph, restored)

    assert restored.state.done is True
    assert [step.node_id for step in restored.state.steps] == ["fail", "fail"]
    assert restored.state.steps[0].output.error == "RuntimeError: boom"
    assert restored.state.steps[-1].output.text == "recovered"
