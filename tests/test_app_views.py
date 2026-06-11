from __future__ import annotations

from pathlib import Path

from austere.app.runtime import AgentRuntimeV2
from austere.app.views import (
    build_messages_view,
    build_replay_view,
    build_runs_view,
    build_stats_view,
    build_summary_view,
    build_tools_view,
)
from austere.core.context.memory_store import MemoryStore
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.human import HumanStateKey
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.executor import ToolExecutor
from austere.core.tools.observation import ToolObservation
from austere.core.tools.providers import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider
from austere.core.tools.result import ToolResult


def _runtime(tmp_path: Path | None = None) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        run_store_path=(tmp_path / "runs") if tmp_path else Path("/tmp/austere-test-runs"),
        instructions=InstructionBundle(),
    )
    provider = LocalToolProvider()
    provider.register(
        "bash",
        "Run a command.",
        {"type": "object", "properties": {"command": {"type": "string"}}},
        lambda command: command,
        risk=RiskLevel.RUNS_CODE,
    )
    runtime.executor = ToolExecutor(provider)
    return runtime


def test_views_project_messages_and_summary():
    runtime = _runtime()
    runtime.memory.append_message({"role": "user", "content": "hello"})
    runtime.memory.append_message(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"function": {"name": "bash", "arguments": "{}"}}],
        }
    )
    runtime.memory.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo hi"},
            result=ToolResult(status="ok", text="hi"),
        )
    )
    runtime.memory.append_summary("older context")

    messages = build_messages_view(runtime.memory)
    assert [item.kind for item in messages.items] == ["message", "message", "tool_result", "summary"]
    assert messages.items[1].tool_names == ("bash",)
    assert messages.items[2].tool_name == "bash"
    assert messages.items[2].tool_status == "ok"

    summary = build_summary_view(runtime.memory)
    assert summary.has_summary is True
    assert summary.text == "older context"


