from __future__ import annotations

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.app.runtime.reminders import ensure_plan_state_reminder
from austere.app.subagent import SUBAGENT_TOOL_SELECTION
from austere.core.llm.anthropic_messages import build_anthropic_messages_request
from austere.core.llm.chat_completions_compatible import build_chat_completion_kwargs
from austere.core.llm.messages import (
    LLMMessage,
    TextBlock,
    serialize_llm_messages_to_openai_chat,
    serialize_llm_tools_to_openai_chat,
)
from austere.core.llm.openai_responses import build_openai_responses_request
from austere.core.prompts.profiles import custom_profile
from austere.core.tools.implementations.plan_mode import ENTER_PLAN_MODE_TOOL, PLAN_MODE_ONLY_TOOLS
from tests.helpers.plan_mode import _plan_executor


def _runtime(tmp_path, profile="react", **kwargs):
    return AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        run_store_path=tmp_path / "runs",
        prompt_profile=profile,
        **kwargs,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["react", custom_profile("You are a careful technical writer.", name="writer")])
async def test_planning_preserves_provider_prefixes_and_only_appends_history(tmp_path, profile):
    runtime = _runtime(tmp_path, profile)
    runtime.tooling.executor = _plan_executor(runtime.run, plan_files=runtime.plan_file_store)
    builder, _ = runtime.build_context_builders()
    runtime.begin_turn("Inspect the implementation")
    windows = [await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)]

    runtime.begin_plan_turn("Improve the implementation")
    windows.append(await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id))
    provider = runtime.executor.provider
    result = await provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "a different task"})
    assert result.status == "ok" and result.data == {"entered": False}
    before_repeat = list(runtime.history.items())
    ensure_plan_state_reminder(runtime)
    assert list(runtime.history.items()) == before_repeat
    windows.append(await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id))

    runtime.history.append_message(LLMMessage(role="assistant", content=[TextBlock("The plan is ready for review.")]))
    assert runtime.exit_plan_mode()
    windows.append(await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id))
    gate = await builder.build(runtime.history, node_id="gate", run_id=runtime.run.id)
    assert gate.llm_messages == windows[-1].llm_messages
    assert gate.estimated_tokens == windows[-1].estimated_tokens

    baseline_tools = windows[0].llm_tools
    assert {tool.name for tool in baseline_tools} >= PLAN_MODE_ONLY_TOOLS | {ENTER_PLAN_MODE_TOOL, "write_file"}
    previous_messages = []
    requests = []
    for window in windows:
        assert window.llm_tools == baseline_tools
        assert window.llm_messages[: len(previous_messages)] == previous_messages
        previous_messages = window.llm_messages
        messages = serialize_llm_messages_to_openai_chat(window.llm_messages)
        chat = build_chat_completion_kwargs(
            model_name="test",
            default_kwargs={},
            messages=messages,
            tools=serialize_llm_tools_to_openai_chat(window.llm_tools),
        )
        responses = build_openai_responses_request(
            model_name="test",
            default_kwargs={},
            messages=window.llm_messages,
            tools=window.llm_tools,
            prompt_cache_run_id=runtime.run.id,
        ).payload
        anthropic = build_anthropic_messages_request(
            model_name="test",
            default_kwargs={},
            messages=window.llm_messages,
            tools=window.llm_tools,
        ).payload
        requests.append(
            (
                [message for message in chat["messages"] if message["role"] == "system"],
                chat["tools"],
                responses["instructions"],
                responses["tools"],
                responses["prompt_cache_key"],
                anthropic["system"],
                anthropic["tools"],
            )
        )
    assert all(request == requests[0] for request in requests[1:])


@pytest.mark.asyncio
async def test_explorer_never_registers_planning_tools(tmp_path, monkeypatch):
    from austere.core.llm import LLMFactory
    from tests.helpers.plan_mode import PlanFlowLLM

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: PlanFlowLLM()))
    runtime = _runtime(
        tmp_path,
        "explorer",
        tool_selection=SUBAGENT_TOOL_SELECTION,
        plan_mode_tool=False,
        memory_enabled=False,
        skills_enabled=False,
        tool_vision=False,
    )
    await runtime.start(approval_callback=None)
    try:
        names = {tool.name for tool in runtime.provider.list()}
        assert names.isdisjoint(PLAN_MODE_ONLY_TOOLS | {ENTER_PLAN_MODE_TOOL})
        before = runtime.run.state.data.copy()
        with pytest.raises(ValueError, match="explorer"):
            runtime.begin_plan_turn("do not enter")
        assert runtime.run.state.data == before
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_disabling_automatic_entry_keeps_drafting_schemas(tmp_path, monkeypatch):
    from austere.core.llm import LLMFactory
    from tests.helpers.plan_mode import PlanFlowLLM

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: PlanFlowLLM()))
    runtime = _runtime(tmp_path, plan_mode_tool=False)
    await runtime.start(approval_callback=None)
    try:
        builder, _ = runtime.build_context_builders()
        before = await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)
        runtime.begin_plan_turn("user entry still works")
        after = await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)
        assert before.llm_tools == after.llm_tools
        names = {tool.name for tool in before.llm_tools}
        assert names >= PLAN_MODE_ONLY_TOOLS
        assert ENTER_PLAN_MODE_TOOL not in names
        assert "instructions.plan_mode_tool" not in {layer.name for layer in builder.instruction_layers}
    finally:
        await runtime.close()
