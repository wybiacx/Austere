from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import openai
import pytest

from austere.app.factory import InMemoryRunStore
from austere.app.model_selection import ModelSelection
from austere.app.repl import _handle_command, _print_repl_error
from austere.app.runtime import AgentRuntimeV2
from austere.app.runtime.assembly import build_safety_reviewer
from austere.app.session import AgentSession
from austere.app.settings_file import ModelEntry, ProviderEntry, SafetyReviewEntry, Settings
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.instructions import InstructionBundle
from austere.core.llm import LLMFactory, SingleModelRouter, StreamChunk
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.errors import LLMRequestRejected, LLMStreamInterrupted
from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolCall, ReasoningContent, TextBlock
from austere.core.runtime.event import EventKind
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


class FakeLLM:
    def __init__(self, **config):
        self.config = config
        self.model_name = config["model_name"]
        self.capabilities = ModelCapabilities(reasoning=True, vision=True, context_window=200000).merge(
            config.get("capabilities")
        )
        self.closed = 0
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls.append(messages)
        yield StreamChunk(delta_type="text", text="<summary>retained conversation</summary>")
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 100, "completion_tokens": 10})

    async def close(self):
        self.closed += 1


def _session(tmp_path, monkeypatch, *, fixed_reviewer=False, small_window=64000, small_budget=200000):
    settings = Settings(
        providers={
            "test": ProviderEntry(
                alias="test",
                type="chat_completions",
                api_key="test-only",
                base_url="https://example.invalid/v1",
                models={
                    "large": ModelEntry(
                        alias="large",
                        model_name="large",
                        token_budget=200000,
                        params={"reasoning_effort": "medium"},
                        reasoning_options={"high": {"reasoning_effort": "high"}},
                    ),
                    "small": ModelEntry(
                        alias="small",
                        model_name="small",
                        token_budget=small_budget,
                        capabilities={"context_window": small_window, "vision": False},
                        retry_delays=(0.01,),
                    ),
                },
            )
        },
        safety_review=SafetyReviewEntry("test", "large") if fixed_reviewer else None,
    )
    selection = ModelSelection(settings=settings, provider="test", model="large")
    initial = selection.resolve(selection.current)
    runtime = AgentRuntimeV2(
        llm_config=initial.config,
        model_provider_alias="test",
        token_budget=initial.token_budget,
        instructions=InstructionBundle(),
        memory_enabled=False,
        skills_enabled=False,
        run_store=InMemoryRunStore(),
        run_store_path=tmp_path,
    )
    runtime._llm = FakeLLM(**initial.config)
    runtime.model_router = SingleModelRouter(runtime._llm)
    runtime.provider = LocalToolProvider()
    runtime.executor = ToolExecutor(runtime.provider, policy=runtime.policy)
    created = []

    def create(**config):
        llm = FakeLLM(**config)
        created.append(llm)
        return llm

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(create))
    session = AgentSession(runtime, model="large", reasoning="medium", model_selection=selection)
    return session, created


def _parameter_error(parameter="reasoning_effort"):
    response = httpx.Response(400, request=httpx.Request("POST", "https://test.invalid"))
    body = {"param": parameter, "message": "sensitive-provider-data"}
    return openai.BadRequestError("sensitive-provider-data", response=response, body=body)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["message", "compact", "after_tool"])
