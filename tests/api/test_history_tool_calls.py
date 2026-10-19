from __future__ import annotations

import json

import pytest

from austere.api.results import ResultCursor, history_from_run, result_from_run
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm.messages import LLMMessage, LLMToolCall, TextBlock
from austere.core.persistence import SQLiteRunStore, SQLiteToolInvocationJournal, snapshot_run
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation, ToolRecovery
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import (
    PersistedToolOutput,
    ToolResult,
    ToolResultOutput,
    ToolTermination,
    ToolTerminationKind,
)
from austere.core.tools.flow.journal import ToolInvocationRecord
from austere.core.tools.implementations.user_question import ASK_USER_QUESTION_TOOL, planned_tool_arguments
from tests.helpers.runtime_recovery import _runtime_for_sqlite_journal


def _user(run: Run, text: str) -> None:
    run.history.append_message(LLMMessage(role="user", content=[TextBlock(text)]))


def _assistant(run: Run, step_id: str, text: str, *calls: tuple[str, str], metadata: HistoryMetadata | None = None):
    message = LLMMessage(
        role="assistant",
        content=[TextBlock(text)] if text else [],
        tool_calls=[LLMToolCall(id=call_id, name=name, arguments={"n": call_id}) for call_id, name in calls],
    )
    meta = node_metadata(run.id, "llm", step_id)
    run.history.append_message(message, metadata=meta.merge(metadata))


def _observe(run: Run, step_id: str, call_id: str, name: str, result: ToolResult, *, metadata=None) -> None:
    observation = ToolObservation(
        tool_call_id=call_id,
        tool_name=name,
        arguments={"n": call_id},
        result=result,
        invocation_id=f"{run.id}:{step_id}:{call_id}:0" if step_id else "",
    )
    run.history.append_tool_observation(observation, metadata=metadata or node_metadata(run.id, "tools", step_id))


def _summary(message):
    return (message.role, message.content, [(c.id, c.status, c.result_text, c.step_id) for c in message.tool_calls])


def test_history_interleaves_text_and_tool_calls_in_order():
    run = Run(id="run", history=HistoryStore())
    _user(run, "go")
    _assistant(run, "llm-1", "looking", ("a", "read"), ("b", "grep"))
    _observe(run, "tools-1", "a", "read", ToolResult(status="ok", text="A"))
    _observe(run, "tools-1", "b", "grep", ToolResult(status="error", text="B failed", error="boom"))
    _assistant(run, "llm-2", "", ("c", "bash"))
    _observe(run, "tools-2", "c", "bash", ToolResult(status="timeout", text="slow"))
    _assistant(run, "llm-3", "done")

    messages = history_from_run(run).messages

    assert [_summary(m) for m in messages] == [
        ("user", "go", []),
        ("assistant", "looking", [("a", "ok", "A", "tools-1"), ("b", "error", "B failed", "tools-1")]),
        ("assistant", "", [("c", "timeout", "slow", "tools-2")]),
        ("assistant", "done", []),
    ]
    failed = messages[1].tool_calls[1]
    assert (failed.name, failed.arguments, failed.error, failed.node_id) == ("grep", {"n": "b"}, "boom", "tools")
    assert failed.invocation_id == "run:tools-1:b:0"
    assert messages[1].id == "llm-1"


def test_reused_call_ids_pair_within_their_batch():
    run = Run(id="run", history=HistoryStore())
    _assistant(run, "llm-1", "", ("same", "echo"), ("same", "echo"))
    _observe(run, "tools-1", "same", "echo", ToolResult(status="ok", text="first"))
    _observe(run, "tools-1", "same", "echo", ToolResult(status="ok", text="second"))
    _assistant(run, "llm-2", "", ("same", "echo"))
    _observe(run, "tools-2", "same", "echo", ToolResult(status="ok", text="third"))

    calls = [[c.result_text for c in m.tool_calls] for m in history_from_run(run).messages]

    assert calls == [["first", "second"], ["third"]]


