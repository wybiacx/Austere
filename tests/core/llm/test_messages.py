from __future__ import annotations

import pytest

from austere.core.artifacts import Artifact
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolResult,
    TextBlock,
    serialize_llm_message_to_openai_chat,
    serialize_llm_messages_to_openai_chat,
    tool_observation_to_llm_message,
)
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult


def _image_tool_message(call_id: str, artifact_id: str, *, text: str = "read") -> LLMMessage:
    content: list = [
        TextBlock(text),
        ImageBlock(source="base64", data="aGk=", mime_type="image/png", artifact_id=artifact_id),
    ]
    return LLMMessage(
        role="tool",
        content=content,
        tool_result=LLMToolResult(tool_call_id=call_id, content=content),
    )


def test_phase1_llm_message_invariants():
    with pytest.raises(ValueError, match="requires tool_result"):
        LLMMessage(role="tool")

    with pytest.raises(ValueError, match="only valid for assistant"):
        LLMMessage(role="user", tool_calls=[LLMToolCall(id="call_1", name="echo", arguments={})])

    with pytest.raises(ValueError, match="only valid for role"):
        LLMMessage(
            role="assistant",
            tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("ok")]),
        )


def test_phase0_tool_observation_to_message_appends_artifact_summaries():
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="write_report",
        arguments={"path": "report.txt"},
        result=ToolResult(
            status="ok",
            text="created",
            artifacts=[
                Artifact(
                    id="artifact_1",
                    name="report.txt",
                    mime_type="text/plain",
                    uri="file:///tmp/report.txt",
                )
            ],
        ),
    )

    assert serialize_llm_message_to_openai_chat(tool_observation_to_llm_message(observation)) == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "created\n\nArtifacts:\nArtifact artifact_1: file:///tmp/report.txt (text/plain)",
    }


def test_search_observation_projects_only_compact_text_not_structured_data():
    text = 'Search: 1 match in 1 file\nFile: "/workspace/app.py"\n2: needle'
    observation = ToolObservation(
        tool_call_id="search_1",
        tool_name="rg",
        arguments={"pattern": "needle"},
        result=ToolResult(
            status="ok",
            text=text,
            data={
                "matches": [{"file": "/workspace/app.py", "relative_path": "app.py", "line": 2, "text": "needle"}],
                "match_count_returned": 1,
                "truncated": False,
            },
        ),
    )

    message = tool_observation_to_llm_message(observation)

    assert message.content == [TextBlock(text)]
    assert serialize_llm_message_to_openai_chat(message) == {
        "role": "tool",
        "tool_call_id": "search_1",
        "content": text,
    }
    assert "data" not in message.metadata
    assert "data" not in message.tool_result.metadata


def test_tool_observation_image_artifact_projects_image_block():
    # Image-mime artifacts additionally project as ImageBlocks (capability
    # gating lives at the tool layer); the text summary line stays as the
    # strip/compact remnant, and metadata carries only size_bytes so the
    # projection is byte-identical across the engine's Artifact→ArtifactRef
    # swap.
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="read_file",
        arguments={"file_path": "shot.png"},
        result=ToolResult(
            status="ok",
            text="Read image file: shot.png (image/png, 9 bytes)",
            artifacts=[
                Artifact(
                    id="artifact_img",
                    name="shot.png",
                    kind="image",
                    mime_type="image/png",
                    content=b"png bytes",
                    metadata={"source": "read_file", "size_bytes": 9, "local_path": "/tmp/shot.png"},
                )
            ],
        ),
    )

    message = tool_observation_to_llm_message(observation)

    assert message.tool_result is not None
    assert message.content is message.tool_result.content
    text_block, image_block = message.tool_result.content
    assert isinstance(text_block, TextBlock)
    assert "Read image file" in text_block.text
    assert "Artifacts:" in text_block.text
    assert image_block == ImageBlock(
        source="artifact",
        artifact_id="artifact_img",
        mime_type="image/png",
        metadata={"size_bytes": 9},
    )

    ref_observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="read_file",
        arguments={"file_path": "shot.png"},
        result=ToolResult(
            status="ok",
            text="Read image file: shot.png (image/png, 9 bytes)",
            artifacts=[observation.result.artifacts[0].to_ref()],
        ),
    )
    assert tool_observation_to_llm_message(ref_observation).tool_result.content == message.tool_result.content


def test_chat_serializer_bridges_tool_result_images_into_user_message():
    # The Chat Completions API rejects image parts in role="tool": the tool
    # message carries a deterministic placeholder and the image rides one
    # injected user message after the contiguous tool run (both results'
    # images, run-ordered), keeping every tool message directly behind its
    # assistant tool_calls message.
    assistant = LLMMessage(
        role="assistant",
        tool_calls=[
            LLMToolCall(id="call_1", name="read_file", arguments={}),
            LLMToolCall(id="call_2", name="read_file", arguments={}),
        ],
    )
    serialized = serialize_llm_messages_to_openai_chat(
        [
            assistant,
            _image_tool_message("call_1", "artifact_a"),
            _image_tool_message("call_2", "artifact_b"),
            LLMMessage(role="user", content=[TextBlock("next")]),
        ]
    )

    assert [entry["role"] for entry in serialized] == ["assistant", "tool", "tool", "user", "user"]
    assert serialized[1]["content"] == "read\n[image artifact_a attached in the following user message]"
    assert serialized[2]["content"] == "read\n[image artifact_b attached in the following user message]"
    bridge = serialized[3]
    assert bridge["content"] == [
        {"type": "text", "text": "[image output of tool call call_1]"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGk="}},
        {"type": "text", "text": "[image output of tool call call_2]"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGk="}},
    ]
    assert serialized[4]["content"] == "next"


def test_chat_serializer_text_only_tool_run_stays_unchanged():
    content: list = [TextBlock("plain result")]
    tool_message = LLMMessage(
        role="tool",
        content=content,
        tool_result=LLMToolResult(tool_call_id="call_1", content=content),
    )
    serialized = serialize_llm_messages_to_openai_chat([tool_message])

    assert serialized == [{"role": "tool", "tool_call_id": "call_1", "content": "plain result"}]


def test_phase0_tool_observation_projection_splits_provider_and_display_channels():
    # provider_metadata is provider protocol data and stays in the projected
    # message metadata; display_metadata (e.g. exit_plan_mode's approved plan)
    # and display_diff are display-only channels — events and replay payloads
    # carry them to the UI, and the LLM projection deliberately drops them.
    # The "never projected to the LLM" contract is this function's, not a
    # side effect of adapters ignoring message metadata.
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="exit_plan_mode",
        arguments={},
        result=ToolResult(
            status="ok",
            text="approved",
            provider_metadata={"provider_state": "session-42"},
            display_metadata={"plan_document": "# Plan\n1. Do it\n"},
            display_diff="--- a\n+++ b\n@@ -1 +1 @@\n-x\n+y",
        ),
    )

    message = tool_observation_to_llm_message(observation)
    assert message.metadata["provider_metadata"] == {"provider_state": "session-42"}
    assert "display_metadata" not in message.metadata
    assert "display_diff" not in message.metadata
    assert "plan_document" not in str(message.metadata)
    assert message.tool_result is not None
    assert "display_metadata" not in message.tool_result.metadata
