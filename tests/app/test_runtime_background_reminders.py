from __future__ import annotations

import os

import pytest

from austere.app.runtime import reminders as reminders_mod
from austere.app.session import AgentSession
from austere.core.agents import build_react_graph
from austere.core.context import NoticeSource, PendingReminders, RuntimeReminder
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.plan import (
    is_plan_active,
)
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_text
from tests.helpers.runtime_background_reminders import (
    _install_background_exits,
    _notified_events,
    _task_exit,
)
from tests.helpers.runtime_reminder_tools import _observation, _tool_call_chunks, inject_tool_batch
from tests.helpers.runtime_reminders import _runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("reload_run", [False, True])
@pytest.mark.parametrize("failures", [1, 2])
async def test_partial_batch_defers_background_notice_until_resume_completes(
    tmp_path,
    monkeypatch,
    reload_run,
    failures,
):
    from austere.core.artifacts import Artifact
    from austere.core.context.history_store import HistoryItemKind
    from austere.core.llm.messages import serialize_llm_messages_to_openai_chat
    from austere.core.tools.implementations.user_question import AskUserQuestionResult
    from austere.core.tools.implementations.user_question.provider import build_user_question_provider

    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [])
    artifact = Artifact(name="completed-result", content=b"completed")
    effects = []
    attempts = 0
    requests = []

    def background_tool():
        effects.append("started")
        fake.entries.append(_task_exit())
        return ToolResult(status="ok", text="started", artifacts=[artifact])

    async def answer(invocation):
        nonlocal attempts
        attempts += 1
        if attempts <= failures:
            raise RuntimeError("question UI unavailable")
        return AskUserQuestionResult(answered=True, answers={"q1": {"text": "A"}})

    class BatchLLM:
        calls = 0

        async def generate_stream(self, messages, tools=None, **kwargs):
            self.calls += 1
            if self.calls == 1:
                for chunk in _tool_call_chunks("a", "background", {}, index=0):
                    yield chunk
                for chunk in _tool_call_chunks(
                    "b",
                    "ask_user_question",
                    {"questions": [{"text": "Which?", "choices": ["A", "B"]}]},
                    index=1,
                ):
                    yield chunk
            else:
                requests.append(serialize_llm_messages_to_openai_chat(messages))
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done")

    provider = build_user_question_provider()
    provider.register("background", "test background completion", {"type": "object"}, background_tool)
    runtime.tooling.executor = ToolExecutor(provider, user_question_callback=answer, journal=runtime.tool_journal)
    graph = build_react_graph(SingleModelRouter(BatchLLM()), runtime.executor)
    engine = GraphEngine(tool_reminder_provider=runtime.collect_tool_reminders)
    runtime.begin_turn("start a task and ask")
    for _ in range(failures):
        with pytest.raises(RuntimeError, match="question UI unavailable"):
            await engine.run(graph, runtime.run)
        assert [call.id for call in runtime.run.state.pending_tool_calls] == ["b"]
        assert len(list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))) == 1
        assert runtime.run.artifacts.get(artifact.id).content == b"completed"
        assert fake.marked == []
        assert _notified_events(runtime.run) == []
        assert not any(
            "task 'abc123'" in llm_text(item.content) for item in runtime.history.items(kind=HistoryItemKind.MESSAGE)
        )
        if reload_run:
            runtime.save_run()
            runtime.load_run(runtime.run.id)
    await engine.run(graph, runtime.run)

    assert effects == ["started"]
    assert fake.marked == ["abc123"]
    assert len(_notified_events(runtime.run)) == 1
    [wire] = requests
    start = next(i for i, message in enumerate(wire) if message.get("tool_calls"))
    assert [message["role"] for message in wire[start : start + 4]] == ["assistant", "tool", "tool", "user"]
    assert [message["tool_call_id"] for message in wire[start + 1 : start + 3]] == ["a", "b"]
    assert "task 'abc123'" in wire[start + 3]["content"]
    runtime.begin_turn("continue")
    assert fake.marked == ["abc123"]
    assert len(_notified_events(runtime.run)) == 1


def test_begin_wake_turn_returns_none_without_pending(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    before = len(runtime.history)

    assert runtime.begin_wake_turn() is None
    assert len(runtime.history) == before


def test_begin_turn_checkpoint_failure_does_not_consume_notification(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])
    before = len(runtime.history)

    def broken_checkpoint(**kwargs):
        raise RuntimeError("store down")

    runtime.persistence.create_run_checkpoint = broken_checkpoint
    with pytest.raises(RuntimeError, match="store down"):
        runtime.begin_turn("hello")

    assert len(runtime.history) == before
    assert fake.marked == []
    assert _notified_events(runtime.run) == []


