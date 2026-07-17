from __future__ import annotations

import json

import pytest

from austere.app.config import ROLE_PROMPT
from austere.app.runtime import AgentRuntimeV2
from austere.app.views import ReplayUserPrompt, build_replay_view
from austere.core.agents import build_react_graph
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.reminders import (
    SystemReminder,
    carried_reminder_messages,
    collect_system_reminders,
    collect_tool_reminders,
    render_system_reminders,
    system_reminder_message,
)
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.anthropic_messages import serialize_llm_messages_to_anthropic
from austere.core.llm.messages import ImageBlock
from austere.core.orchestration.engine import GraphEngine
from austere.core.persistence.codec import _decode_history_item, _encode_history_item
from austere.core.persistence.plan_file import PLAN_URI_PREFIX, plan_uri
from austere.core.prompts.catalog import PLAN_SYSTEM_PROMPT, SYSTEM_REMINDER_CONTRACT_PROMPT
from austere.core.prompts.profiles import compact_profile
from austere.core.runtime.plan import (
    is_plan_active,
)
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import build_default_tool_policy
from austere.core.tools.implementations.plan_mode import (
    EXIT_PLAN_MODE_TOOL,
    WRITE_PLAN_TOOL,
    build_plan_mode_provider,
)
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_from_dict, llm_text

PLAN_SYSTEM_MARKER = "You are Austere in plan mode"


def _reminder_metadata() -> HistoryMetadata:
    return HistoryMetadata(system_reminder=True)


def _append_reminder(store: HistoryStore, content: str) -> None:
    store.append_message(
        system_reminder_message([SystemReminder(name="a", content=content)]),
        metadata=_reminder_metadata(),
    )


def _runtime(tmp_path) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    return runtime


# ---------------------------------------------------------------------------
# reminders module


def test_render_wraps_each_reminder_in_tags():
    rendered = render_system_reminders(
        [SystemReminder(name="a", content="first"), SystemReminder(name="b", content="second")]
    )

    assert rendered == "<system-reminder>\nfirst\n</system-reminder>\n\n<system-reminder>\nsecond\n</system-reminder>"


def test_system_reminder_message_is_single_user_text_block():
    message = system_reminder_message([SystemReminder(name="a", content="note")])

    assert message.role == "user"
    assert len(message.content) == 1
    assert "<system-reminder>" in llm_text(message)
    assert "note" in llm_text(message)


def test_collect_skips_throwing_provider_and_empty_content():
    def broken():
        raise RuntimeError("boom")

    def ok():
        return [SystemReminder(name="ok", content="keep"), SystemReminder(name="empty", content="   ")]

    collected = collect_system_reminders([broken, ok])

    assert collected == (SystemReminder(name="ok", content="keep"),)
    assert collect_system_reminders([]) == ()


# ---------------------------------------------------------------------------
# history metadata


def test_history_metadata_round_trips_system_reminder_flag():
    encoded = HistoryMetadata(system_reminder=True).to_dict()

    assert encoded["system_reminder"] is True
    assert HistoryMetadata.from_dict(encoded).system_reminder is True
    assert HistoryMetadata.from_dict({}).system_reminder is False


def test_codec_round_trips_reminder_history_item():
    store = HistoryStore()
    _append_reminder(store, "note")
    item = next(store.items())

    decoded = _decode_history_item(_encode_history_item(item))

    assert decoded.metadata.system_reminder is True
    assert "<system-reminder>" in llm_text(decoded.content)


# ---------------------------------------------------------------------------
# begin_turn injection


