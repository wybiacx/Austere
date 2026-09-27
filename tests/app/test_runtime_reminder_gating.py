from __future__ import annotations

import pytest

from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.app.runtime import AgentRuntimeV2
from austere.app.runtime.instructions import react_surface_instruction_layers
from austere.app.subagent import SUBAGENT_TOOL_SELECTION
from austere.core.tools.implementations.reminder import REMINDER_TOOL_NAMES
from austere.core.tools.providers import ToolSelection


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,filtered", [(False, False), (True, False), (True, True)])
async def test_runtime_reminder_surface_and_instructions(tmp_path, monkeypatch, enabled, filtered):
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())
    rt = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed"},
        mcp_workspace=[str(tmp_path)],
        reminder_tools=enabled,
        tool_selection=ToolSelection(deny_names=REMINDER_TOOL_NAMES) if filtered else None,
    )
    try:
        await rt.start(approval_callback=None)
        names = {tool.name for tool in rt.provider.list()}
        assert bool(names & REMINDER_TOOL_NAMES) == (enabled and not filtered)
        layers = react_surface_instruction_layers(rt, names)
        assert any(layer.name == "instructions.reminder_tools" for layer in layers) == (enabled and not filtered)
    finally:
        await rt.close()


def test_headless_has_no_reminder_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    rt = build_headless_runtime(
        HeadlessRuntimeConfig(workspace=tmp_path, read_settings=False, run_store="memory", memory_enabled=False)
    )
    assert not rt.reminder_tools
    assert rt.reminder_registry is None


def test_explorer_cannot_enable_reminders(tmp_path):
    with pytest.raises(ValueError, match="reminder_tools=False"):
        AgentRuntimeV2(
            llm_config={},
            mcp_workspace=[str(tmp_path)],
            prompt_profile="explorer",
            tool_selection=SUBAGENT_TOOL_SELECTION,
            plan_mode_tool=False,
            memory_enabled=False,
            skills_enabled=False,
            tool_vision=False,
            reminder_tools=True,
        )