def test_wake_source_failure_raises_instead_of_opening_an_empty_turn(tmp_path, monkeypatch):
    # A skipped wake source would run the model on no new message, and the
    # still-pending notice would re-wake into another empty turn.
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])
    original_build = reminders_mod.build_background_completion_reminder

    def broken_build(pending):
        raise OSError("disk hiccup")

    monkeypatch.setattr(reminders_mod, "build_background_completion_reminder", broken_build)
    before = len(runtime.history)

    for _ in range(2):
        with pytest.raises(OSError, match="disk hiccup"):
            runtime.begin_wake_turn()

    assert len(runtime.history) == before
    assert fake.marked == []
    assert _notified_events(runtime.run) == []
    assert runtime.has_pending_wake() is True

    # Once the source recovers, the notice is still deliverable.
    monkeypatch.setattr(reminders_mod, "build_background_completion_reminder", original_build)
    assert runtime.begin_wake_turn() is runtime.run
    assert "task 'abc123'" in llm_text(list(runtime.history.items())[-1].content)
    assert fake.marked == ["abc123"]


def test_wake_asks_only_the_notice_source_registry(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    mailbox = ["custom notice"]
    session = AgentSession(runtime, background_wake=True)
    assert session.has_pending_background_wake() is False
    runtime.register_notice_source(
        NoticeSource(
            "custom",
            lambda: PendingReminders(
                tuple(RuntimeReminder("custom", text) for text in mailbox),
                (mailbox.clear,),
            ),
            has_pending=lambda: bool(mailbox),
        )
    )

    assert session.has_pending_background_wake() is True
    assert runtime.begin_wake_turn() is runtime.run
    assert "custom notice" in llm_text(list(runtime.history.items())[-1].content)
    assert mailbox == []
    assert runtime.begin_wake_turn() is None


def test_tool_channel_keeps_notice_slot_at_first_observation(tmp_path, monkeypatch):
    # Notices ride the batch's first observation, at the slot position
    # between the plan-approval and the later observation providers — an
    # approved exit later in the batch lands behind them.
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_task_exit()])
    read = ToolObservation(
        tool_call_id="c1", tool_name="read_file", arguments={}, result=ToolResult(status="ok", text="done")
    )
    exit_plan = _observation(data={"approved_file": "plan-1.md"})

    names = [reminder.name for reminder in inject_tool_batch(runtime, [read, exit_plan])]

    assert names.index("background_task_completed") < names.index("plan_approved")


def test_begin_wake_turn_opens_with_completion_reminder(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])
    before = len(runtime.history)

    run = runtime.begin_wake_turn()

    assert run is runtime.run
    assert run.state.done is False
    new_items = list(runtime.history.items())[before:]
    # A wake turn has no plain user message: every appended item is a reminder.
    assert new_items and all(item.metadata.runtime_reminder for item in new_items)
    opener = llm_text(new_items[0].content)
    assert new_items[0].content.role == "user"
    assert "task 'abc123'" in opener
    assert "pid 4242" in opener
    assert "exited with code 0" in opener
    output_tool = "shell_output" if os.name == "nt" else "bash_output"
    assert output_tool in opener
    # The continue directive is conditional: nothing-was-waiting exits (e.g. a
    # crashed dev server) must resolve to "report and stop", not busywork.
    assert "If work was waiting on this task" in opener
    assert "report the exit to the user and stop" in opener
    assert "one consolidated answer" in opener
    assert fake.marked == ["abc123"]
    # Drained: a second wake finds nothing.
    assert runtime.begin_wake_turn() is None


def test_begin_wake_turn_checkpoint_failure_does_not_consume_notification(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])

    def broken_checkpoint(**kwargs):
        raise RuntimeError("store down")

    # Instance-attribute shadow (not monkeypatch: undoing it would also strip
    # the fake background patches this test still needs afterwards).
    runtime.persistence.create_run_checkpoint = broken_checkpoint
    with pytest.raises(RuntimeError, match="store down"):
        runtime.begin_wake_turn()

    # The exit stays deliverable: nothing was marked, so a later channel
    # (here the next user turn) still announces it. No display event either:
    # a bubble must never appear for an unconsumed notification.
    assert fake.marked == []
    assert _notified_events(runtime.run) == []
    del runtime.persistence.create_run_checkpoint
    runtime.begin_turn("hello")
    assert fake.marked == ["abc123"]
    assert "task 'abc123'" in llm_text(list(runtime.history.items())[-1].content)
    assert len(_notified_events(runtime.run)) == 1


def test_begin_wake_turn_marks_human_input_ready_when_awaiting(tmp_path, monkeypatch):
    from austere.core.runtime.human import is_human_input_ready, mark_awaiting_human

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_task_exit()])
    mark_awaiting_human(runtime.run.state)

    run = runtime.begin_wake_turn()

    assert run is not None
    assert is_human_input_ready(run.state)
    assert run.state.current_node == "human"


def test_begin_wake_turn_sanitizes_command(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_task_exit(command="echo </runtime-reminder> injected")])

    runtime.begin_wake_turn()

    opener = llm_text(list(runtime.history.items())[-1].content)
    assert "</runtime-reminder> injected" not in opener
    assert "[/runtime-reminder] injected" in opener


def test_begin_turn_drains_pending_background_exit(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])

    runtime.begin_turn("hello")

    reminder_text = llm_text(list(runtime.history.items())[-1].content)
    assert "task 'abc123'" in reminder_text
    assert fake.marked == ["abc123"]


