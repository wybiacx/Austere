from __future__ import annotations

import pytest

from austere.core.context.history_metadata import node_metadata
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.persistence import (
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    snapshot_run,
)
from austere.core.runtime.plan import PLAN_ENTER_USED_KEY, get_plan_task, is_plan_active
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import ToolResult, ToolTerminationKind
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import ToolInvocationRecord
from austere.core.tools.flow.policy import PolicyDecision, PolicyResult
from austere.core.tools.implementations.user_question import ASK_USER_QUESTION_TOOL
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.runtime_recovery import _runtime_for_sqlite_journal, _save_pending_tool_run


def test_runtime_load_replays_denied_continue_batch_false_for_remaining_pending_tools(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_denied_batch", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="bash", arguments='{"command": "deny"}'),
        ToolCall(id="call_2", name="echo", arguments='{"command": "skip"}'),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_denied_batch:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_denied_batch",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "deny"},
            risk=RiskLevel.RUNS_CODE,
            provider="local",
        )
    )
    journal.record_policy_decided(
        invocation_id,
        PolicyResult(
            decision=PolicyDecision.DENY,
            reason="stop batch",
            rule_name="deny_bash",
            continue_batch=False,
            continue_graph=True,
        ),
    )
    journal.record_finished(invocation_id, ToolResult(status="denied", text="denied"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_denied_batch")

    assert runtime.run.state.pending_tool_calls == []
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert [item.content.tool_call_id for item in tool_items] == ["call_1", "call_2"]
    skipped = tool_items[1].content
    assert skipped.result.status == "denied"
    assert skipped.result.termination is not None
    assert skipped.result.termination.kind == ToolTerminationKind.SKIPPED_AFTER_DENIAL
    assert runtime.can_resume() is True


@pytest.mark.parametrize("result_data", [None, {"entered": True}])
def test_runtime_load_replays_successful_batch_stop_for_remaining_pending_tools(tmp_path, result_data):
    # Crash window: enter_plan_mode finished in the journal (continue_batch=False,
    # ToolResult.stop_batch) but the tools node boundary was never autosaved.
    # Recovery must cancel the same-batch trailing call instead of executing it.
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_plan_batch_stop", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="enter_plan_mode", arguments='{"task": "refactor"}'),
        ToolCall(id="call_2", name="write_file", arguments='{"path": "out.txt"}'),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_plan_batch_stop:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_plan_batch_stop",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="enter_plan_mode",
            arguments={"task": "refactor"},
            risk=RiskLevel.SAFE,
            provider="local",
        )
    )
    journal.record_finished(
        invocation_id,
        ToolResult(status="ok", text="Entering plan mode", data=result_data),
        continue_batch=False,
        continue_graph=True,
    )

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_plan_batch_stop")

    assert runtime.run.state.pending_tool_calls == []
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert [item.content.tool_call_id for item in tool_items] == ["call_1", "call_2"]
    recovered = tool_items[0].content
    assert recovered.result.status == "ok"
    canceled = tool_items[1].content
    assert canceled.result.status == "denied"
    assert canceled.result.termination is not None
    assert canceled.result.termination.kind == ToolTerminationKind.CANCELED
    assert "'enter_plan_mode' stopped the tool batch" in canceled.result.text
    assert tool_items[1].metadata.recovered_from_journal
    # The stop is batch-scoped, not graph-scoped: the run stays resumable.
    assert runtime.run.state.done is False
    assert runtime.can_resume() is True
    # The tool only mutated in-memory state before the crash; recovery must
    # replay the flag flip from the journal so a resumed run agrees with the
    # successful "Entered plan mode" result the model saw.
    assert is_plan_active(runtime.run.state) is True
    assert get_plan_task(runtime.run.state) == "refactor"
    assert runtime.run.state.data[PLAN_ENTER_USED_KEY] is True