@pytest.mark.parametrize("option", ["high", "default"])
async def test_rejected_effort_can_be_repaired_then_resumed_without_replaying_tools(
    tmp_path, monkeypatch, mode, option
):
    session, created = _session(tmp_path, monkeypatch)
    rt = session.runtime
    await session.set_model("test", "large", "xhigh")
    requests, tool_calls = [], []
    rt.provider.register(
        "count", "count once", {"type": "object", "properties": {}}, lambda: tool_calls.append(1) or "ok"
    )

    async def rejected(messages, tools=None, **kwargs):
        requests.append(messages)
        if mode == "after_tool" and len(requests) == 1:
            yield StreamChunk(
                delta_type="done",
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[LLMToolCall(id="once", name="count", arguments={})],
                ),
            )
            return
        raise _parameter_error()

    monkeypatch.setattr(rt._llm, "generate_stream", rejected)
    if mode == "compact":
        rt.history.append_message(LLMMessage(role="user", content=[TextBlock("keep original")]))
    try:
        with pytest.raises(LLMRequestRejected) as caught:
            await (session.compact() if mode == "compact" else session.submit_message("hello"))
        assert len(requests) == (2 if mode == "after_tool" else 1)
        assert session.models_view().issue == "paused"
        assert session.models_view(effort=True).issue == ""
        assert (await session.set_model("test", "small", "high")).view.code == "paused"
        view = session.request_rejection_view(caught.value)
        assert view.code == "effort_rejected" and view.effort_repair and view.reasoning == "xhigh"
        original_config = session.model_selection._config
        with monkeypatch.context() as changed_environment:
            changed_environment.setattr(
                session.model_selection,
                "_config",
                lambda choice: {**original_config(choice), "base_url": "https://different.invalid"},
            )
            assert (await session.set_model("test", "large", option)).view.code == "paused"
        history = list(rt.history.items())
        steps = tuple(step.id for step in rt.run.state.steps)
        results = []
        ui = SimpleNamespace(print_model_result=results.append, apply_status=lambda _: None, print_blank=lambda: None)
        _print_repl_error(caught.value, session, ui)
        assert results == [view]
        await _handle_command(f"/effort {option}", session, ui)
        assert results[-1].code == "changed" and results[-1].effort_repair
        assert session.reasoning == ("medium" if option == "default" else "high")
        assert list(rt.history.items()) == history
        assert tuple(step.id for step in rt.run.state.steps) == steps
        assert (await session.resume_current()).status == "ok"
        assert len(created[-1].calls) == 1
        assert tuple(step.id for step in rt.run.state.steps[: len(steps)]) == steps
        assert tool_calls == ([1] if mode == "after_tool" else [])
        assert session._effort_repair is None
        assert "sensitive-provider-data" not in repr(rt.snapshot().state)
        failed = next(event for event in rt.run.events if event.kind == EventKind.NODE_FAILED)
        assert failed.payload["request_rejection"] == {
            "status_code": 400,
            "parameter": "reasoning_effort",
            "partial": False,
        }
        assert "sensitive-provider-data" not in repr(failed.payload)
    finally:
        await rt.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", ["pending", "stop", "stale_step", "new_turn", "clear", "load", "rollback"])
