from __future__ import annotations

import json

import pytest

from austere.app.attachments import ingest_user_attachments
from austere.core.artifacts import Artifact, ArtifactRef
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolSchema,
    TextBlock,
    llm_message_text,
    tool_observation_to_llm_message,
)
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import Edge, Graph
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.persistence import (
    FileMutationOperation,
    RunCheckpoint,
    SnapshotVersionError,
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    WorkspaceMutation,
    restore_run,
    snapshot_from_dict,
    snapshot_run,
    snapshot_to_dict,
)
from austere.core.persistence.codec import _encode_event
from austere.core.persistence.snapshot import RunSnapshot
from austere.core.prompts.model import PromptLayer
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation, ToolRecovery
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.journal import ToolInvocationRecord
from tests.llm_helpers import llm_from_dict


def _make_run() -> Run:
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "make report"}))
    history.append_message(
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
        metadata=node_metadata("run_m5", "llm", "step_1"),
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
        ),
    )
    history.append_artifact_ref(ref, metadata=node_metadata("run_m5", "tools"))
    history.append_tool_observation(
        observation,
        metadata=node_metadata("run_m5", "tools", "step_2"),
    )
    history.append_summary("<summary>report created</summary>")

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

    run = Run(id="run_m5", history=history)
    run.artifacts.put(artifact)
    run.state.iteration = 3
    run.state.current_node = "llm"
    run.state.done = False
    run.state.pending_tool_calls = [ToolCall(id="call_2", name="echo", arguments='{"text": "resume"}')]
    run.state.data = {"force_compact": True, "bytes_value": b"x"}
    run.state.steps.append(step)
    run.events.append(event)
    return run


def test_m5_tool_recovery_source_round_trips_through_snapshot_codec():
    history = HistoryStore()
    observation = ToolObservation(
        tool_call_id="call_recovered",
        tool_name="read_file",
        arguments={"file_path": "/tmp/example.txt"},
        result=ToolResult(status="ok", text="content"),
        invocation_id="inv_recovered",
        recovery=ToolRecovery(source="journal", invocation_id="inv_recovered"),
    )
    history.append_tool_observation(
        observation,
        metadata=node_metadata("run_recovered", "tools", "step_recovered"),
    )
    encoded = snapshot_to_dict(snapshot_run(Run(id="run_recovered", history=history), graph_name="react"))
    restored = restore_run(encoded)

    restored_item = next(restored.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert restored_item.content.recovery == ToolRecovery(source="journal", invocation_id="inv_recovered")


def test_m5_snapshot_serializes_history_metadata_as_dict():
    history = HistoryStore()
    history.append_message(
        llm_from_dict({"role": "assistant", "content": "answer"}),
        metadata=node_metadata("run_legacy", "llm", "step_legacy"),
    )

    encoded = snapshot_to_dict(snapshot_run(Run(id="run_legacy", history=history), graph_name="react"))
    restored = restore_run(encoded)
    restored_item = next(restored.history.items(kind=HistoryItemKind.MESSAGE))

    assert encoded["history"][0]["metadata"] == {
        "node_id": "llm",
        "step_id": "step_legacy",
        "run_id": "run_legacy",
    }
    assert restored_item.metadata == HistoryMetadata(run_id="run_legacy", node_id="llm", step_id="step_legacy")


def test_m5_snapshot_runtime_instructions_round_trip():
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
        ),
        metadata={"workspace": "/tmp/project"},
    )
    snapshot = snapshot_run(
        Run(id="run_instructions", history=HistoryStore()),
        graph_name="react",
        runtime_instructions=instructions,
    )

    encoded = snapshot_to_dict(snapshot)
    restored = snapshot_from_dict(encoded)

    assert encoded["schema_version"] == 5
    assert encoded["runtime_instructions"]["layers"][0]["tags"] == ["environment", "instructions"]
    assert restored.runtime_instructions == instructions


