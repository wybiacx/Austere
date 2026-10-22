from __future__ import annotations

import json

import pytest

from austere.core.artifacts import ArtifactRef
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    TextBlock,
    llm_message_text,
    tool_observation_to_llm_message,
)
from austere.core.persistence import (
    SnapshotVersionError,
    restore_run,
    snapshot_from_dict,
    snapshot_run,
    snapshot_to_dict,
)
from austere.core.prompts.model import PromptLayer
from austere.core.runtime.event import EventKind
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.run import Run
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation, ToolRecovery
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.persistence_snapshot import _make_run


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

    assert encoded["schema_version"] == 6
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
    assert encoded["state"]["data"][InterruptStateKey.CANCEL_REASON.value] == "user requested to stop the current turn"
    assert encoded["state"]["data"]["force_compact"] is True

    # Filtering happens only at the serialization boundary; the live RunState
    # keeps the flag so in-flight nodes still see the stop in their handlers.
    assert run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] is True

    restored = restore_run(encoded)
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in restored.state.data
    assert restored.state.data[InterruptStateKey.CANCEL_REASON.value] == "user requested to stop the current turn"


def test_post_summary_context_round_trips_without_changing_inputs_or_legacy_output():
    from austere.core.context.window import ContextUsageSnapshot

    run = _make_run()
    original = snapshot_run(run, graph_name="react", graph_version=1)
    assert "post_summary_context" not in original.steps[0]["output"]
    assert restore_run(original).state.steps[0].output.post_summary_context is None
    usage = ContextUsageSnapshot(100, 170, 5, 1.7, 1, "provider:model")
    run.state.steps[0].output.post_summary_context = usage

    snapshot = snapshot_run(run, graph_name="react", graph_version=1)
    encoded = snapshot_to_dict(snapshot)
    restored = restore_run(snapshot_from_dict(json.loads(json.dumps(encoded))))

    assert restored.state.steps[0].output.post_summary_context == usage
    assert snapshot.steps[0]["inputs"] == original.steps[0]["inputs"]
    assert snapshot.steps[0]["usage"] == original.steps[0]["usage"]
    assert set(snapshot.steps[0]["output"]["post_summary_context"]) == {
        "estimated_tokens",
        "calibrated_tokens",
        "overflow_tokens",
        "calibration_ratio",
        "estimator_version",
        "model_source",
    }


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
    assert restored.state.steps[0].inputs.calibrated_tokens == 63
    assert restored.state.steps[0].inputs.estimator_version == 1
    assert restored.state.steps[0].inputs.truncation_report.calibration_ratio == 1.5
    assert restored.state.steps[0].events[0].kind == EventKind.TOOL_CALL_COMPLETED
    assert restored.events[0].payload["arguments"] == {"format": "txt"}


def test_legacy_step_restores_calibration_defaults_without_becoming_an_anchor():
    from austere.core.context.calibration import latest_calibration_anchor
    from austere.core.context.token_counter import TOKEN_ESTIMATOR_VERSION

    run = _make_run()
    step = run.state.steps[0]
    step.node_id = "llm"
    step.inputs.estimator_version = TOKEN_ESTIMATOR_VERSION
    step.inputs.model_source = "provider:model"
    assert latest_calibration_anchor(run.state.steps) is not None
    encoded = snapshot_to_dict(snapshot_run(run))
    del encoded["steps"][0]["inputs"]["estimator_version"]
    del encoded["steps"][0]["inputs"]["model_source"]

    restored = restore_run(encoded)

    assert restored.state.steps[0].inputs.estimator_version == 0
    assert restored.state.steps[0].inputs.model_source == ""
    assert latest_calibration_anchor(restored.state.steps) is None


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


def test_search_text_and_structured_data_round_trip_independently():
    text = 'Search: 1 match in 1 file\nFile: "austere://memory/global/facts.md"\n2: needle'
    data = {
        "matches": [{"file": "austere://memory/global/facts.md", "line": 2, "text": "needle", "text_truncated": True}],
        "match_count_returned": 1,
        "truncated": True,
    }
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="search_1",
            tool_name="grep",
            arguments={"pattern": "needle"},
            result=ToolResult(status="ok", text=text, data=data),
        )
    )
    encoded = snapshot_to_dict(snapshot_run(Run(id="search_result", history=history)))

    restored = restore_run(json.loads(json.dumps(encoded)))
    observation = next(restored.history.items(kind=HistoryItemKind.TOOL_RESULT)).content

    assert observation.result.text == text
    assert observation.result.data == data
    assert llm_message_text(tool_observation_to_llm_message(observation)) == text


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


def test_journal_encode_omits_exempt_artifact_content_but_snapshot_keeps_it():
    # The content exemption covers every source whose bytes are guaranteed in
    # run.artifacts (user_attachment AND read_file): per-observation/journal
    # encodes would otherwise store a redundant ~1.33x base64 copy per image
    # read, outside the artifact entities' sha256 dedup. Other sources keep
    # their bytes — the whitelist is deliberate (see codec.py).
    from austere.core.artifacts import Artifact
    from austere.core.orchestration.metadata import GraphMetadata
    from austere.core.persistence.codec import _decode_value, _encode_tool_result, snapshot_run

    def _image_artifact(source: str | None) -> Artifact:
        metadata = {"size_bytes": 9, "local_path": "/tmp/shot.png"}
        if source is not None:
            metadata["source"] = source
        return Artifact(name="shot.png", kind="image", mime_type="image/png", content=b"png bytes", metadata=metadata)

    def _encoded_content(source: str | None):
        result = ToolResult(status="ok", text="ok", artifacts=[_image_artifact(source)])
        return _encode_tool_result(result)["artifacts"][0]["value"]["content"]

    assert _encoded_content("read_file") is None
    assert _encoded_content("user_attachment") is None
    assert _decode_value(_encoded_content("web_fetch")) == b"png bytes"
    assert _decode_value(_encoded_content(None)) == b"png bytes"

    # Run-level snapshots are the durable byte home and keep exempt content.
    run = Run(id="exempt", history=HistoryStore())
    run.artifacts.put(_image_artifact("read_file"))
    snapshot = snapshot_run(run, graph_name="react", graph_metadata=GraphMetadata(workspaces=("/workspace",)))
    assert _decode_value(snapshot.artifacts[0]["content"]) == b"png bytes"
