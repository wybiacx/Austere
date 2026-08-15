from __future__ import annotations

from austere.core.artifacts import Artifact
from austere.core.context.history_metadata import node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.llm_messages import llm_from_dict


def _make_run(run_id: str = "run_sqlite") -> Run:
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "make report"}))
    artifact = Artifact(
        id="artifact_1",
        name="report.txt",
        mime_type="text/plain",
        uri="/tmp/report.txt",
        content=b"report bytes",
        metadata={"source": "test"},
    )
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="make_artifact",
        arguments={"format": "txt"},
        result=ToolResult(
            status="ok",
            text="created report",
            data={"path": "/tmp/report.txt"},
            artifacts=[artifact.to_ref()],
            duration_ms=12,
        ),
    )
    history.append_artifact_ref(artifact.to_ref(), metadata=node_metadata(run_id, "tools"))
    history.append_tool_observation(observation, metadata=node_metadata(run_id, "tools", "step_1"))
    history.append_summary("<summary>report created</summary>")

    step_event = Event(
        run_id=run_id,
        step_id="step_1",
        node_id="tools",
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload={"name": "make_artifact", "arguments": {"format": "txt"}},
        ts=123.0,
    )
    graph_event = Event(
        run_id=run_id,
        step_id="",
        node_id="",
        kind=EventKind.RUN_PAUSED,
        payload={},
        ts=200.0,
    )
    step = Step(
        id="step_1",
        node_id="tools",
        inputs=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "user", "content": "make report"}]]
        ),
        output=StepOutput(tool_observations=[observation]),
        usage=Usage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
        duration_ms=20,
        events=[step_event],
    )
    run = Run(id=run_id, history=history)
    run.artifacts.put(artifact)
    run.state.current_node = "llm"
    run.state.steps.append(step)
    run.events.extend([step_event, graph_event])
    return run


def _encoded_user_message(text: str) -> dict:
    return {
        "role": "user",
        "content": [{"type": "text", "text": text}],
        "reasoning": None,
        "tool_calls": [],
        "tool_result": None,
        "metadata": {},
    }