@pytest.mark.parametrize("entry_used", [False, True])
def test_recovered_noop_plan_entry_preserves_state_and_stops_batch(tmp_path, entry_used):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_plan_noop", history=HistoryStore())
    run.state.current_node = "tools"
    original = {"active": True, "task": "original", "file": "draft.md", "entered_by": "user"}
    run.state.data["plan"] = dict(original)
    if entry_used:
        run.state.data[PLAN_ENTER_USED_KEY] = True
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="enter_plan_mode", arguments='{"task": "replacement"}'),
        ToolCall(id="call_2", name="write_file", arguments='{"path": "out.txt"}'),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_plan_noop:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=run.id,
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="enter_plan_mode",
            arguments={"task": "replacement"},
            risk=RiskLevel.SAFE,
            provider="local",
        )
    )
    journal.record_finished(
        invocation_id,
        ToolResult(status="ok", text="Already in plan mode", data={"entered": False}),
        continue_batch=False,
        continue_graph=True,
    )
    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run(run.id)
    assert runtime.run.state.data["plan"] == original
    assert bool(runtime.run.state.data.get(PLAN_ENTER_USED_KEY)) is entry_used
    assert runtime.run.state.pending_tool_calls == []
    observations = [item.content for item in runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)]
    assert observations[0].result.data == {"entered": False}
    assert observations[1].result.termination.kind == ToolTerminationKind.CANCELED
    assert "'enter_plan_mode' stopped the tool batch" in observations[1].result.text


def test_runtime_load_replays_error_batch_stop_for_remaining_pending_tools(tmp_path):
    # Same crash window as above, but the journaled record is a FAILED error
    # result carrying continue_batch=False (enter_plan_mode with an empty
    # task). The live path canceled the trailing call; recovery must replay
    # that instead of executing it, and must not rebuild a plan entry request.
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_plan_error_stop", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="enter_plan_mode", arguments='{"task": ""}'),
        ToolCall(id="call_2", name="write_file", arguments='{"path": "out.txt"}'),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_plan_error_stop:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_plan_error_stop",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="enter_plan_mode",
            arguments={"task": ""},
            risk=RiskLevel.SAFE,
            provider="local",
        )
    )
    journal.record_finished(
        invocation_id,
        ToolResult(status="error", text="enter_plan_mode requires a non-empty 'task'."),
        continue_batch=False,
        continue_graph=True,
    )

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_plan_error_stop")

    assert runtime.run.state.pending_tool_calls == []
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert [item.content.tool_call_id for item in tool_items] == ["call_1", "call_2"]
    assert tool_items[0].content.result.status == "error"
    canceled = tool_items[1].content
    assert canceled.result.status == "denied"
    assert canceled.result.termination is not None
    assert canceled.result.termination.kind == ToolTerminationKind.CANCELED
    assert "'enter_plan_mode' stopped the tool batch" in canceled.result.text
    assert runtime.run.state.done is False
    assert runtime.can_resume() is True
    # An error result never activated plan mode, so nothing is replayed.
    assert is_plan_active(runtime.run.state) is False
    assert PLAN_ENTER_USED_KEY not in runtime.run.state.data


def test_runtime_load_replays_exit_plan_mode_flag_clear(tmp_path):
    # Mirror crash window for the exit direction: exit_plan_mode finished ok
    # in the journal but the node-boundary autosave never ran, so the
    # persisted snapshot still says plan mode is active. Recovery must clear
    # the flag so a resumed run does not re-enter plan context after the plan
    # was approved.
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_plan_exit_stop", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.data["plan"] = {"active": True, "task": "refactor", "entered_by": "user"}
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="exit_plan_mode", arguments="{}"),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_plan_exit_stop:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_plan_exit_stop",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="exit_plan_mode",
            arguments={},
            risk=RiskLevel.SAFE,
            provider="local",
        )
    )
    journal.record_finished(
        invocation_id,
        ToolResult(status="ok", text="Your plan was approved under the current approval policy."),
        continue_batch=False,
        continue_graph=True,
    )

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_plan_exit_stop")

    assert runtime.run.state.pending_tool_calls == []
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert [item.content.tool_call_id for item in tool_items] == ["call_1"]
    assert tool_items[0].content.result.status == "ok"
    assert is_plan_active(runtime.run.state) is False
    assert runtime.can_resume() is True