async def test_repair_qualification_cannot_escape_its_failed_request(tmp_path, monkeypatch, blocker):
    session, _ = _session(tmp_path, monkeypatch)
    rt = session.runtime

    async def rejected(messages, tools=None, **kwargs):
        raise _parameter_error("temperature")
        yield

    monkeypatch.setattr(rt._llm, "generate_stream", rejected)
    try:
        with pytest.raises(LLMRequestRejected) as caught:
            await session.submit_message("hello")
        assert session.request_rejection_view(caught.value).code == "parameters_rejected"
        assert session._can_repair_effort()
        if blocker == "pending":
            rt.run.state.pending_tool_calls = [ToolCall(id="pending", name="count", arguments={})]
        elif blocker == "stop":
            session._stop_requested = True
        elif blocker == "stale_step":
            rt.run.state.steps[-1].id = "other-step"
        elif blocker == "new_turn":

            async def other_failure():
                raise RuntimeError("different failure")

            with pytest.raises(RuntimeError):
                await session._run_turn(other_failure)
        elif blocker == "clear":
            session.clear_conversation()
        elif blocker == "load":
            session.save_run()
            await session.load_run(rt.run.id)
        else:
            monkeypatch.setattr(rt, "preview_rollback", lambda _: SimpleNamespace(conflicts=()))
            monkeypatch.setattr(rt, "rollback", lambda *a, **kw: SimpleNamespace(applied=True, restored_paths=()))
            session.rollback("checkpoint", restore_workspace=False)
        assert not session._can_repair_effort()
        if rt.can_resume():
            assert (await session.set_model("test", "large", "high")).view.code == "paused"
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_partial_parameter_rejection_does_not_allow_repair(tmp_path, monkeypatch):
    session, _ = _session(tmp_path, monkeypatch)
    rt = session.runtime

    async def rejected(messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="partial")
        raise _parameter_error()

    monkeypatch.setattr(rt._llm, "generate_stream", rejected)
    try:
        await session.submit_message("hello")
        assert not session._can_repair_effort()
        assert rt.run.state.done and not rt.can_resume()
        assert session.models_view(effort=True).issue == ""
        assert (await session.set_model("test", "large", "high")).status == "ok"
        event = next(event for event in rt.run.events if event.kind == EventKind.LLM_STREAM_INTERRUPTED)
        assert event.payload["request_rejection"]["partial"]
        assert "sensitive-provider-data" not in repr(event.payload)
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_partial_summary_rejection_preserves_pause_and_blocks_effort_repair(tmp_path, monkeypatch):
    session, _ = _session(tmp_path, monkeypatch)
    rt = session.runtime
    rt.history.append_message(LLMMessage(role="user", content=[TextBlock("source")]))
    original = list(rt.history.items())

    async def rejected(messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="partial summary")
        raise _parameter_error()

    monkeypatch.setattr(rt._llm, "generate_stream", rejected)
    try:
        with pytest.raises(LLMStreamInterrupted) as caught:
            await session.compact()
        assert not session._can_repair_effort()
        assert not session.request_rejection_view(caught.value).effort_repair
        assert rt.run.state.current_node == "compact" and rt.can_resume()
        assert session.models_view(effort=True).issue == "paused"
        assert (await session.set_model("test", "large", "high")).view.code == "paused"
        assert list(rt.history.items()) == original
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_native_effort_is_shown_when_reopening_menu_and_default_restores(tmp_path, monkeypatch):
    session, _ = _session(tmp_path, monkeypatch)
    try:
        result = await session.set_model("test", "large", "future-effort")
        assert result.status == "ok"
        view = session.reasoning_options_view("test", "large")
        assert view.options == ("default", "high", "future-effort")
        assert view.selected == "future-effort" and view.source == "protocol"
        assert view.accepts_native
        await session.set_model("test", "large", "default")
        assert session.reasoning == "medium"
        assert session.reasoning_options_view("test", "large").options == ("default", "high")
    finally:
        await session.runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "budget, window", [(200000, 32000), (200000, 40000), (32000, 200000), (40000, 200000), (32000, None)]
)
async def test_switch_rejects_insufficient_effective_budget_without_changing_runtime(
    tmp_path, monkeypatch, budget, window
):
    session, created = _session(tmp_path, monkeypatch, small_budget=budget, small_window=window)
    rt = session.runtime
    old = (rt._llm, rt.model_router, rt.llm_config, rt.token_budget, rt.executor, session.model_selection.current)
    rt.history.append_message(LLMMessage(role="user", content=[TextBlock("keep original details")]))
    before = list(rt.history.items())
    try:
        result = await session.set_model("test", "small")
        assert result.status == "blocked" and result.view.code == "context_budget"
        assert (
            rt._llm,
            rt.model_router,
            rt.llm_config,
            rt.token_budget,
            rt.executor,
            session.model_selection.current,
        ) == old
        assert list(rt.history.items()) == before
        assert created[0].closed == 1 and old[0].closed == 0
        assert not created[0].calls and not rt.run.state.steps
    finally:
        await rt.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "budget, window, effective", [(40001, 200000, 40001), (200000, 40001, 40001), (0, 32000, 0), (-1, 32000, -1)]
)
async def test_switch_accepts_budget_above_headroom_or_disabled_compaction(
    tmp_path, monkeypatch, budget, window, effective
):
    session, created = _session(tmp_path, monkeypatch, small_budget=budget, small_window=window)
    try:
        result = await session.set_model("test", "small")
        assert result.status == "ok"
        assert session.runtime.token_budget == effective
        assert session.runtime._llm is created[0]
    finally:
        await session.runtime.close()


