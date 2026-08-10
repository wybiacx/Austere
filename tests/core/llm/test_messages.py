from __future__ import annotations

import pytest

from austere.core.artifacts import Artifact
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolCall,
    LLMToolResult,
    TextBlock,
    serialize_llm_message_to_openai_chat,
    tool_observation_to_llm_message,
)
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult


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
