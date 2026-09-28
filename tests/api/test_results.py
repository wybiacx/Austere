from __future__ import annotations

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