def test_denied_canceled_and_unanswered_outcomes_are_reported():
    run = Run(id="run", history=HistoryStore())
    _assistant(run, "llm-1", "", ("w", "write_file"), ("x", "bash"), ("p", "read"))
    _observe(run, "tools-1", "w", "write_file", ToolResult(status="denied", text="denied: not now"))
    skipped = ToolTermination(kind=ToolTerminationKind.SKIPPED_AFTER_DENIAL)
    _observe(run, "", "x", "bash", ToolResult(status="denied", text="skipped", termination=skipped))
    canceled = ToolTermination(kind=ToolTerminationKind.CANCELED, reason="user_stop", canceled_by="runtime")
    synthetic = HistoryMetadata(run_id=run.id, node_id="tools", synthetic=True)
    _observe(
        run, "", "p", "read", ToolResult(status="denied", text="canceled", termination=canceled), metadata=synthetic
    )

    calls = history_from_run(run).messages[0].tool_calls

    assert [(c.status, c.termination.kind if c.termination else None) for c in calls] == [
        ("denied", None),
        ("denied", "skipped_after_denial"),
        ("denied", "canceled"),
    ]
    assert calls[2].termination.canceled_by == "runtime"
    assert calls[2].step_id == ""


def test_declared_call_without_result_stays_pending():
    run = Run(id="run", history=HistoryStore())
    _assistant(run, "llm-1", "", ("a", "write_file"))

    [call] = history_from_run(run).messages[0].tool_calls

    assert (call.id, call.name, call.arguments, call.status, call.step_id) == ("a", "write_file", {"n": "a"}, "", "")


def test_truncated_result_reports_omitted_characters():
    run = Run(id="run", history=HistoryStore())
    _assistant(run, "llm-1", "", ("a", "bash"), ("b", "bash"))
    stored = PersistedToolOutput(path="/tmp/out.txt", uri="austere://tool-output/out.txt", chars=50_123, sha256="")
    spilled = ToolResultOutput(context_truncated=True, visible_output_chars=50_000, persisted=stored)
    unsaved = ToolResultOutput(context_truncated=True, visible_output_chars=50_000, persist_error="disk full")
    _observe(run, "tools-1", "a", "bash", ToolResult(status="ok", text="head [output truncated]", output=spilled))
    _observe(run, "tools-1", "b", "bash", ToolResult(status="ok", text="head [output truncated]", output=unsaved))

    calls = history_from_run(run).messages[0].tool_calls

    assert [(c.result_truncated, c.result_omitted_chars) for c in calls] == [(True, 123), (True, 0)]


def test_hidden_declarations_and_plan_internal_results_stay_hidden():
    run = Run(id="run", history=HistoryStore())
    _assistant(run, "llm-1", "plan", ("a", "write_plan"), metadata=HistoryMetadata(plan_internal=True))
    _observe(run, "tools-1", "a", "write_plan", ToolResult(status="ok", text="hidden"))
    _assistant(run, "llm-2", "", ("b", "read"))
    _observe(
        run,
        "tools-2",
        "b",
        "read",
        ToolResult(status="ok", text="internal"),
        metadata=HistoryMetadata(run_id=run.id, node_id="plan_tools", plan_internal=True),
    )

    messages = history_from_run(run).messages

    assert [_summary(m) for m in messages] == [("assistant", "", [("b", "", "", "")])]


def test_turn_result_messages_scope_results_to_the_turn():
    run = Run(id="run", history=HistoryStore())
    _assistant(run, "llm-1", "", ("a", "read"))
    cursor = ResultCursor.capture(run)
    _observe(run, "tools-1", "a", "read", ToolResult(status="ok", text="A"))
    _assistant(run, "llm-2", "", ("b", "read"))
    _observe(run, "tools-2", "b", "read", ToolResult(status="ok", text="B"))

    result = result_from_run(run, cursor=cursor)

    assert [_summary(m) for m in result.messages] == [("assistant", "", [("b", "ok", "B", "tools-2")])]
    assert [_summary(m) for m in history_from_run(run).messages] == [
        ("assistant", "", [("a", "ok", "A", "tools-1")]),
        ("assistant", "", [("b", "ok", "B", "tools-2")]),
    ]


