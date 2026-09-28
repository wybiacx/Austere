from __future__ import annotations

import json

import pytest

from austere.api.results import ResultCursor, result_from_run
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.llm_messages import llm_from_dict


def test_result_extraction_filters_plan_internal_messages():
    run = Run(id="run-1", history=HistoryStore())
    run.history.append_message(llm_from_dict({"role": "user", "content": "visible"}))
    run.history.append_message(
        llm_from_dict({"role": "assistant", "content": "hidden"}),
        metadata=HistoryMetadata(plan_internal=True),
    )
    run.history.append_message(llm_from_dict({"role": "assistant", "content": "shown"}))

    result = result_from_run(run, cursor=ResultCursor())

    assert result.answer == "shown"
    assert [message.content for message in result.messages] == ["visible", "shown"]


def test_result_extraction_matches_reused_tool_call_ids_by_order():
    run = Run(id="run-reused-call-id", history=HistoryStore())
    run.state.steps.extend(
        [
            Step(
                id="llm-1",
                node_id="llm",
                inputs=ContextWindow(),
                output=StepOutput(
                    tool_calls=[
                        ToolCall(id="call_1", name="echo", arguments='{"command":"first"}'),
                    ]
                ),
                usage=Usage(),
            ),
            Step(
                id="tools-1",
                node_id="tools",
                inputs=ContextWindow(),
                output=StepOutput(
                    tool_observations=[
                        ToolObservation(
                            tool_call_id="call_1",
                            tool_name="echo",
                            arguments={"command": "first"},
                            result=ToolResult(status="ok", text="first result"),
                        )
                    ]
                ),
                usage=Usage(),
            ),
            Step(
                id="llm-2",
                node_id="llm",
                inputs=ContextWindow(),
                output=StepOutput(
                    tool_calls=[
                        ToolCall(id="call_1", name="echo", arguments='{"command":"second"}'),
                    ]
                ),
                usage=Usage(),
            ),
            Step(
                id="tools-2",
                node_id="tools",
                inputs=ContextWindow(),
                output=StepOutput(
                    tool_observations=[
                        ToolObservation(
                            tool_call_id="call_1",
                            tool_name="echo",
                            arguments={"command": "second"},
                            result=ToolResult(status="ok", text="second result"),
                        )
                    ]
                ),
                usage=Usage(),
            ),
        ]
    )

    result = result_from_run(run, cursor=ResultCursor())

    assert [(call.id, call.arguments, call.result_text) for call in result.tool_calls] == [
        ("call_1", {"command": "first"}, "first result"),
        ("call_1", {"command": "second"}, "second result"),
    ]
    assert [call.node_id for call in result.tool_calls] == ["tools", "tools"]


def _declaration(step_id, *, arguments='{"command":"same"}'):
    return Step(
        id=step_id,
        node_id="llm",
        inputs=ContextWindow(),
        output=StepOutput(tool_calls=[ToolCall(id="reused", name="echo", arguments=arguments)]),
        usage=Usage(),
    )


def _observed_step(step_id, *, node_id="custom_tools", arguments=None):
    return Step(
        id=step_id,
        node_id=node_id,
        inputs=ContextWindow(),
        output=StepOutput(
            tool_observations=[
                ToolObservation(
                    tool_call_id="reused",
                    tool_name="echo",
                    arguments=arguments if arguments is not None else {"command": "same"},
                    result=ToolResult(status="ok", text=step_id),
                    invocation_id=step_id,
                )
            ]
        ),
        usage=Usage(),
    )


