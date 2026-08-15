from __future__ import annotations

import json

import pytest

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import (
    InMemoryToolInvocationJournal,
    build_invocation_id,
)
from austere.core.tools.flow.outcome import ToolAuditKind
from austere.core.tools.flow.policy import (
    ApprovalMode,
    PolicySet,
)
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_CUSTOM_OPTION_ID,
    ASK_USER_QUESTION_DONE_OPTION_ID,
    ASK_USER_QUESTION_SCHEMA,
    ASK_USER_QUESTION_TOOL,
    AskUserQuestionResult,
    ask_user_question,
    build_user_question_provider,
    normalize_ask_user_question_arguments,
    preflight_ask_user_question,
)
from austere.core.tools.providers import (
    RiskLevel,
)
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.tool_execution import _run_single_tool_node


def _ask_user_question_arguments() -> dict:
    return {
        "questions": [
            {
                "id": "q1",
                "question": "Choose?",
                "mode": "single",
                "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            }
        ]
    }


def _ask_user_question_provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        ASK_USER_QUESTION_TOOL,
        "Ask.",
        ASK_USER_QUESTION_SCHEMA,
        ask_user_question,
        risk=RiskLevel.USER_INPUT,
        preflight=preflight_ask_user_question,
    )
    return provider


def test_ask_user_question_preflight_validates_schema():
    assert preflight_ask_user_question([]).status == "invalid"
    assert preflight_ask_user_question([{"id": "q1"}]).status == "invalid"
    assert (
        preflight_ask_user_question(
            [
                {
                    "text": "Choose?",
                    "choices": ["A", "B"],
                }
            ]
        ).status
        == "ok"
    )
    assert (
        preflight_ask_user_question(
            [
                {
                    "text": "Choose?",
                    "choices": ["A", "B"],
                    "multi": True,
                }
            ]
        ).status
        == "ok"
    )
    assert preflight_ask_user_question([{"text": "Choose?", "choices": ["A"]}]).message == (
        "questions[1].choices must contain at least 2 items."
    )
    assert preflight_ask_user_question([{"text": "Choose?", "choices": ["A", 1]}]).message == (
        "questions[1].choices[2] must be a non-empty string."
    )
    assert (
        preflight_ask_user_question(
            [
                {
                    "id": "q1",
                    "question": "Choose?",
                    "mode": "single",
                    "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
                }
            ]
        ).status
        == "ok"
    )


def test_ask_user_question_schema_exposes_compact_shape_to_llm():
    provider = build_user_question_provider()
    tool = next(definition for definition in provider.list() if definition.name == ASK_USER_QUESTION_TOOL)
    question_schema = tool.schema["properties"]["questions"]["items"]

    assert question_schema["required"] == ["text", "choices"]
    assert "choices" in question_schema["properties"]
    assert "options" not in question_schema["properties"]
    assert "mode" not in question_schema["properties"]


def test_ask_user_question_normalizes_compact_arguments():
    normalized = normalize_ask_user_question_arguments(
        {
            "questions": [
                {
                    "text": "Verification?",
                    "choices": ["Unit tests", "Smoke tests"],
                    "multi": True,
                    "why": "Needed for release.",
                }
            ]
        }
    )

    assert normalized == {
        "questions": [
            {
                "id": "q1",
                "question": "Verification?",
                "mode": "multiple",
                "options": [
                    {"id": "1", "label": "Unit tests"},
                    {"id": "2", "label": "Smoke tests"},
                ],
                "why": "Needed for release.",
            }
        ]
    }


@pytest.mark.parametrize("option_id", [ASK_USER_QUESTION_CUSTOM_OPTION_ID, ASK_USER_QUESTION_DONE_OPTION_ID])
def test_ask_user_question_preflight_rejects_reserved_option_ids(option_id):
    preflight = preflight_ask_user_question(
        [
            {
                "id": "q1",
                "question": "Choose?",
                "mode": "multiple",
                "options": [{"id": option_id, "label": "Reserved"}, {"id": "b", "label": "B"}],
            }
        ]
    )

    assert preflight.status == "invalid"
    assert preflight.message == "questions[1].options[1].id is reserved for UI controls."