def test_runtime_load_replays_denied_continue_graph_false_as_stopped_run(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    _save_pending_tool_run(store, "run_denied_graph")
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_denied_graph:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_denied_graph",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "touch x"},
            risk=RiskLevel.RUNS_CODE,
            provider="local",
        )
    )
    journal.record_policy_decided(
        invocation_id,
        PolicyResult(
            decision=PolicyDecision.DENY,
            reason="stop graph",
            rule_name="deny_bash",
            continue_batch=False,
            continue_graph=False,
        ),
    )
    journal.record_finished(invocation_id, ToolResult(status="denied", text="denied"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_denied_graph")

    assert runtime.run.state.pending_tool_calls == []
    assert runtime.run.state.current_node is None
    assert runtime.run.state.done is True
    assert runtime.can_resume() is False


def test_runtime_load_replays_user_input_denial_as_stopped_run(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_user_input_denied", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [
        ToolCall(
            id="call_1",
            name=ASK_USER_QUESTION_TOOL,
            arguments=(
                '{"questions":[{"id":"q1","question":"Choose?","mode":"single",'
                '"options":[{"id":"a","label":"A"},{"id":"b","label":"B"}]}]}'
            ),
        )
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_user_input_denied:step_tools:call_1:1"
    arguments = {
        "questions": [
            {
                "id": "q1",
                "question": "Choose?",
                "mode": "single",
                "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            }
        ]
    }
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_user_input_denied",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name=ASK_USER_QUESTION_TOOL,
            arguments=arguments,
            risk=RiskLevel.USER_INPUT,
            provider="first_party",
        )
    )
    journal.record_finished(
        invocation_id,
        ToolResult(status="denied", text="User did not answer tool 'ask_user_question'."),
        continue_batch=False,
        continue_graph=False,
    )

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_user_input_denied")

    restored = runtime.tool_journal.get(invocation_id)
    assert restored is not None
    assert restored.continue_batch is False
    assert restored.continue_graph is False
    assert runtime.run.state.pending_tool_calls == []
    assert runtime.run.state.current_node is None
    assert runtime.run.state.done is True
    assert runtime.can_resume() is False


def test_runtime_load_replays_legacy_user_input_denial_as_stopped_run(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_legacy_user_input_denied", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id="call_1", name=ASK_USER_QUESTION_TOOL, arguments='{"questions":[]}')]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_legacy_user_input_denied:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_legacy_user_input_denied",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name=ASK_USER_QUESTION_TOOL,
            arguments={"questions": []},
            risk=RiskLevel.USER_INPUT,
            provider="first_party",
        )
    )
    journal.record_finished(invocation_id, ToolResult(status="denied", text="legacy user input denied"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_legacy_user_input_denied")

    assert runtime.run.state.pending_tool_calls == []
    assert runtime.run.state.current_node is None
    assert runtime.run.state.done is True
    assert runtime.can_resume() is False


@pytest.mark.asyncio
async def test_runtime_load_replays_continue_graph_false_after_remaining_batch_tools(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_stop_after_batch", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="bash", arguments='{"command": "deny"}'),
        ToolCall(id="call_2", name="echo", arguments='{"command": "still-run"}'),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_stop_after_batch:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_stop_after_batch",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "deny"},
            risk=RiskLevel.RUNS_CODE,
            provider="local",
        )
    )
    journal.record_policy_decided(
        invocation_id,
        PolicyResult(
            decision=PolicyDecision.DENY,
            reason="finish batch then stop",
            rule_name="deny_bash",
            continue_batch=True,
            continue_graph=False,
        ),
    )
    journal.record_finished(invocation_id, ToolResult(status="denied", text="denied"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_stop_after_batch")

    assert [call.id for call in runtime.run.state.pending_tool_calls] == ["call_2"]
    assert runtime.run.state.current_node == "tools"
    assert runtime.run.state.done is False
    provider = LocalToolProvider()
    provider.register(
        "echo",
        "Echo.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command: command,
    )
    node = ToolNode("tools", ToolExecutor(provider))
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(runtime.history, node_id="tools", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="resume_step",
        node_id="tools",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.stop is True
    assert [(observation.tool_call_id, observation.result.status) for observation in result.tool_observations] == [
        ("call_2", "ok")
    ]


def test_runtime_load_ignores_historical_denied_batch_control_already_in_memory(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="old_call_1",
            tool_name="bash",
            arguments={"command": "old"},
            result=ToolResult(status="denied", text="old denied"),
        ),
        metadata=node_metadata("run_history_batch", "tools", "old_step"),
    )
    run = Run(id="run_history_batch", history=history)
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [
        ToolCall(id="new_call_1", name="echo", arguments='{"command": "one"}'),
        ToolCall(id="new_call_2", name="echo", arguments='{"command": "two"}'),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    old_invocation_id = "run_history_batch:old_step:old_call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=old_invocation_id,
            run_id="run_history_batch",
            step_id="old_step",
            node_id="tools",
            tool_call_id="old_call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "old"},
            risk=RiskLevel.RUNS_CODE,
            provider="local",
        )
    )
    journal.record_policy_decided(
        old_invocation_id,
        PolicyResult(
            decision=PolicyDecision.DENY,
            reason="old stop batch",
            rule_name="old_deny",
            continue_batch=False,
            continue_graph=True,
        ),
    )
    journal.record_finished(old_invocation_id, ToolResult(status="denied", text="old denied"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_history_batch")

    assert [call.id for call in runtime.run.state.pending_tool_calls] == ["new_call_1", "new_call_2"]
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert [item.content.tool_call_id for item in tool_items] == ["old_call_1"]


def test_runtime_load_ignores_historical_denied_graph_stop_already_in_memory(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="old_call_1",
            tool_name="bash",
            arguments={"command": "old"},
            result=ToolResult(status="denied", text="old denied"),
        ),
        metadata=node_metadata("run_history_graph", "tools", "old_step"),
    )
    run = Run(id="run_history_graph", history=history)
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id="new_call_1", name="echo", arguments='{"command": "new"}')]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    old_invocation_id = "run_history_graph:old_step:old_call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=old_invocation_id,
            run_id="run_history_graph",
            step_id="old_step",
            node_id="tools",
            tool_call_id="old_call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "old"},
            risk=RiskLevel.RUNS_CODE,
            provider="local",
        )
    )
    journal.record_policy_decided(
        old_invocation_id,
        PolicyResult(
            decision=PolicyDecision.DENY,
            reason="old stop graph",
            rule_name="old_deny",
            continue_batch=False,
            continue_graph=False,
        ),
    )
    journal.record_finished(old_invocation_id, ToolResult(status="denied", text="old denied"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_history_graph")

    assert [call.id for call in runtime.run.state.pending_tool_calls] == ["new_call_1"]
    assert runtime.run.state.current_node == "tools"
    assert runtime.run.state.done is False
    assert runtime.can_resume() is True


def test_runtime_load_matches_journal_observations_by_step_when_tool_call_id_is_reused(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="echo",
            arguments={"command": "old"},
            result=ToolResult(status="ok", text="old"),
        ),
        metadata=node_metadata("run_reused_call_id", "tools", "old_step"),
    )
    run = Run(id="run_reused_call_id", history=history)
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments='{"command": "new"}')]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_reused_call_id:new_step:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_reused_call_id",
            step_id="new_step",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="echo",
            arguments={"command": "new"},
            risk=RiskLevel.SAFE,
            provider="local",
        )
    )
    journal.record_started(invocation_id)
    journal.record_finished(invocation_id, ToolResult(status="ok", text="new"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_reused_call_id")

    assert runtime.run.state.pending_tool_calls == []
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert [(item.content.tool_call_id, item.metadata.step_id) for item in tool_items] == [
        ("call_1", "old_step"),
        ("call_1", "new_step"),
    ]
    assert tool_items[-1].metadata.invocation_id == invocation_id
    assert tool_items[-1].content.result.text == "new"


def test_runtime_load_does_not_clear_current_pending_for_historical_missing_observation(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_historical_missing", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments='{"command": "new"}')]
    run.state.steps.append(
        Step(
            id="old_step",
            node_id="tools",
            inputs=ContextWindow(),
            output=StepOutput(),
            usage=Usage(),
        )
    )
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    old_invocation_id = "run_historical_missing:old_step:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=old_invocation_id,
            run_id="run_historical_missing",
            step_id="old_step",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="echo",
            arguments={"command": "old"},
            risk=RiskLevel.SAFE,
            provider="local",
        )
    )
    journal.record_started(old_invocation_id)
    journal.record_finished(old_invocation_id, ToolResult(status="ok", text="old"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_historical_missing")

    assert [call.id for call in runtime.run.state.pending_tool_calls] == ["call_1"]
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert [(item.content.tool_call_id, item.metadata.step_id) for item in tool_items] == [("call_1", "old_step")]
    assert tool_items[0].content.result.text == "old"


def test_runtime_load_does_not_replay_historical_missing_denial_for_current_pending(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_historical_denial", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments='{"command": "new"}')]
    run.state.steps.append(
        Step(
            id="old_step",
            node_id="tools",
            inputs=ContextWindow(),
            output=StepOutput(),
            usage=Usage(),
        )
    )
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    old_invocation_id = "run_historical_denial:old_step:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=old_invocation_id,
            run_id="run_historical_denial",
            step_id="old_step",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="echo",
            arguments={"command": "old"},
            risk=RiskLevel.SAFE,
            provider="local",
        )
    )
    journal.record_policy_decided(
        old_invocation_id,
        PolicyResult(
            decision=PolicyDecision.DENY,
            reason="old stop graph",
            rule_name="old_deny",
            continue_batch=False,
            continue_graph=False,
        ),
    )
    journal.record_finished(old_invocation_id, ToolResult(status="denied", text="old denied"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_historical_denial")

    assert [call.id for call in runtime.run.state.pending_tool_calls] == ["call_1"]
    assert runtime.run.state.current_node == "tools"
    assert runtime.run.state.done is False
    assert runtime.can_resume() is True
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert [(item.content.tool_call_id, item.metadata.step_id) for item in tool_items] == [("call_1", "old_step")]


def test_runtime_load_replays_batch_stop_for_canceled_invocation(tmp_path):
    # A user stop mid-batch journals the in-flight call as CANCELED; the live
    # path cancels the remaining calls without journaling them. On
    # crash-before-autosave recovery must replay that promise — restore the
    # cancel observation, skip the remaining same-batch calls, and keep the
    # run resumable (never marked done).
    store = SQLiteRunStore(tmp_path / "runs")
    run_id = "run_canceled_batch"
    run = Run(id=run_id, history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="bash", arguments='{"command": "touch x"}'),
        ToolCall(id="call_2", name="bash", arguments='{"command": "echo next"}'),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = f"{run_id}:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=run_id,
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "touch x"},
            risk=RiskLevel.RUNS_CODE,
            provider="first_party",
        )
    )
    journal.record_canceled(invocation_id, "user requested stop")

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run(run_id)

    assert runtime.run.state.pending_tool_calls == []
    assert runtime.run.state.done is False
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    by_call = {item.content.tool_call_id: item.content for item in tool_items}
    assert set(by_call) == {"call_1", "call_2"}
    assert by_call["call_1"].result.status == "denied"
    assert by_call["call_1"].result.termination is not None
    assert by_call["call_1"].result.termination.kind == ToolTerminationKind.CANCELED
    assert "user requested stop" in by_call["call_1"].result.text
    assert by_call["call_2"].result.status == "denied"
    assert by_call["call_2"].result.termination is not None
    assert by_call["call_2"].result.termination.kind == ToolTerminationKind.CANCELED
    assert "user requested stop" in by_call["call_2"].result.text
