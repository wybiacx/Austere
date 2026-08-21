from __future__ import annotations

from austere.core.artifacts import Artifact
from austere.core.context.history_metadata import node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.messages import (
    LLMToolSchema,
)
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.llm_messages import llm_from_dict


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
            estimator_version=1,
            calibrated_tokens=63,
            truncation_report=TruncationReport(
                original_tokens=42,
                final_tokens=42,
                overflow_tokens=0,
                strategy="test",
                calibration_ratio=1.5,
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