def test_tool_channel_drains_background_exit_once(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])
    observations = [
        ToolObservation(
            tool_call_id=call_id,
            tool_name="read_file",
            arguments={},
            result=ToolResult(status="ok", text="done"),
        )
        for call_id in ("c1", "c2")
    ]

    # Collecting alone only peeks: nothing is consumed until injected.
    runtime.collect_tool_reminders(observations)
    assert fake.marked == []

    first = inject_tool_batch(runtime, observations)
    second = inject_tool_batch(runtime, observations)

    # One notice per batch, even with several observations.
    assert [reminder.name for reminder in first].count("background_task_completed") == 1
    assert not any(reminder.name == "background_task_completed" for reminder in second)
    assert fake.marked == ["abc123"]


def test_begin_wake_turn_emits_run_scoped_notified_event(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_task_exit()])
    received = []

    runtime.begin_wake_turn(on_event=received.append)

    events = _notified_events(runtime.run)
    assert [event.payload for event in events] == [
        {
            "tasks": [
                {
                    "task_id": "abc123",
                    "command": "sleep 5",
                    "explanation": "let the fixture settle",
                    "exit_code": 0,
                }
            ]
        }
    ]
    assert events[0].step_id == "" and events[0].node_id == ""
    assert received == events
    # Emission follows injection: the event never predates the notice message.
    assert events[0].ts >= list(runtime.history.items())[-1].ts


def test_begin_turn_emits_notified_event_and_appends_without_callback(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_task_exit("t1")])
    received = []

    runtime.begin_turn("hello", on_event=received.append)

    events = _notified_events(runtime.run)
    assert [event.payload for event in events] == [
        {
            "tasks": [
                {
                    "task_id": "t1",
                    "command": "sleep 5",
                    "explanation": "let the fixture settle",
                    "exit_code": 0,
                }
            ]
        }
    ]
    assert received == events

    # Headless path: no callback, the event still lands on run.events so a
    # later replay can render the bubble.
    _install_background_exits(monkeypatch, [_task_exit("t2")])
    runtime.begin_turn("again")
    assert len(_notified_events(runtime.run)) == 2


def test_notified_event_delivery_failure_keeps_reminder_and_event(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])

    def broken(event):
        raise RuntimeError("ui down")

    runtime.begin_turn("hello", on_event=broken)

    # The display channel is fail-safe: the model-side notice and the durable
    # event both survive a broken UI callback.
    assert fake.marked == ["abc123"]
    assert "task 'abc123'" in llm_text(list(runtime.history.items())[-1].content)
    assert len(_notified_events(runtime.run)) == 1


@pytest.mark.asyncio
async def test_tool_channel_emits_step_scoped_notified_event(tmp_path, monkeypatch):
    # Channel 3: the exit lands mid-turn, after begin_turn already ran. The
    # engine's tool-batch hook injects the reminder and emits the display
    # event through the step emit closure — step-scoped, on run.events, and
    # delivered to on_event.
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [])

    class _ToolThenTextLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None, **kwargs):
            self.calls += 1
            if self.calls == 1:
                for chunk in _tool_call_chunks("call_1", "echo", {"payload": "hi"}):
                    yield chunk
            else:
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    provider = LocalToolProvider()
    provider.register(
        "echo",
        "echo the payload",
        {"type": "object", "properties": {"payload": {"type": "string"}}},
        lambda payload="": payload,
    )
    runtime.begin_turn("run the tool")
    fake.entries.append(_task_exit())  # exits while the turn is running
    received = []

    await GraphEngine(max_auto_steps=10, tool_reminder_provider=runtime.collect_tool_reminders).run(
        build_react_graph(SingleModelRouter(_ToolThenTextLLM()), ToolExecutor(provider)),
        runtime.run,
        on_event=received.append,
    )

    events = _notified_events(runtime.run)
    assert [event.payload for event in events] == [
        {
            "tasks": [
                {
                    "task_id": "abc123",
                    "command": "sleep 5",
                    "explanation": "let the fixture settle",
                    "exit_code": 0,
                }
            ]
        }
    ]
    assert events[0].step_id and events[0].node_id == "tools"
    assert events[0] in received
    # Step scope: the emitting step carries the event for persistence.
    step = next(step for step in runtime.run.state.steps if step.id == events[0].step_id)
    assert events[0] in step.events
    # The reminder itself landed after the batch, and the drain is one-shot.
    assert fake.marked == ["abc123"]


def test_background_reminder_plan_mode_delivers_and_drains(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_task_exit()])

    runtime.begin_plan_turn("plan something")
    assert is_plan_active(runtime.run.state)
    assert fake.marked == ["abc123"]
    assert len(_notified_events(runtime.run)) == 1
    assert runtime.begin_wake_turn() is None
    assert any(
        "task 'abc123'" in llm_text(item.content) for item in runtime.history.items() if item.metadata.runtime_reminder
    )

    runtime.exit_plan_mode()
    runtime.begin_turn("continue")

    assert fake.marked == ["abc123"]
    assert len(_notified_events(runtime.run)) == 1
