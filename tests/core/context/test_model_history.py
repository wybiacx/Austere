from __future__ import annotations

from copy import deepcopy

import pytest

from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm.anthropic_messages import serialize_llm_messages_to_anthropic
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolCall,
    ReasoningContent,
    TextBlock,
    serialize_llm_messages_to_openai_chat,
)
from austere.core.llm.openai_responses import serialize_llm_messages_to_openai_responses
from austere.core.persistence import restore_run, snapshot_run, snapshot_to_dict
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage


def _message():
    return LLMMessage(
        role="assistant",
        content=[TextBlock("portable answer")],
        tool_calls=[LLMToolCall(id="call_1", name="echo", arguments={})],
        reasoning=ReasoningContent(
            text="private thought",
            details=[
                {"type": "thinking", "thinking": "private thought", "signature": "signed-block"},
            ],
            metadata={"wire_format": "anthropic_messages"},
        ),
        metadata={"responses_output_items": [{"type": "reasoning", "encrypted_content": "encrypted-block"}]},
    )


@pytest.mark.asyncio
async def test_foreign_reasoning_is_projected_out_but_portable_dialog_and_history_remain():
    history = HistoryStore()
    original = _message()
    before = deepcopy(original)
    history.append_message(original, metadata=HistoryMetadata(model_source="A"))
    window = await AdaptiveHistoryBuilder(token_budget=10000, model_source="B").build(history, node_id="llm")
    projected = window.llm_messages[0]
    assert window.model_source == "B"
    assert projected.reasoning is None
    assert "responses_output_items" not in projected.metadata
    assert projected.content == original.content
    assert projected.tool_calls == original.tool_calls
    assert original == before
    for payload in (
        serialize_llm_messages_to_anthropic(window.llm_messages),
        serialize_llm_messages_to_openai_chat(window.llm_messages),
        serialize_llm_messages_to_openai_responses(window.llm_messages),
    ):
        assert "portable answer" in str(payload)
        assert "call_1" in str(payload)
        assert "signed-block" not in str(payload)
        assert "encrypted-block" not in str(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source,current,discard,retained",
    [
        ("A", "A", True, True),
        ("A", "B", False, False),
        ("", "B", False, True),
        ("", "B", True, False),
        ("A", "", True, True),
    ],
)
async def test_source_policy_preserves_same_model_and_legacy_resume(source, current, discard, retained):
    history = HistoryStore()
    message = _message()
    history.append_message(message, metadata=HistoryMetadata(model_source=source))
    window = await AdaptiveHistoryBuilder(
        token_budget=10000, model_source=current, discard_unknown_reasoning=discard
    ).build(history, node_id="llm")
    assert (window.llm_messages[0].reasoning is message.reasoning) is retained


def test_request_source_survives_full_snapshot_and_history_metadata():
    run = Run(id="r", history=HistoryStore())
    run.history.append_message(_message(), metadata=HistoryMetadata(model_source="A"))
    run.state.steps.append(
        Step(id="s", node_id="llm", inputs=ContextWindow(model_source="A"), output=StepOutput(), usage=Usage())
    )
    encoded = snapshot_to_dict(snapshot_run(run, graph_name="react"))
    restored = restore_run(encoded)
    assert restored.state.steps[0].inputs.model_source == "A"
    assert next(restored.history.items()).metadata.model_source == "A"
    encoded["steps"][0]["inputs"].pop("model_source")
    assert restore_run(encoded).state.steps[0].inputs.model_source == ""