@pytest.mark.asyncio
async def test_switch_preserves_runtime_and_new_turn_and_compact_use_new_model(tmp_path, monkeypatch):
    session, created = _session(tmp_path, monkeypatch)
    rt = session.runtime
    old = rt._llm
    run, history, executor, provider, policy, registry = (
        rt.run,
        rt.history,
        rt.executor,
        rt.provider,
        rt.policy,
        rt.subagent_registry,
    )
    history.append_message(LLMMessage(role="user", content=[TextBlock("keep me")]))
    rt.run.state.data["plan"] = {"active": True}
    result = await session.set_model("test", "small")
    assert result.status == "ok" and result.view.code == "changed"
    assert (rt.run, rt.history, rt.executor, rt.provider, rt.policy, rt.subagent_registry) == (
        run,
        history,
        executor,
        provider,
        policy,
        registry,
    )
    assert rt.run.state.data["plan"] == {"active": True}
    assert len(history) == 1
    assert not rt.run.events
    assert old.closed == 1 and len(created) == 1
    assert rt._llm is created[0]
    assert rt.token_budget == 64000 and rt.retry_delays == (0.01,)
    assert session.context_status().compact_at_tokens == 24000
    assert not rt._model_vision_enabled()
    assert session.status().model == "small"
    assert (await session.submit_message("continue")).status == "ok"
    assert len(created[0].calls) == 1 and not old.calls
    assert [step.node_id for step in rt.run.state.steps] == ["gate", "llm", "human"]
    assert (await session.compact()).status == "ok"
    assert len(created[0].calls) == 2
    await rt.close()


@pytest.mark.asyncio
async def test_effort_command_updates_current_client_and_history_projection_without_changing_model(
    tmp_path, monkeypatch
):
    session, created = _session(tmp_path, monkeypatch)
    rt = session.runtime
    old = rt._llm
    source = rt.model_source()
    choice = session.model_selection.current
    preserved = (rt.run, rt.history, rt.executor, rt.provider, rt.policy, rt.subagent_registry)
    rt.run.state.data["plan"] = {"active": True}
    rt.history.append_message(LLMMessage(role="user", content=[TextBlock("earlier question")]))
    reasoning = ReasoningContent(text="private thought")
    original = LLMMessage(
        role="assistant",
        content=[TextBlock("portable answer")],
        reasoning=reasoning,
        metadata={"responses_output_items": [{"type": "reasoning", "encrypted_content": "encrypted-block"}]},
    )
    rt.history.append_message(original, metadata=HistoryMetadata(model_source=source))
    results, statuses = [], []
    ui = SimpleNamespace(
        print_model_result=results.append,
        apply_status=statuses.append,
        print_blank=lambda: None,
    )
    try:
        await _handle_command("/effort high", session, ui)
        assert results[-1].code == "changed" and results[-1].operation == "effort"
        assert session.model_selection.current == choice
        assert session.model_selection.parent_selection() == ("test", "large")
        assert (rt.run, rt.history, rt.executor, rt.provider, rt.policy, rt.subagent_registry) == preserved
        assert rt.run.state.data["plan"] == {"active": True}
        assert len(rt.history) == 2 and not rt.run.events
        assert rt._llm is created[0] and len(created) == 1 and old.closed == 1
        assert rt._llm.config["reasoning_effort"] == rt.llm_config["reasoning_effort"] == "high"
        assert (statuses[-1].model, statuses[-1].reasoning) == ("large", "high")
        assert rt.model_source() != source

        window = await rt.build_context_builders()[0].build(rt.history, node_id="llm", run_id=rt.run.id)
        projected = next(message for message in window.llm_messages if message.role == "assistant")
        assert window.model_source == rt.model_source()
        assert projected.content == original.content and projected.reasoning is None
        assert "responses_output_items" not in projected.metadata
        assert original.reasoning is reasoning and "responses_output_items" in original.metadata
        assert list(rt.history.items())[-1].metadata.model_source == source

        await _handle_command("/effort high", session, ui)
        assert results[-1].code == "unchanged" and len(created) == 1
        assert (await session.submit_message("continue")).status == "ok"
        assert len(created[0].calls) == 1 and not old.calls
        sent = next(message for message in created[0].calls[0] if message.role == "assistant")
        assert sent.reasoning is None and sent.content == original.content

        await _handle_command("/effort default", session, ui)
        assert results[-1].code == "changed" and len(created) == 2
        assert created[0].closed == 1
        assert rt._llm.config["reasoning_effort"] == rt.llm_config["reasoning_effort"] == "medium"
        assert (statuses[-1].model, statuses[-1].reasoning) == ("large", "medium")
        assert rt.model_source() == source and session.model_selection.current == choice
        assert session.model_selection.option == "default"
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_large_small_large_recovers_budget_and_effort_and_noop(tmp_path, monkeypatch):
    session, created = _session(tmp_path, monkeypatch)
    rt = session.runtime
    assert (await session.set_model("test", "large")).status == "noop"
    assert created == []
    await session.set_model("test", "small")
    await session.set_model("test", "large", "high")
    assert rt.token_budget == 200000
    assert rt.retry_delays is None
    assert rt.llm_config["reasoning_effort"] == "high"
    assert session.reasoning == "high" and session.model_selection.option == "high"
    assert rt._model_vision_enabled()
    assert (await session.set_model("test", "large", "high")).status == "noop"
    assert len(created) == 2
    await session.set_model("test", "large", "default")
    assert rt.llm_config["reasoning_effort"] == "medium"
    await rt.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["construct", "option", "choice"])