def test_views_project_tools_runs_and_stats(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.memory.append_message({"role": "user", "content": "persist"})
    runtime.run.state.steps.append(
        Step(
            id="step_1",
            node_id="llm",
            inputs=ContextWindow(
                estimated_tokens=75,
                truncation_report=TruncationReport(original_tokens=75, final_tokens=75, overflow_tokens=0),
            ),
            output=StepOutput(text="ok"),
            usage=Usage(prompt_tokens=31, completion_tokens=11, total_tokens=42),
        )
    )
    saved = runtime.save_run()

    tools = build_tools_view(runtime)
    assert [(tool.name, tool.risk) for tool in tools.tools] == [("bash", "runs_code")]

    runs = build_runs_view(runtime)
    assert [(run.run_id, run.graph_name, run.status) for run in runs.runs] == [
        (saved.run_id, "plannable_react", "incomplete")
    ]

    stats = build_stats_view(runtime)
    assert stats.run_id == runtime.run.id
    assert stats.steps == 1
    assert stats.total_tokens == 42
    assert stats.last_reported_prompt_tokens == 31
    assert stats.context_tokens == 75
    assert stats.compact_at_tokens == 160000
    assert stats.context_overflow_tokens == 0
    assert stats.steps_by_node == {"llm": 1}


def test_stats_last_reported_prompt_tokens_skips_unreported_usage(tmp_path):
    runtime = _runtime(tmp_path)
    for index, usage in enumerate((Usage(prompt_tokens=31, total_tokens=42), Usage())):
        runtime.run.state.steps.append(
            Step(
                id=f"step_{index}",
                node_id="llm",
                inputs=ContextWindow(estimated_tokens=75 + index),
                output=StepOutput(text="ok"),
                usage=usage,
            )
        )

    stats = build_stats_view(runtime)

    assert stats.last_reported_prompt_tokens == 31


def test_runs_view_marks_human_pause_as_waiting(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved = runtime.save_run()

    runs = build_runs_view(runtime)

    assert [(run.run_id, run.graph_name, run.status, run.current_node) for run in runs.runs] == [
        (saved.run_id, "plannable_react", "waiting", "human")
    ]


def test_runs_view_marks_human_input_ready_as_incomplete(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    runtime.run.state.data[HumanStateKey.HUMAN_INPUT_READY.value] = True
    saved = runtime.save_run()

    runs = build_runs_view(runtime)

    assert [(run.run_id, run.graph_name, run.status, run.current_node) for run in runs.runs] == [
        (saved.run_id, "plannable_react", "incomplete", "human")
    ]


def test_runs_view_includes_corrupted_snapshot_records(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.memory.append_message({"role": "user", "content": "ok"})
    saved = runtime.save_run()
    bad_dir = tmp_path / "runs" / "bad-run"
    bad_dir.mkdir(parents=True)
    (bad_dir / "snapshot.json").write_text("{bad", encoding="utf-8")

    runs = build_runs_view(runtime)

    by_id = {run.run_id: run for run in runs.runs}
    assert by_id["bad-run"].status == "corrupted"
    assert by_id["bad-run"].error
    assert by_id[saved.run_id].status == "incomplete"


def test_runs_view_shows_only_recent_runs_with_summary(tmp_path):
    runtime = _runtime(tmp_path)
    saved_ids: list[str] = []
    for index in range(12):
        runtime.run = Run(id=f"run-{index}", memory=MemoryStore())
        runtime.memory = runtime.run.memory
        runtime.memory.append_message({"role": "user", "content": f"request {index}"})
        runtime.memory.append_summary(f"summary {index}")
        saved = runtime.save_run()
        saved_ids.append(saved.run_id)

    runs = build_runs_view(runtime)

    assert len(runs.runs) == 5
    assert [run.run_id for run in runs.runs] == saved_ids[-5:]
    assert runs.runs[-1].summary == "summary 11"
    assert all(run.summary for run in runs.runs)


def test_replay_view_prefers_run_events_over_step_events():
    runtime = _runtime()
    user_id = runtime.memory.append_message({"role": "user", "content": "run bench"})
    runtime.memory.get(user_id).ts = 1.0
    step_event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "from step events"},
        ts=2.0,
    )
    run_event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "from run events"},
        ts=2.0,
    )
    run = Run(id="run_1", memory=runtime.memory)
    run.events.append(run_event)
    run.state.steps.append(
        Step(
            id="step_1",
            node_id="llm",
            inputs=ContextWindow(),
            output=StepOutput(text="from step events"),
            usage=Usage(),
            events=[step_event],
        )
    )

    view = build_replay_view(run)

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == ["ReplayUserPrompt", "ReplayEvent"]
    assert view.entries[1].event.payload["text"] == "from run events"


def test_replay_view_projects_approved_plan_from_event_backed_run():
    memory = MemoryStore()
    user_id = memory.append_message({"role": "user", "content": "ship it"})
    memory.get(user_id).ts = 1.0
    approved_content = (
        "The user approved this plan. Execute the task according to the approved plan:\n\n"
        "Plan\n1. Build"
    )
    approved_id = memory.append_message(
        {"role": "user", "content": approved_content},
        metadata={"plan_approved": True, "approved_plan": "Plan\n1. Build"},
    )
    memory.get(approved_id).ts = 3.0
    event = Event(
        run_id="run_1",
        step_id="step_1",
        node_id="llm",
        kind=EventKind.TEXT_DELTA,
        payload={"text": "running"},
        ts=2.0,
    )
    run = Run(id="run_1", memory=memory)
    run.events.append(event)

    view = build_replay_view(run)

    assert view.event_backed is True
    assert [type(entry).__name__ for entry in view.entries] == [
        "ReplayUserPrompt",
        "ReplayEvent",
        "ReplayApprovedPlan",
    ]
    assert view.entries[2].text == "Plan\n1. Build"


def test_tui_renderer_does_not_reach_into_runtime_or_memory_objects():
    source = Path("austere/tui/renderer.py").read_text(encoding="utf-8")

    forbidden = [
        "runtime.",
        "memory.items",
        "list_saved_runs",
        "executor.provider",
        "ItemKind",
        "MemoryStore",
        "Run)",
    ]
    assert [token for token in forbidden if token in source] == []