def test_m5_snapshot_runtime_instructions_are_optional():
    snapshot = snapshot_run(Run(id="run_no_instructions", history=HistoryStore()), graph_name="react")
    encoded = snapshot_to_dict(snapshot)
    encoded.pop("runtime_instructions", None)

    restored = snapshot_from_dict(encoded)

    assert restored.runtime_instructions is None


def test_m5_snapshot_rejects_invalid_runtime_instruction_metadata():
    instructions = InstructionBundle(
        layers=(
            PromptLayer(
                name="instructions.environment",
                role="system",
                content="content",
            ),
        ),
        metadata={"path": object()},
    )
    snapshot = snapshot_run(
        Run(id="run_bad_instruction_metadata", history=HistoryStore()),
        graph_name="react",
        runtime_instructions=instructions,
    )

    with pytest.raises(SnapshotVersionError, match="non-JSON value"):
        snapshot_to_dict(snapshot)


def test_m5_snapshot_rejects_malformed_runtime_instructions():
    encoded = snapshot_to_dict(snapshot_run(Run(id="run_bad_runtime_instructions", history=HistoryStore())))
    encoded["runtime_instructions"] = {}

    with pytest.raises(SnapshotVersionError, match="runtime_instructions.layers is required"):
        snapshot_from_dict(encoded)


def test_m5_snapshot_drops_transient_user_stop_but_keeps_cancel_reason():
    run = Run(id="run_stop", history=HistoryStore())
    run.state.data = {
        InterruptStateKey.USER_STOP_REQUESTED.value: True,
        InterruptStateKey.CANCEL_REASON.value: "user requested to stop the current turn",
        "force_compact": True,
    }

    encoded = snapshot_to_dict(snapshot_run(run, graph_name="react"))

    # The transient stop flag must never be persisted, or a resumed run could
    # act on a stop it never saw. CANCEL_REASON is intentionally retained so the
    # next begin_turn() can explain unmatched pending tool calls.
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in encoded["state"]["data"]
    assert (
        encoded["state"]["data"][InterruptStateKey.CANCEL_REASON.value]
        == "user requested to stop the current turn"
    )
    assert encoded["state"]["data"]["force_compact"] is True

    # Filtering happens only at the serialization boundary; the live RunState
    # keeps the flag so in-flight nodes still see the stop in their handlers.
    assert run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] is True

    restored = restore_run(encoded)
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in restored.state.data
    assert (
        restored.state.data[InterruptStateKey.CANCEL_REASON.value]
        == "user requested to stop the current turn"
    )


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

    items = list(restored.history.items())
    assert [item.kind for item in items] == [
        HistoryItemKind.MESSAGE,
        HistoryItemKind.MESSAGE,
        HistoryItemKind.ARTIFACT,
        HistoryItemKind.TOOL_RESULT,
        HistoryItemKind.SUMMARY,
    ]
    assert restored.history.latest_summary().content == "<summary>report created</summary>"
    tool_item = list(restored.history.items(kind=HistoryItemKind.TOOL_RESULT))[0]
    assert llm_message_text(tool_observation_to_llm_message(tool_item.content)).startswith("created report")
    assert isinstance(tool_item.content.result.artifacts[0], ArtifactRef)

    artifact = restored.artifacts.get("artifact_1")
    assert artifact is not None
    assert artifact.content == b"report bytes"
    assert restored.state.steps[0].inputs.truncation_report.strategy == "test"
    assert restored.state.steps[0].events[0].kind == EventKind.TOOL_CALL_COMPLETED
    assert restored.events[0].payload["arguments"] == {"format": "txt"}