async def test_local_failure_is_atomic_and_does_not_echo_sdk_secrets(tmp_path, monkeypatch, failure):
    session, _ = _session(tmp_path, monkeypatch)
    rt = session.runtime
    previous = (rt._llm, rt.llm_config, rt.model_router, rt.token_budget, session.model, session.reasoning)
    if failure == "construct":

        def bad(**_kwargs):
            raise ValueError("sensitive-sdk-message")

        monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(bad))
    result = await session.set_model(
        "test", "absent" if failure == "choice" else "small", "bad option" if failure == "option" else "default"
    )
    assert result.status == "error"
    assert "sensitive-sdk-message" not in repr(result.view)
    assert previous == (rt._llm, rt.llm_config, rt.model_router, rt.token_budget, session.model, session.reasoning)
    assert rt._llm.closed == 0
    assert session.model_selection.current.model == "large"
    await rt.close()


@pytest.mark.asyncio
async def test_user_images_block_but_summarized_images_do_not(tmp_path, monkeypatch):
    session, created = _session(tmp_path, monkeypatch)
    rt = session.runtime
    original = LLMMessage(role="user", content=[ImageBlock(source="url", uri="https://image.invalid/image.png")])
    rt.history.append_message(original)
    before = list(rt.history.items())
    result = await session.set_model("test", "small")
    assert result.status == "blocked" and result.view.code == "images"
    assert session.model == "large"
    assert list(rt.history.items()) == before
    assert created[-1].closed == 1
    rt.history.append_summary("image summarized")
    assert (await session.set_model("test", "small")).status == "ok"
    assert next(rt.history.items()).content is original
    await rt.close()


@pytest.mark.asyncio
async def test_switch_is_blocked_during_turn_and_pending_or_interrupted_work(tmp_path, monkeypatch):
    session, created = _session(tmp_path, monkeypatch)
    session.runtime.run.state.pending_tool_calls = [ToolCall(id="c", name="read_file", arguments={})]
    assert (await session.set_model("test", "small")).view.code == "paused"
    assert len(session.runtime.run.state.pending_tool_calls) == 1
    session.runtime.run.state.pending_tool_calls = []
    session.runtime.run.state.current_node = "llm"
    assert (await session.set_model("test", "small")).view.code == "paused"
    session.runtime.run.state.current_node = None
    done = asyncio.Event()
    session._active_task = asyncio.create_task(done.wait())
    try:
        assert (await session.set_model("test", "small")).view.code == "busy"
        assert not created
    finally:
        done.set()
        await session._active_task
    await session.runtime.close()