@pytest.mark.parametrize("complete_second", [False, True])
@pytest.mark.parametrize("same_arguments", [False, True])
def test_resumed_observation_cannot_match_a_later_declaration(complete_second, same_arguments):
    run = Run(id="resume", history=HistoryStore())
    run.state.steps.append(_declaration("first"))
    cursor = ResultCursor.capture(run)
    second_arguments = {"command": "same" if same_arguments else "second"}
    run.state.steps.extend(
        [
            _observed_step("first-result"),
            _declaration("second", arguments=json.dumps(second_arguments)),
        ]
    )
    if complete_second:
        run.state.steps.append(_observed_step("second-result", arguments=second_arguments))

    result = result_from_run(run, cursor=cursor)

    assert len(result.tool_calls) == 2
    first, second = result.tool_calls
    assert (first.arguments, first.result_text, first.invocation_id) == (
        {"command": "same"},
        "first-result",
        "first-result",
    )
    assert first.node_id == "custom_tools"
    assert second.arguments == second_arguments
    assert second.status == ("ok" if complete_second else "")
    assert second.result_text == ("second-result" if complete_second else "")
    assert second.node_id == ("custom_tools" if complete_second else "")
    assert second.invocation_id == ("second-result" if complete_second else "")


def test_unobserved_declaration_cannot_consume_a_later_batch_result():
    run = Run(id="batches", history=HistoryStore())
    run.state.steps.extend([_declaration("first"), _declaration("second"), _observed_step("second-result")])
    first, second = result_from_run(run, cursor=ResultCursor()).tool_calls
    assert first.status == first.result_text == first.node_id == ""
    assert second.result_text == "second-result"
    assert second.node_id == "custom_tools"


def test_resumed_observation_without_a_new_declaration_keeps_its_node():
    run = Run(id="resume", history=HistoryStore())
    run.state.steps.append(_observed_step("resumed"))
    [call] = result_from_run(run, cursor=ResultCursor()).tool_calls
    assert call.node_id == "custom_tools"
    assert call.invocation_id == "resumed"


def test_approval_failure_uses_the_processing_node_without_inventing_a_result():
    from austere.core.runtime.event import Event, EventKind

    run = Run(id="approval", history=HistoryStore())
    run.state.steps.extend(
        [
            _observed_step("old"),
            _declaration("new"),
            Step(
                id="failed",
                node_id="custom_tools",
                inputs=ContextWindow(),
                output=StepOutput(error="approval failed"),
                usage=Usage(),
                events=[
                    Event(
                        run_id=run.id,
                        step_id="failed",
                        node_id="custom_tools",
                        kind=EventKind.TOOL_CALL_STARTED,
                        payload={"tool_call_id": "reused", "name": "echo", "arguments": {"command": "same"}},
                    )
                ],
            ),
        ]
    )
    first, second = result_from_run(run, cursor=ResultCursor()).tool_calls
    assert first.result_text == "old"
    assert second.node_id == "custom_tools"
    assert second.status == second.result_text == ""


@pytest.mark.parametrize("observation_at", ["none", "same_step", "next_step"])
def test_resumed_start_without_declaration_is_merged_with_its_observation(observation_at):
    from austere.core.runtime.event import Event, EventKind

    run = Run(id="resume-start", history=HistoryStore())
    run.state.steps.append(_declaration("before-cursor"))
    cursor = ResultCursor.capture(run)
    step = _observed_step("resumed-invocation")
    observations = step.output.tool_observations
    if observation_at != "same_step":
        step.output.tool_observations = []
    payload = {
        "tool_call_id": "reused",
        "name": "echo",
        "arguments": {"command": "same"},
        "invocation_id": "resumed-invocation",
    }
    step.events.append(
        Event(
            run_id=run.id,
            step_id=step.id,
            node_id=step.node_id,
            kind=EventKind.TOOL_CALL_STARTED,
            payload=payload,
        )
    )
    run.state.steps.append(step)
    if observation_at == "next_step":
        tail = _observed_step("tail")
        tail.output.tool_observations = observations
        run.state.steps.append(tail)

    [call] = result_from_run(run, cursor=cursor).tool_calls
    assert call.id == "reused"
    assert call.name == "echo"
    assert call.arguments == {"command": "same"}
    assert call.node_id == "custom_tools"
    assert call.invocation_id == "resumed-invocation"
    assert call.status == ("" if observation_at == "none" else "ok")
    assert call.result_text == ("" if observation_at == "none" else "resumed-invocation")
    call.arguments["command"] = "changed"
    assert payload["arguments"] == {"command": "same"}
    assert observations[0].arguments == {"command": "same"}