def test_m5_snapshot_round_trips_llm_tool_call_wire_arguments_and_legacy_default():
    history = HistoryStore()
    history.append_message(
        LLMMessage(
            role="assistant",
            content=[TextBlock("calling")],
            tool_calls=[
                LLMToolCall(
                    id="call_wire",
                    name="echo",
                    arguments={"text": "hi"},
                    wire_arguments='{"text":"hi"}',
                )
            ],
        )
    )
    encoded = snapshot_to_dict(snapshot_run(Run(id="run_wire", history=history), graph_name="react"))

    restored = restore_run(encoded)
    restored_message = next(restored.history.items(kind=HistoryItemKind.MESSAGE)).content
    assert restored_message.tool_calls[0].wire_arguments == '{"text":"hi"}'

    legacy = json.loads(json.dumps(encoded))
    legacy["history"][0]["content"]["tool_calls"][0].pop("wire_arguments")
    restored_legacy = restore_run(legacy)
    restored_legacy_message = next(restored_legacy.history.items(kind=HistoryItemKind.MESSAGE)).content
    assert restored_legacy_message.tool_calls[0].wire_arguments == ""


def test_m5_snapshot_filters_live_only_events_from_steps_and_top_level():
    run = _make_run()
    secret_marker = "unique-live-delta-output"
    live_step_events = [
        Event(
            run_id=run.id,
            step_id="step_2",
            node_id="tools",
            kind=EventKind.TOOL_OUTPUT_DELTA,
            payload={"name": "bash", "stream": "stdout", "text": secret_marker},
            ts=124.0,
        ),
        Event(
            run_id=run.id,
            step_id="step_2",
            node_id="llm",
            kind=EventKind.TEXT_DELTA,
            payload={"text": "live text"},
            ts=125.0,
        ),
        Event(
            run_id=run.id,
            step_id="step_2",
            node_id="llm",
            kind=EventKind.THINKING_DELTA,
            payload={"text": "live thinking"},
            ts=126.0,
        ),
    ]
    graph_live_event = Event(
        run_id=run.id,
        step_id="",
        node_id="",
        kind=EventKind.TOOL_OUTPUT_DELTA,
        payload={"name": "bash", "stream": "stdout", "text": "graph-live-output"},
        ts=127.0,
    )
    run.state.steps[0].events.extend(live_step_events)
    run.events.extend([*live_step_events, graph_live_event])

    encoded = snapshot_to_dict(snapshot_run(run))
    encoded_text = json.dumps(encoded)

    assert secret_marker not in encoded_text
    assert "graph-live-output" not in encoded_text
    assert EventKind.TOOL_OUTPUT_DELTA.value not in encoded_text
    assert EventKind.TEXT_DELTA.value not in encoded_text
    assert EventKind.THINKING_DELTA.value not in encoded_text
    assert [event["kind"] for event in encoded["steps"][0]["events"]] == [EventKind.TOOL_CALL_COMPLETED.value]


def test_m5_unserializable_tool_data_degrades_to_none():
    history = HistoryStore()
    observation = ToolObservation(
        tool_call_id="call",
        tool_name="object_tool",
        arguments={},
        result=ToolResult(status="ok", text="ok", data=object()),
    )
    history.append_tool_observation(observation)
    restored = restore_run(snapshot_run(Run(id="run_object", history=history)))

    restored_observation = list(restored.history.items(kind=HistoryItemKind.TOOL_RESULT))[0].content
    assert restored_observation.result.data is None
    assert restored_observation.result.text == "ok"