@pytest.mark.asyncio
async def test_preparation_is_exclusive_and_cancellation_closes_candidate(tmp_path, monkeypatch):
    session, created = _session(tmp_path, monkeypatch)
    rt = session.runtime
    entered, release = asyncio.Event(), asyncio.Event()
    original_builder = rt.build_context_builders

    async def build(*args, **kwargs):
        entered.set()
        await release.wait()

    monkeypatch.setattr(rt, "build_context_builders", lambda: (SimpleNamespace(build=build), None))
    task = asyncio.create_task(session.set_model("test", "small"))
    await entered.wait()
    assert (await session.submit_message("not yet")).status == "blocked"
    assert (await session.compact()).status == "blocked"
    assert (await session.set_model("test", "small")).view.code == "busy"
    assert session.clear_conversation().status == "blocked"
    assert (await session.load_run("other")).status == "blocked"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert created[0].closed == 1
    assert session.model == "large" and not session._model_switching
    monkeypatch.setattr(rt, "build_context_builders", original_builder)
    await rt.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fixed", [False, True])
async def test_reviewer_cache_follows_only_when_not_pinned(tmp_path, monkeypatch, fixed):
    session, created = _session(tmp_path, monkeypatch, fixed_reviewer=fixed)
    rt = session.runtime
    if fixed:
        rt.safety_review_llm_config = dict(rt.llm_config)
    rt._safety_reviewer = build_safety_reviewer(rt)
    rt.executor.safety_reviewer = rt._safety_reviewer
    reviewer = rt._safety_reviewer
    previous = await reviewer._acquire_llm()
    await session.set_model("test", "small")
    assert rt.executor.safety_reviewer is reviewer
    acquired = await reviewer._acquire_llm()
    if fixed:
        assert acquired is previous and previous.closed == 0
    else:
        assert previous.closed == 1 and acquired is not previous
        assert acquired.model_name == "small"
    await rt.close()


@pytest.mark.asyncio
async def test_cleanup_failure_reports_applied_and_retains_resource_for_shutdown(tmp_path, monkeypatch):
    session, _ = _session(tmp_path, monkeypatch)
    old = session.runtime._llm
    attempts = 0

    async def close():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("sensitive-close-error")

    old.close = close
    result = await session.set_model("test", "small")
    assert result.status == "ok" and result.view.code == "cleanup_warning"
    assert session.model == "small"
    assert session.runtime._retired_llms == [old]
    assert "sensitive-close-error" not in repr(result.view)
    await session.runtime.close()
    assert attempts == 2


@pytest.mark.asyncio
async def test_clear_and_saved_run_loading_do_not_restore_model_selection(tmp_path, monkeypatch):
    session, _ = _session(tmp_path, monkeypatch)
    rt = session.runtime
    rt.history.append_message(LLMMessage(role="user", content=[TextBlock("old conversation")]))
    snapshot = rt.save_run()
    await session.set_model("test", "small")
    session.clear_conversation()
    assert session.model == "small"
    await session.load_run(snapshot.run_id)
    assert session.model == "small" and rt._llm.model_name == "small"
    fresh, _ = _session(tmp_path, monkeypatch)
    assert fresh.model == "large"
    await fresh.runtime.close()
    await rt.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fixed", [False, True])
async def test_subagent_selection_is_read_at_each_spawn_unless_pinned(tmp_path, monkeypatch, fixed):
    from austere.app.settings_file import SubagentEntry
    from austere.app.subagent import build_subagent_spawn_executor
    from austere.core.tools.implementations.subagent import SubagentRequest

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    created = []

    def create(**config):
        llm = FakeLLM(**config)
        created.append(llm)
        return llm

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(create))
    parent = ["deepseek", "before"]
    settings = Settings(subagent=SubagentEntry(provider="deepseek", model="fixed")) if fixed else None
    execute = build_subagent_spawn_executor(
        settings=settings,
        parent_provider="deepseek",
        parent_model="initial",
        parent_selection=lambda: tuple(parent),
        workspaces=[str(tmp_path)],
    )
    request = SubagentRequest(task="answer briefly", expected_output="one sentence")
    assert (await execute(request)).status == "completed"
    parent[1] = "after"
    assert (await execute(request)).status == "completed"
    assert [llm.model_name for llm in created] == (["fixed", "fixed"] if fixed else ["before", "after"])
    assert all(llm.closed == 1 for llm in created)