def test_begin_turn_appends_reminder_after_user_message(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_system_reminder_provider(lambda: [SystemReminder(name="a", content="note")])

    runtime.begin_turn("hello")

    items = list(runtime.history.items())
    assert llm_text(items[-2].content) == "hello"
    assert items[-1].metadata.system_reminder is True
    assert items[-1].content.role == "user"
    assert "<system-reminder>" in llm_text(items[-1].content)
    assert "note" in llm_text(items[-1].content)


def test_begin_turn_without_reminders_appends_nothing(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_turn("hello")
    assert all(not item.metadata.system_reminder for item in runtime.history.items())

    runtime.register_system_reminder_provider(lambda: [])
    runtime.begin_turn("again")
    assert all(not item.metadata.system_reminder for item in runtime.history.items())


def test_begin_turn_survives_throwing_provider(tmp_path):
    runtime = _runtime(tmp_path)

    def broken():
        raise RuntimeError("boom")

    runtime.register_system_reminder_provider(broken)
    runtime.begin_turn("hello")

    items = list(runtime.history.items())
    assert llm_text(items[-1].content) == "hello"
    assert all(not item.metadata.system_reminder for item in items)


def test_begin_plan_turn_injects_reminder_too(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_system_reminder_provider(lambda: [SystemReminder(name="a", content="note")])

    runtime.begin_plan_turn("plan this")

    assert is_plan_active(runtime.run.state)
    items = list(runtime.history.items())
    assert items[-1].metadata.system_reminder is True


# ---------------------------------------------------------------------------
# context projection


@pytest.mark.asyncio
async def test_projection_keeps_reminder_in_history_order(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_system_reminder_provider(lambda: [SystemReminder(name="a", content="note")])
    runtime.begin_turn("hello")

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)

    user_texts = [llm_text(message) for message in window.llm_messages if message.role == "user"]
    assert user_texts[-2] == "hello"
    assert "<system-reminder>" in user_texts[-1]


@pytest.mark.asyncio
async def test_reminder_does_not_strip_images_from_current_user_message():
    store = HistoryStore()
    store.append_message(
        llm_from_dict(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look at this"},
                    {"type": "image_url", "image_url": {"url": "https://example.test/pic.png"}},
                ],
            }
        )
    )
    _append_reminder(store, "note")

    builder = AdaptiveHistoryBuilder(token_budget=0)
    window = await builder.build(store, node_id="llm", run_id="r1")

    real_user = window.llm_messages[0]
    assert llm_text(real_user) == "look at this"
    assert any(isinstance(block, ImageBlock) for block in real_user.content)


@pytest.mark.asyncio
async def test_compact_flat_transcript_excludes_reminders():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    _append_reminder(store, "secret-note")
    store.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    builder = AdaptiveHistoryBuilder(token_budget=0, prompt_profile=compact_profile())
    window = await builder.build(store, node_id="compact", run_id="r1")

    transcript = "\n".join(llm_text(message) for message in window.llm_messages)
    assert "hello" in transcript
    assert "done" in transcript
    assert "secret-note" not in transcript
    assert "<system-reminder>" not in transcript


# ---------------------------------------------------------------------------
# compaction carry-forward


def test_carried_reminders_are_those_after_last_real_user_message():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "turn one"}))
    _append_reminder(store, "old-note")
    store.append_message(llm_from_dict({"role": "user", "content": "turn two"}))
    _append_reminder(store, "current-note")
    store.append_message(llm_from_dict({"role": "assistant", "content": "working"}))

    carried = carried_reminder_messages(store.items())

    assert len(carried) == 1
    assert "current-note" in llm_text(carried[0])


def test_carried_reminders_reset_by_summary_so_recompaction_never_duplicates():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "turn"}))
    _append_reminder(store, "note")
    store.append_summary("summarized")
    # The carry that accompanied this summary:
    _append_reminder(store, "note")

    carried = carried_reminder_messages(store.items())

    assert len(carried) == 1


def test_carried_reminders_empty_without_current_turn_reminder():
    store = HistoryStore()
    _append_reminder(store, "old-note")
    store.append_message(llm_from_dict({"role": "user", "content": "turn"}))
    store.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    assert carried_reminder_messages(store.items()) == ()


