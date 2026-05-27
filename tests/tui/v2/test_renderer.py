from __future__ import annotations

from core_v2.context.memory_store import MemoryStore
from core_v2.context.window import ContextWindow
from core_v2.runtime.event import Event, EventKind
from core_v2.runtime.run import Run
from core_v2.runtime.step import Step, StepOutput, Usage
from core_v2.tools.observation import ToolObservation
from core_v2.tools.result import ToolResult
from tui.v2.renderer import print_run_replay


def test_replay_uses_tool_renderer_quiet_results(recording_console):
    memory = MemoryStore()
    memory.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="read_file",
            arguments={"path": "secret.txt"},
            result=ToolResult(status="ok", text="quiet content"),
        )
    )

    print_run_replay(memory)

    output = recording_console.export_text()
    assert "quiet content" not in output
    assert "tool · read_file" not in output


def test_replay_uses_tool_renderer_for_bash_output(recording_console):
    memory = MemoryStore()
    memory.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo hi"},
            result=ToolResult(status="ok", text="hi\n[exit code: 0]"),
        )
    )

    print_run_replay(memory)

    output = recording_console.export_text()
    assert "tool · bash · ok · exit 0" in output
    assert "hi" in output


def test_replay_labels_assistant_tool_call_only_messages(recording_console):
    memory = MemoryStore()
    memory.append_message({"role": "user", "content": "explore"})
    memory.append_message(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "list_directory", "arguments": "{}"},
                }
            ],
        }
    )

    print_run_replay(memory)

    output = recording_console.export_text()
    assert "user\n  explore" in output
    assert "assistant\n  tool calls: list_directory" in output


def test_run_replay_replays_user_prompts_and_step_events(recording_console):
    memory = MemoryStore()
    memory.append_message({"role": "user", "content": "run bench"})
    step = Step(
        id="step_1",
        node_id="llm",
        inputs=ContextWindow(),
        output=StepOutput(text="bench done"),
        usage=Usage(),
        events=[
            Event(
                run_id="run_1",
                step_id="step_1",
                node_id="llm",
                kind=EventKind.TEXT_DELTA,
                payload={"text": "bench done"},
            ),
            Event(
                run_id="run_1",
                step_id="step_1",
                node_id="llm",
                kind=EventKind.RUN_COMPLETED,
                payload={},
            ),
        ],
    )
    memory.append_message(
        {"role": "assistant", "content": "bench done"},
        metadata={"step_id": "step_1", "node_id": "llm", "run_id": "run_1"},
    )
    run = Run(id="run_1", memory=memory)
    run.state.steps.append(step)
    run.state.done = True

    print_run_replay(run)

    output = recording_console.export_text()
    assert "› run bench" in output
    assert "bench done" in output
    assert "assistant\n  bench done" not in output