def _step(step_id: str, node_id: str, *calls: tuple[str, str]) -> Step:
    declared = [ToolCall(id=call_id, name="echo", arguments=f'{{"n": "{n}"}}') for call_id, n in calls]
    return Step(
        id=step_id, node_id=node_id, inputs=ContextWindow(), output=StepOutput(tool_calls=declared), usage=Usage()
    )


def _echo_batch(run: Run, step_id: str, n: str) -> None:
    message = LLMMessage(
        role="assistant", content=[], tool_calls=[LLMToolCall(id="c", name="echo", arguments={"n": n})]
    )
    run.history.append_message(message, metadata=node_metadata(run.id, "llm", step_id))


def _recovered(run: Run, step_id: str, n: str, text: str) -> None:
    invocation_id = f"{run.id}:{step_id}:c:0"
    observation = ToolObservation(
        tool_call_id="c",
        tool_name="echo",
        arguments={"n": n},
        result=ToolResult(status="ok", text=text),
        invocation_id=invocation_id,
        recovery=ToolRecovery(source="journal", invocation_id=invocation_id),
    )
    run.history.append_tool_observation(observation, metadata=node_metadata(run.id, "tools", step_id))


def _batch_results(run: Run) -> list[list[tuple[str, str, str]]]:
    return [[(c.status, c.result_text, c.step_id) for c in m.tool_calls] for m in history_from_run(run).messages]


def _saved_run_with_two_batches(tmp_path, run_id: str, *, old_step_persisted: bool):
    """Batch 1 declared call ``c``; its tool step's result reached only the journal. Batch 2 reuses ``c``."""
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id=run_id, history=HistoryStore())
    _echo_batch(run, "llm-1", "old")
    _echo_batch(run, "llm-2", "new")
    run.state.steps.extend([_step("llm-1", "llm", ("c", "old")), _step("llm-2", "llm", ("c", "new"))])
    if old_step_persisted:
        run.state.steps.insert(1, _step("tools-old", "tools"))
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id="c", name="echo", arguments='{"n": "new"}')]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    return store, SQLiteToolInvocationJournal(store.db_path)


def _journal_result(journal, run_id: str, step_id: str, n: str, text: str) -> None:
    invocation_id = f"{run_id}:{step_id}:c:0"
    record = ToolInvocationRecord(
        invocation_id=invocation_id,
        run_id=run_id,
        step_id=step_id,
        node_id="tools",
        tool_call_id="c",
        batch_index=0,
        tool_name="echo",
        arguments={"n": n},
        risk=RiskLevel.SAFE,
        provider="local",
    )
    journal.record_planned(record)
    journal.record_started(invocation_id)
    journal.record_finished(invocation_id, ToolResult(status="ok", text=text))


def test_recovered_result_of_an_earlier_batch_never_fills_a_reused_id(tmp_path):
    store, journal = _saved_run_with_two_batches(tmp_path, "run_old", old_step_persisted=True)
    _journal_result(journal, "run_old", "tools-old", "old", "old result")

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_old")

    # Recovery appends the old result after batch 2 and keeps batch 2 pending.
    assert [call.id for call in runtime.run.state.pending_tool_calls] == ["c"]
    assert _batch_results(runtime.run) == [[("ok", "old result", "tools-old")], [("", "", "")]]


def test_recovered_result_of_the_open_batch_completes_it(tmp_path):
    store, journal = _saved_run_with_two_batches(tmp_path, "run_open", old_step_persisted=False)
    _journal_result(journal, "run_open", "tools-new", "new", "new result")

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_open")

    assert runtime.run.state.pending_tool_calls == []
    assert _batch_results(runtime.run) == [[("", "", "")], [("ok", "new result", "tools-new")]]