@pytest.mark.asyncio
async def test_compaction_carries_current_reminder_past_summary():
    from austere.core.agents import build_react_graph
    from austere.core.context.history_store import HistoryItemKind
    from austere.core.llm import SingleModelRouter, StreamChunk
    from austere.core.orchestration.engine import GraphEngine
    from austere.core.orchestration.nodes import COMPACT_SYSTEM_PROMPT
    from austere.core.runtime.run import Run

    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    _append_reminder(store, "carry-me")

    class SummaryOnlyLLM:
        async def generate_stream(self, messages, tools=None):
            if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
                yield StreamChunk(delta_type="text", text="<summary>summarized</summary>")
            else:
                yield StreamChunk(delta_type="text", text="answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})

    run = Run(id="run_reminder_carry", history=store)
    run.state.data["force_compact"] = True

    await GraphEngine(max_auto_steps=5).run(
        build_react_graph(SingleModelRouter(SummaryOnlyLLM()), ToolExecutor(LocalToolProvider())),
        run,
    )

    items = list(store.items())
    summary_index = next(i for i, item in enumerate(items) if item.kind == HistoryItemKind.SUMMARY)
    carried = [i for i, item in enumerate(items) if item.metadata.system_reminder and i > summary_index]
    assert len(carried) == 1
    assert "carry-me" in llm_text(items[carried[0]].content)

    builder = AdaptiveHistoryBuilder(token_budget=0)
    window = await builder.build(store, node_id="llm", run_id=run.id)
    projected = "\n".join(llm_text(message) for message in window.llm_messages)
    assert "carry-me" in projected


# ---------------------------------------------------------------------------
# replay invisibility


def test_history_replay_hides_reminders():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    _append_reminder(store, "secret-note")
    store.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    view = build_replay_view(store)

    texts = [getattr(entry, "text", "") for entry in view.entries]
    assert any("hello" in text for text in texts)
    assert all("secret-note" not in text for text in texts)
    assert all("<system-reminder>" not in text for text in texts)


def test_run_replay_hides_reminders(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.register_system_reminder_provider(lambda: [SystemReminder(name="a", content="secret-note")])
    runtime.begin_turn("hello")
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "done"}))

    view = build_replay_view(runtime.run)

    prompts = [entry for entry in view.entries if isinstance(entry, ReplayUserPrompt)]
    assert prompts and all("secret-note" not in entry.text for entry in prompts)
    rendered = " ".join(str(entry) for entry in view.entries)
    assert "secret-note" not in rendered


# ---------------------------------------------------------------------------
# plan approval reminders


def _observation(
    name: str = EXIT_PLAN_MODE_TOOL,
    status: str = "ok",
    data: dict | None = None,
) -> ToolObservation:
    return ToolObservation(
        tool_call_id="call_1",
        tool_name=name,
        arguments={},
        result=ToolResult(status=status, text="done", data=data),
    )


def _tool_call_chunks(tool_id: str, name: str, arguments: dict, *, index: int = 0) -> list[StreamChunk]:
    return [
        StreamChunk(delta_type="tool_call", tool_index=index, tool_id=tool_id),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_name=name),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_args=json.dumps(arguments)),
    ]