def test_m5_file_run_store_saves_loads_lists_and_deletes(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(_make_run(), graph_name="react")

    store.save(snapshot)

    loaded = store.load("run_m5")
    assert loaded.run_id == "run_m5"
    assert loaded.graph.name == "react"
    assert [item.run_id for item in store.list()] == ["run_m5"]

    store.delete("run_m5")
    assert store.list() == []


def test_m5_file_run_store_preserves_user_attachment_content_from_snapshot(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="file_user_attachment", history=HistoryStore())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    run.history.append_message(ingest_user_attachments("describe", [image_path], run.artifacts))
    store.save(snapshot_run(run, graph_name="react"))
    image_path.unlink()

    restored = restore_run(store.load(run.id))
    message = next(restored.history.items()).content
    resolved = resolve_artifact_images_for_llm([message], restored.artifacts)
    image_block = next(block for block in resolved[0].content if isinstance(block, ImageBlock))

    assert image_block.source == "base64"
    assert restored.artifacts.get(image_block.artifact_id).content == b"png bytes"


def test_m5_snapshot_round_trips_image_block_metadata_with_codec_values():
    run = Run(id="image_metadata", history=HistoryStore())
    run.history.append_message(
        LLMMessage(
            role="user",
            content=[
                ImageBlock(
                    source="artifact",
                    artifact_id="image_1",
                    mime_type="image/png",
                    metadata={"size_bytes": 9, "digest": b"abc", "shape": ("rgb", 3)},
                )
            ],
        )
    )

    restored = restore_run(snapshot_run(run, graph_name="react"))
    message = next(restored.history.items()).content
    image_block = next(block for block in message.content if isinstance(block, ImageBlock))

    assert image_block.metadata == {"size_bytes": 9, "digest": b"abc", "shape": ("rgb", 3)}


def test_file_run_store_round_trips_checkpoints_and_workspace_mutations(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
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


def test_m5_file_run_store_delete_removes_tool_invocation_sidecar(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    snapshot = snapshot_run(Run(id="run_with_journal", history=HistoryStore()), graph_name="react")
    store.save(snapshot)
    store = SQLiteRunStore(tmp_path / "runs")
    journal = SQLiteToolInvocationJournal(store)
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


def test_m5_file_run_store_record_summary_falls_back_to_first_user_message(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "please inspect the parser\nand summarize risks"}))
    snapshot = snapshot_run(Run(id="run_summary_fallback", history=history), graph_name="react")
    store.save(snapshot)

    records = store.list_records()

    assert records[0].summary == "please inspect the parser and summarize risks"


def test_m5_file_run_store_rejects_path_like_run_ids(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")

    for run_id in ("../outside", "/tmp/outside", "nested/run", ".", ""):
        with pytest.raises(ValueError, match="invalid run id"):
            store.load(run_id)


def test_m5_restore_rejects_unknown_schema_version():
    snapshot = RunSnapshot(schema_version=999, run_id="run_bad")

    with pytest.raises(SnapshotVersionError):
        restore_run(snapshot)


def test_m5_restore_rejects_v3_snapshots_after_graph_metadata_schema_bump():
    snapshot = snapshot_run(_make_run())
    legacy = snapshot_to_dict(snapshot)
    legacy["schema_version"] = 3
    legacy["graph"]["metadata"] = {"snapshot": True}

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version: 3"):
        restore_run(legacy)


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


def test_m5_snapshot_round_trips_turn_finished_event():
    run = _make_run()
    run.events.append(
        Event(
            run_id="run_m5",
            step_id="",
            node_id="",
            kind=EventKind.TURN_FINISHED,
            payload={"duration_ms": 87000, "outcome": "error"},
            ts=300.0,
        )
    )

    snapshot = snapshot_run(run)
    assert EventKind.TURN_FINISHED.value in [event["kind"] for event in snapshot.events]

    restored = restore_run(snapshot)
    turn_events = [event for event in restored.events if event.kind is EventKind.TURN_FINISHED]
    assert len(turn_events) == 1
    assert turn_events[0].step_id == ""
    assert turn_events[0].payload == {"duration_ms": 87000, "outcome": "error"}
    assert turn_events[0].ts == 300.0


def test_m5_snapshot_round_trips_background_notified_event():
    run = _make_run()
    payload = {"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]}
    run.events.append(
        Event(
            run_id="run_m5",
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload=payload,
            ts=301.0,
        )
    )

    snapshot = snapshot_run(run)
    assert EventKind.BACKGROUND_TASK_NOTIFIED.value in [event["kind"] for event in snapshot.events]

    restored = restore_run(snapshot)
    notified = [event for event in restored.events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED]
    assert len(notified) == 1
    assert notified[0].payload == payload
    assert notified[0].ts == 301.0


def test_m5_restore_skips_unknown_event_kinds():
    # 未来版本新增的 EventKind 不应让旧版本整个 run 不可加载。
    snapshot = snapshot_to_dict(snapshot_run(_make_run()))
    snapshot["events"] = [
        {
            "run_id": "run_m5",
            "step_id": "",
            "node_id": "",
            "kind": "kind_from_the_future",
            "payload": {},
            "ts": 1.0,
        }
    ]
    snapshot["steps"][0]["events"].append(
        {
            "run_id": "run_m5",
            "step_id": "step_1",
            "node_id": "tools",
            "kind": "another_future_kind",
            "payload": {},
            "ts": 2.0,
        }
    )
    # 损坏快照：kind 缺失同样降级跳过，而不是 KeyError 炸掉整个 run。
    snapshot["events"].append(
        {
            "run_id": "run_m5",
            "step_id": "",
            "node_id": "",
            "payload": {},
            "ts": 3.0,
        }
    )

    restored = restore_run(snapshot)

    assert all(event.kind in set(EventKind) for event in restored.events)
    assert all(event.kind in set(EventKind) for step in restored.state.steps for event in step.events)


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
    run = Run(id="run_resume", history=HistoryStore())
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
    run = Run(id="run_done", history=HistoryStore())

    await GraphEngine(max_auto_steps=2).run(graph, run)
    restored = restore_run(snapshot_run(run))
    await GraphEngine(max_auto_steps=2).run(graph, restored)

    assert node.calls == 1
    assert [step.node_id for step in restored.state.steps] == ["only"]


@pytest.mark.asyncio
async def test_m5_failed_node_snapshot_retries_same_node():
    run = Run(id="run_failed", history=HistoryStore())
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


def test_display_diff_persists_on_tool_result_and_completed_event():
    from austere.core.persistence.codec import _decode_tool_result, _encode_tool_result

    # display_diff round-trips through the ToolResult codec (history + journal).
    result = ToolResult(status="ok", text="Successfully updated x.py: 3 -> 3 chars", display_diff="-old\n+new")
    restored = _decode_tool_result(_encode_tool_result(result))
    assert restored.display_diff == "-old\n+new"
    assert restored.text == "Successfully updated x.py: 3 -> 3 chars"

    # The completed event carries display_diff and it is NOT stripped at the
    # persistence boundary (unlike the old transient preview), so event-backed
    # replay renders the diff.
    event = Event(
        run_id="run-1",
        step_id="step-1",
        node_id="tools",
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload={
            "name": "update_file",
            "status": "ok",
            "text": "Successfully updated x.py: 3 -> 3 chars",
            "display_diff": "-old\n+new",
        },
    )
    encoded = _encode_event(event)
    assert encoded["payload"]["display_diff"] == "-old\n+new"


def test_m5_subagent_progress_is_live_only_and_notified_round_trips():
    run = _make_run()
    progress = Event(
        run_id=run.id,
        step_id="",
        node_id="",
        kind=EventKind.SUBAGENT_PROGRESS,
        payload={"task_id": "aaaabbbbcccc", "phase": "tool_call", "action": "→ read_file(a.py)"},
        ts=130.0,
    )
    notified = Event(
        run_id=run.id,
        step_id="",
        node_id="",
        kind=EventKind.SUBAGENT_TASK_NOTIFIED,
        payload={"tasks": [{"task_id": "aaaabbbbcccc", "status": "completed"}]},
        ts=131.0,
    )
    run.events.extend([progress, notified])

    encoded = snapshot_to_dict(snapshot_run(run))
    encoded_text = json.dumps(encoded)

    # 进度事件 live-only(正常路径根本不入 run.events,这里是防御回归);
    # 完成通知事件持久化,回放渲染完成块。
    assert EventKind.SUBAGENT_PROGRESS.value not in encoded_text
    assert EventKind.SUBAGENT_TASK_NOTIFIED.value in encoded_text
    restored = restore_run(snapshot_from_dict(encoded))
    persisted_kinds = [event.kind for event in restored.events]
    assert EventKind.SUBAGENT_PROGRESS not in persisted_kinds
    assert EventKind.SUBAGENT_TASK_NOTIFIED in persisted_kinds