def test_recovered_result_keeps_the_later_batch_result_of_a_reused_id():
    run = Run(id="run", history=HistoryStore())
    run.state.steps.extend(
        [_step("llm-1", "llm", ("c", "old")), _step("tools-1", "tools"), _step("tools-1b", "tools")]
        + [_step("llm-2", "llm", ("c", "new")), _step("tools-2", "tools")]
    )
    _echo_batch(run, "llm-1", "old")
    _recovered(run, "tools-1b", "old", "rerun")
    _echo_batch(run, "llm-2", "new")
    _recovered(run, "tools-1", "old", "stale")
    _observe(run, "tools-2", "c", "echo", ToolResult(status="ok", text="fresh"))

    assert _batch_results(run) == [[("ok", "rerun", "tools-1b")], [("ok", "fresh", "tools-2")]]


def test_unpersisted_recovered_result_needs_the_planned_call():
    run = Run(id="run", history=HistoryStore())
    run.state.steps.append(_step("llm-1", "llm", ("c", "new")))
    _echo_batch(run, "llm-1", "new")
    _recovered(run, "tools-other", "other", "unrelated")

    assert _batch_results(run) == [[("", "", "")]]


@pytest.mark.parametrize("later_id", ["d", "c"])
def test_recovered_result_survives_later_batches_and_reloads(tmp_path, later_id):
    store, journal = _saved_run_with_two_batches(tmp_path, "run_continue", old_step_persisted=False)
    _journal_result(journal, "run_continue", "tools-new", "new", "new result")
    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_continue")

    # The run continues with a later batch, with a new or a reused call id.
    run = runtime.run
    run.state.steps.extend([_step("llm-3", "llm", (later_id, "next")), _step("tools-3", "tools")])
    message = LLMMessage(
        role="assistant", content=[], tool_calls=[LLMToolCall(id=later_id, name="echo", arguments={"n": "next"})]
    )
    run.history.append_message(message, metadata=node_metadata(run.id, "llm", "llm-3"))
    _observe(run, "tools-3", later_id, "echo", ToolResult(status="ok", text="next result"))
    expected = [[("", "", "")], [("ok", "new result", "tools-new")], [("ok", "next result", "tools-3")]]
    assert _batch_results(run) == expected

    runtime.save_run()
    runtime.load_run("run_continue")

    assert _batch_results(runtime.run) == expected


@pytest.mark.parametrize(("journaled_text", "shown"), [("Which market?", True), ("Another question?", False)])
def test_recovered_question_result_matches_its_compact_declaration(tmp_path, journaled_text, shown):
    # The model declares the compact form; the tool node journals the normalized one.
    compact = {"questions": [{"text": "Which market?", "choices": ["Stocks", "Futures"]}]}
    asked = {"questions": [{**compact["questions"][0], "text": journaled_text}]}
    journaled = planned_tool_arguments(ASK_USER_QUESTION_TOOL, asked)
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_question", history=HistoryStore())
    message = LLMMessage(
        role="assistant", content=[], tool_calls=[LLMToolCall(id="q", name=ASK_USER_QUESTION_TOOL, arguments=compact)]
    )
    run.history.append_message(message, metadata=node_metadata(run.id, "llm", "llm-1"))
    declared = ToolCall(id="q", name=ASK_USER_QUESTION_TOOL, arguments=json.dumps(compact))
    run.state.steps.append(
        Step(id="llm-1", node_id="llm", inputs=ContextWindow(), output=StepOutput(tool_calls=[declared]), usage=Usage())
    )
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [declared]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_question:tools-1:q:0"
    record = ToolInvocationRecord(
        invocation_id=invocation_id,
        run_id="run_question",
        step_id="tools-1",
        node_id="tools",
        tool_call_id="q",
        batch_index=0,
        tool_name=ASK_USER_QUESTION_TOOL,
        arguments=journaled,
        risk=RiskLevel.USER_INPUT,
        provider="first_party",
    )
    journal.record_planned(record)
    journal.record_started(invocation_id)
    journal.record_finished(invocation_id, ToolResult(status="ok", text="Which market? -> Futures"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_question")

    expected = ("ok", "Which market? -> Futures", "tools-1") if shown else ("", "", "")
    assert _batch_results(runtime.run) == [[expected]]