@pytest.mark.asyncio
async def test_ask_user_question_executor_requires_callback_even_with_auto_approval():
    provider = _ask_user_question_provider()
    called = []

    async def answer(invocation):
        called.append(invocation)
        return AskUserQuestionResult(
            answered=True,
            answers={
                "q1": {
                    "mode": "single",
                    "selected": ["a"],
                    "custom": "",
                    "text": "A",
                }
            },
        )

    executor = ToolExecutor(
        provider,
        policy=PolicySet(approval_mode=ApprovalMode.AUTO),
        approval_callback=lambda _invocation: False,
        user_question_callback=answer,
    )
    result = await _run_single_tool_node(
        executor,
        tool_name=ASK_USER_QUESTION_TOOL,
        arguments=json.dumps(_ask_user_question_arguments()),
    )

    observation = result.tool_observations[0]
    assert called
    assert observation.result.status == "ok"
    assert observation.result.data["answers"]["q1"]["selected"] == ["a"]
    assert "_answers" not in observation.arguments


@pytest.mark.asyncio
async def test_ask_user_question_tool_node_normalizes_compact_arguments_before_callback():
    seen_arguments = {}

    async def answer(invocation):
        seen_arguments.update(invocation.arguments)
        return AskUserQuestionResult(
            answered=True,
            answers={
                "q1": {
                    "mode": "single",
                    "selected": ["1"],
                    "custom": "",
                    "text": "A",
                }
            },
        )

    result = await _run_single_tool_node(
        ToolExecutor(_ask_user_question_provider(), user_question_callback=answer),
        tool_name=ASK_USER_QUESTION_TOOL,
        arguments=json.dumps({"questions": [{"text": "Choose?", "choices": ["A", "B"]}]}),
    )

    expected_arguments = {
        "questions": [
            {
                "id": "q1",
                "question": "Choose?",
                "mode": "single",
                "options": [{"id": "1", "label": "A"}, {"id": "2", "label": "B"}],
            }
        ]
    }
    assert result.tool_observations[0].arguments == expected_arguments
    assert seen_arguments == expected_arguments


@pytest.mark.asyncio
async def test_ask_user_question_executor_fails_safe_without_callback():
    provider = _ask_user_question_provider()

    journal = InMemoryToolInvocationJournal()
    result = await _run_single_tool_node(
        ToolExecutor(provider, journal=journal),
        tool_name=ASK_USER_QUESTION_TOOL,
        arguments=json.dumps(_ask_user_question_arguments()),
    )

    observation = result.tool_observations[0]
    assert observation.result.status == "denied"
    assert "requires user input" in observation.result.text
    assert result.stop is True
    record = journal.get(
        build_invocation_id(run_id="run-journal", step_id="step-tools", tool_call_id="call_1", batch_index=0)
    )
    assert record is not None
    assert record.continue_batch is False
    assert record.continue_graph is False


@pytest.mark.asyncio
async def test_ask_user_question_direct_execute_events_include_policy_when_denied():
    outcome = await ToolExecutor(_ask_user_question_provider()).execute(
        ToolInvocation(
            tool_name=ASK_USER_QUESTION_TOOL,
            arguments=_ask_user_question_arguments(),
            run_id="run-journal",
            node_id="tools",
        )
    )

    assert [event.kind for event in outcome.events] == [ToolAuditKind.POLICY_DECIDED, ToolAuditKind.TOOL_DENIED]


@pytest.mark.asyncio
async def test_ask_user_question_direct_execute_events_include_policy_when_answered():
    async def answer(_invocation):
        return AskUserQuestionResult(
            answered=True,
            answers={
                "q1": {
                    "mode": "single",
                    "selected": ["a"],
                    "custom": "",
                    "text": "A",
                }
            },
        )

    outcome = await ToolExecutor(
        _ask_user_question_provider(),
        user_question_callback=answer,
    ).execute(
        ToolInvocation(
            tool_name=ASK_USER_QUESTION_TOOL,
            arguments=_ask_user_question_arguments(),
            run_id="run-journal",
            node_id="tools",
        )
    )

    assert outcome.result.status == "ok"
    assert outcome.events[0].kind == ToolAuditKind.POLICY_DECIDED
    assert ToolAuditKind.TOOL_CALL_COMPLETED in {event.kind for event in outcome.events}