class _PlanApproveLLM:
    """Plan turn: write_plan → exit_plan_mode(+trailing batched call) → react text."""

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if PLAN_SYSTEM_MARKER in system:
            if f"wrote {PLAN_URI_PREFIX}" not in transcript:
                for chunk in _tool_call_chunks("write_1", WRITE_PLAN_TOOL, {"content": "Plan: do the thing"}):
                    yield chunk
            else:
                for chunk in _tool_call_chunks("exit_1", EXIT_PLAN_MODE_TOOL, {}):
                    yield chunk
                for chunk in _tool_call_chunks("trail_1", WRITE_PLAN_TOOL, {"content": "trailing"}, index=1):
                    yield chunk
        else:
            yield StreamChunk(delta_type="text", text="executing approved plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _plan_runtime(tmp_path) -> AgentRuntimeV2:
    runtime = _runtime(tmp_path)
    runtime.model_router = SingleModelRouter(_PlanApproveLLM())
    provider = build_plan_mode_provider(
        lambda: runtime.run.state.data,
        plan_files=runtime.plan_file_store,
        current_run_id=lambda: runtime.run.id,
    )
    runtime.executor = ToolExecutor(
        provider,
        policy=build_default_tool_policy(),
        approval_callback=lambda invocation: ToolApprovalResult(
            approved=True, continue_batch=True, continue_graph=True
        ),
        plan_state_provider=lambda: runtime.run.state,
    )
    return runtime


async def _run_plan_graph(runtime: AgentRuntimeV2) -> None:
    llm_context, compact_context = runtime.build_context_builders()
    graph = build_react_graph(
        runtime.model_router,
        runtime.executor,
        llm_context=llm_context,
        compact_context=compact_context,
    )
    await GraphEngine(max_auto_steps=20, tool_reminder_provider=runtime.collect_tool_reminders).run(graph, runtime.run)


def test_collect_tool_reminders_is_fail_safe():
    def broken(observation):
        raise RuntimeError("boom")

    def ok(observation):
        return [SystemReminder(name="n", content=observation.tool_name)]

    collected = collect_tool_reminders([broken, ok], _observation())

    assert collected == (SystemReminder(name="n", content=EXIT_PLAN_MODE_TOOL),)


def test_plan_approval_reminder_fires_only_for_ok_exit(tmp_path):
    runtime = _runtime(tmp_path)

    reminders = runtime.collect_tool_reminders(_observation(data={"approved_file": "plan-1.md"}))
    assert len(reminders) == 1
    assert plan_uri("plan-1.md") in reminders[0].content
    assert "Begin executing" in reminders[0].content

    # A legacy ok result without data still nudges, with the generic plans URI.
    legacy = runtime.collect_tool_reminders(_observation())
    assert len(legacy) == 1
    assert "austere://plans/" in legacy[0].content

    assert runtime.collect_tool_reminders(_observation(status="error")) == ()
    assert runtime.collect_tool_reminders(_observation(name="read_file")) == ()


@pytest.mark.asyncio
async def test_approved_exit_appends_execution_reminder_after_whole_batch(tmp_path):
    runtime = _plan_runtime(tmp_path)
    runtime.begin_plan_turn("ship the feature")

    await _run_plan_graph(runtime)

    items = list(runtime.history.items())
    tool_indexes = [index for index, item in enumerate(items) if item.kind == HistoryItemKind.TOOL_RESULT]
    reminder_indexes = [index for index, item in enumerate(items) if item.metadata.system_reminder]

    # The approved exit and its batch-canceled trailing call both landed.
    exit_ok = [
        item
        for item in items
        if item.kind == HistoryItemKind.TOOL_RESULT
        and item.content.tool_name == EXIT_PLAN_MODE_TOOL
        and item.content.result.status == "ok"
    ]
    trailing = [
        item for item in items if item.kind == HistoryItemKind.TOOL_RESULT and item.content.tool_call_id == "trail_1"
    ]
    assert exit_ok and trailing
    # The approved file name rides the exit result's data (journal-persisted,
    # never LLM-projected) so crash replay can rebuild the reminder.
    assert exit_ok[0].content.result.data == {"approved_file": "plan-1.md"}

    # Exactly one execution reminder, appended after ALL tool observations —
    # a user-role message must never sit between two results of one batch.
    assert len(reminder_indexes) == 1
    assert reminder_indexes[0] > max(tool_indexes)
    reminder_text = llm_text(items[reminder_indexes[0]].content)
    assert "<system-reminder>" in reminder_text
    assert plan_uri("plan-1.md") in reminder_text
    assert "Begin executing" in reminder_text

    # The react LLM call after the reminder produced the execution response.
    transcript = "\n".join(str(llm_text(item.content) or "") for item in items if item.kind == HistoryItemKind.MESSAGE)
    assert "executing approved plan" in transcript


@pytest.mark.asyncio
async def test_no_reminder_repeats_on_later_turns(tmp_path):
    # The nudge is same-turn only: nothing tracks execution afterwards, so
    # later user turns never re-demand an already handled plan.
    runtime = _plan_runtime(tmp_path)
    runtime.begin_plan_turn("ship the feature")
    await _run_plan_graph(runtime)
    reminders_after_run = sum(1 for item in runtime.history.items() if item.metadata.system_reminder)

    runtime.begin_turn("looks good")
    runtime.begin_turn("and something else")

    assert sum(1 for item in runtime.history.items() if item.metadata.system_reminder) == reminders_after_run


def test_crash_replay_restores_approved_file_and_reminder(tmp_path):
    # Crash window: same-batch write_plan + exit_plan_mode finished ok in the
    # journal, but the node-boundary autosave never ran — the persisted
    # snapshot still has plan mode active with an EMPTY file pointer (the
    # write_plan pointer update was in-memory only). Recovery must rebuild
    # the reminder from the exit record's data, not the lost pointer.
    from austere.core.persistence import SQLiteRunStore, SQLiteToolInvocationJournal, snapshot_run
    from austere.core.runtime.run import Run
    from austere.core.tools.contracts.call import ToolCall
    from austere.core.tools.contracts.provider import RiskLevel
    from austere.core.tools.flow.journal import ToolInvocationRecord

    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_exit_crash", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.data["plan"] = {"active": True, "task": "ship", "entered_by": "user", "file": ""}
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name=WRITE_PLAN_TOOL, arguments=json.dumps({"content": "Plan"})),
        ToolCall(id="call_2", name=EXIT_PLAN_MODE_TOOL, arguments="{}"),
        ToolCall(id="call_3", name=WRITE_PLAN_TOOL, arguments=json.dumps({"content": "trailing"})),
    ]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(store.db_path)
    records = [
        (
            "run_exit_crash:step_tools:call_1:1",
            "call_1",
            0,
            WRITE_PLAN_TOOL,
            {"content": "Plan"},
            ToolResult(status="ok", text=f"wrote {plan_uri('plan-1.md')}"),
            True,
        ),
        (
            "run_exit_crash:step_tools:call_2:1",
            "call_2",
            1,
            EXIT_PLAN_MODE_TOOL,
            {},
            ToolResult(status="ok", text="approved", data={"approved_file": "plan-1.md"}),
            False,
        ),
    ]
    for invocation_id, call_id, batch_index, tool_name, arguments, result, continue_batch in records:
        journal.record_planned(
            ToolInvocationRecord(
                invocation_id=invocation_id,
                run_id="run_exit_crash",
                step_id="step_tools",
                node_id="tools",
                tool_call_id=call_id,
                batch_index=batch_index,
                tool_name=tool_name,
                arguments=arguments,
                risk=RiskLevel.SAFE,
                provider="local",
            )
        )
        journal.record_finished(invocation_id, result, continue_batch=continue_batch, continue_graph=True)

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store=store,
        instructions=InstructionBundle(),
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.load_run("run_exit_crash")

    assert is_plan_active(runtime.run.state) is False
    assert runtime.run.state.pending_tool_calls == []

    items = list(runtime.history.items())
    tool_indexes = [index for index, item in enumerate(items) if item.kind == HistoryItemKind.TOOL_RESULT]
    reminder_indexes = [index for index, item in enumerate(items) if item.metadata.system_reminder]
    # Restored batch: write_plan ok, exit ok, and the batch-stopped trailing
    # call; the re-injected reminder lands after all of them.
    assert len(tool_indexes) == 3
    assert len(reminder_indexes) == 1
    assert reminder_indexes[0] > max(tool_indexes)
    reminder_text = llm_text(items[reminder_indexes[0]].content)
    assert "<system-reminder>" in reminder_text
    assert plan_uri("plan-1.md") in reminder_text
    assert "Begin executing" in reminder_text


# ---------------------------------------------------------------------------
# prompt contract


def test_contract_present_in_react_and_planner_prompts():
    assert SYSTEM_REMINDER_CONTRACT_PROMPT in ROLE_PROMPT
    assert SYSTEM_REMINDER_CONTRACT_PROMPT in PLAN_SYSTEM_PROMPT
    assert "<system-reminder>" in SYSTEM_REMINDER_CONTRACT_PROMPT


# ---------------------------------------------------------------------------
# adapter smoke: consecutive user messages stay legal


def test_anthropic_serialization_accepts_consecutive_user_messages():
    messages = [
        llm_from_dict({"role": "user", "content": "hello"}),
        system_reminder_message([SystemReminder(name="a", content="note")]),
    ]

    _system, serialized = serialize_llm_messages_to_anthropic(messages)

    assert [entry["role"] for entry in serialized] == ["user", "user"]