@pytest.mark.asyncio
async def test_active_compaction_blocks_switch_until_it_finishes(tmp_path, monkeypatch):
    session, created = _session(tmp_path, monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()

    async def run_compact(runtime, **kwargs):
        assert runtime is session.runtime
        entered.set()
        await release.wait()

    monkeypatch.setattr("austere.app.session.run_manual_compact_v2", run_compact)
    task = asyncio.create_task(session.compact())
    await entered.wait()
    try:
        assert (await session.set_model("test", "small")).view.code == "busy"
        assert created == []
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not session._turn_active()
    await session.runtime.close()


@pytest.mark.asyncio
async def test_cross_provider_switch_keeps_run_id_hooks_and_uses_native_reasoning(tmp_path, monkeypatch):
    settings = Settings(
        providers={
            "responses": ProviderEntry(
                alias="responses",
                type="openai_responses",
                api_key="test-only",
                models={
                    "mini": ModelEntry(alias="mini", model_name="gpt-5.4-mini"),
                },
            ),
            "router": ProviderEntry(
                alias="router",
                type="chat_completions",
                preset="openrouter",
                api_key="test-only",
                models={
                    "mini": ModelEntry(alias="mini", model_name="openai/gpt-5.4-mini"),
                },
            ),
        }
    )
    selection = ModelSelection(settings=settings, provider="responses", model="mini")
    initial = selection.resolve(selection.current)
    rt = AgentRuntimeV2(
        llm_config=initial.config,
        model_provider_alias="responses",
        instructions=InstructionBundle(),
        memory_enabled=False,
        skills_enabled=False,
        run_store=InMemoryRunStore(),
        run_store_path=tmp_path,
    )
    rt._llm = FakeLLM(**initial.config)
    rt.model_router = SingleModelRouter(rt._llm)
    rt.executor = ToolExecutor(LocalToolProvider())
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **config: FakeLLM(**config)))
    session = AgentSession(rt, model=initial.choice.model_name, model_selection=selection)
    original_source = rt.model_source()
    assert (await session.set_model("router", "mini", "high")).status == "ok"
    assert rt._llm.config["extra_body"]["reasoning"]["effort"] == "high"
    assert "reasoning_effort" not in rt._llm.config
    hook = rt._llm.config["current_run_id"]
    previous_id = rt.run.id
    assert hook() == previous_id
    rt.clear_history()
    assert hook() == rt.run.id and hook() != previous_id
    assert rt.model_source() != original_source
    assert (await session.set_model("responses", "mini", "high")).status == "ok"
    assert rt._llm.config["reasoning"] == {"effort": "high"}
    assert "extra_body" not in rt._llm.config
    assert rt._llm.config["current_run_id"]() == rt.run.id
    await rt.close()


@pytest.mark.asyncio
async def test_running_subagent_keeps_its_model_while_later_spawn_uses_new_selection(tmp_path, monkeypatch):
    from austere.app.subagent import build_subagent_spawn_executor
    from austere.core.tools.implementations.subagent import SubagentRequest

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    entered, release = asyncio.Event(), asyncio.Event()
    created = []

    class BlockingLLM(FakeLLM):
        async def generate_stream(self, messages, tools=None):
            if self.model_name == "before":
                entered.set()
                await release.wait()
            async for chunk in super().generate_stream(messages, tools):
                yield chunk

    def create(**config):
        llm = BlockingLLM(**config)
        created.append(llm)
        return llm

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(create))
    parent = ["deepseek", "before"]
    execute = build_subagent_spawn_executor(
        settings=None,
        parent_provider="deepseek",
        parent_model="initial",
        parent_selection=lambda: tuple(parent),
        workspaces=[str(tmp_path)],
    )
    request = SubagentRequest(task="answer briefly", expected_output="one sentence")
    old_task = asyncio.create_task(execute(request))
    await entered.wait()
    try:
        parent[1] = "after"
        assert (await execute(request)).status == "completed"
        assert created[0].model_name == "before" and created[0].closed == 0
    finally:
        release.set()
        await old_task
    assert [llm.model_name for llm in created] == ["before", "after"]
    assert all(llm.closed == 1 for llm in created)
