from __future__ import annotations

import asyncio
import os
import ssl
import time
from pathlib import Path

import httpx
import pytest

from austere.app.config import ROLE_PROMPT
from austere.app.runners import resume_react_v2, run_react_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.agents import build_react_graph
from austere.core.artifacts import Artifact
from austere.core.context.history_metadata import HistoryMetadata, node_metadata
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.instructions import InstructionBundle
from austere.core.llm import ModelCapabilities, SingleModelRouter, StreamChunk
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.errors import LLMStreamInterrupted
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolSchema,
    TextBlock,
    serialize_llm_message_to_openai_chat,
)
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.llm_node import LLMNode
from austere.core.orchestration.nodes.llm_struct_node import LLMStructNode
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.persistence import (
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    snapshot_run,
)
from austere.core.prompts.catalog import REACT_IDENTITY_PROMPT, REACT_TURN_ENDING_PROMPT
from austere.core.resources import ResourceCapability, ResourceError
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import HumanStateKey, is_awaiting_human
from austere.core.runtime.interrupts import (
    InterruptMessage,
    InterruptReason,
    InterruptStateKey,
)
from austere.core.runtime.plan import PLAN_ENTER_USED_KEY, get_plan_task, is_plan_active
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.runtime.tool_recovery import RECOVERED_TOOL_STOP_AFTER_BATCH_KEY
from austere.core.skills import builtin_skills_root
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.provider import RiskLevel, ToolPlanning
from austere.core.tools.contracts.result import PersistedToolOutput, ToolResult, ToolResultOutput, ToolTerminationKind
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from austere.core.tools.flow.policy import PolicyDecision, PolicyResult
from austere.core.tools.implementations.builtins import ALL_BUILTIN_TOOL_NAMES
from austere.core.tools.implementations.user_question import ASK_USER_QUESTION_TOOL
from austere.core.tools.providers.filtered import FilteredToolProvider, ToolSelection
from austere.core.tools.providers.local import LocalToolProvider
from austere.core.tools.providers.mcp import MCPServerConfig
from tests.llm_helpers import llm_from_dict, llm_text


@pytest.mark.asyncio
async def test_runtime_v2_injects_role_prompt_once_before_summary():
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.history, node_id="llm", run_id="run-1")

    system_messages = [message for message in window.llm_messages if message.role == "system"]
    assert len(system_messages) == 1
    assert llm_text(system_messages[0]) == ROLE_PROMPT
    assert window.llm_messages[1].role == "user"
    assert llm_text(window.llm_messages[1]) == "hello"


@pytest.mark.asyncio
async def test_runtime_v2_keeps_role_prompt_after_summary_compaction():
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.history.append_summary("<summary>older conversation</summary>")
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "continue"}))

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.history, node_id="llm", run_id="run-1")

    assert window.llm_messages[0].role == "system"
    assert llm_text(window.llm_messages[0]) == ROLE_PROMPT
    assert "<summary>older conversation</summary>" in llm_text(window.llm_messages[1])
    assert window.llm_messages[2].role == "user"
    assert llm_text(window.llm_messages[2]) == "continue"


@pytest.mark.asyncio
async def test_runtime_v2_injects_environment_and_project_instructions(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Project rule: keep CLI stable.", encoding="utf-8")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))

    llm_context, _compact_context = runtime.build_context_builders()
    window = await llm_context.build(runtime.history, node_id="llm", run_id="run-1")

    system_messages = [message for message in window.llm_messages if message.role == "system"]
    assert len(system_messages) == 1
    system = llm_text(system_messages[0])
    assert REACT_IDENTITY_PROMPT in system
    assert REACT_TURN_ENDING_PROMPT in system
    assert "Environment:" in system
    assert f"current workspace: {tmp_path.resolve(strict=False)}" in system
    assert "cwd:" not in system
    assert "Project rule: keep CLI stable." in system
    assert "not-needed" not in system
    assert window.llm_messages[1].role == "user"
    assert llm_text(window.llm_messages[1]) == "hello"


def test_runtime_instructions_stay_stable_within_loaded_run(monkeypatch, tmp_path):
    import austere.core.instructions.sources as sources

    (tmp_path / "AGENTS.md").write_text("Project rule: initial.", encoding="utf-8")
    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-01")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)
    assert "current date: 2099-01-01" in rendered
    assert "Project rule: initial." in rendered

    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-02")
    (tmp_path / "AGENTS.md").write_text("Project rule: changed mid-run.", encoding="utf-8")
    runtime.begin_turn("continue")

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)
    assert "current date: 2099-01-01" in rendered
    assert "Project rule: initial." in rendered
    assert "2099-01-02" not in rendered
    assert "changed mid-run" not in rendered


def test_clear_history_starts_new_run_with_refreshed_runtime_instructions(monkeypatch, tmp_path):
    import austere.core.instructions.sources as sources

    (tmp_path / "AGENTS.md").write_text("Project rule: initial.", encoding="utf-8")
    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-01")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
    )
    first_run_id = runtime.run.id

    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-02")
    (tmp_path / "AGENTS.md").write_text("Project rule: after clear.", encoding="utf-8")
    runtime.clear_history()

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)
    assert runtime.run.id != first_run_id
    assert "current date: 2099-01-02" in rendered
    assert "Project rule: after clear." in rendered
    assert "2099-01-01" not in rendered
    assert "Project rule: initial." not in rendered


def test_load_run_reresolves_runtime_instructions_for_current_host(monkeypatch, tmp_path):
    import austere.core.instructions.sources as sources

    (tmp_path / "AGENTS.md").write_text("Project rule: initial.", encoding="utf-8")
    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-01")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
    )
    runtime.run.state.current_node = "llm"
    runtime.run.state.done = False
    saved = runtime.save_run()

    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-02")
    (tmp_path / "AGENTS.md").write_text("Project rule: changed before resume.", encoding="utf-8")
    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
    )
    restored.load_run(saved.run_id)

    rendered = "\n".join(layer.content for layer in restored.instruction_layers)
    assert "current date: 2099-01-02" in rendered
    assert "Project rule: changed before resume." in rendered
    assert "2099-01-01" not in rendered
    assert "Project rule: initial." not in rendered


def test_load_run_rerenders_tool_mode_for_current_process(tmp_path):
    # The motivating scenario: a run started under sandbox mode resumed by a
    # process whose effective tool mode is host must not keep claiming sandbox
    # in the system prompt.
    llm_config = {
        "provider": "chat_completions",
        "model_name": "test",
        "api_key": "not-needed",
        "base_url": "http://127.0.0.1/v1",
    }
    runtime = AgentRuntimeV2(
        llm_config=llm_config,
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
        tool_mode="sandbox",
    )
    runtime.run.state.current_node = "llm"
    runtime.run.state.done = False
    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)
    assert "tool mode: sandbox" in rendered
    saved = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config=llm_config,
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
        tool_mode="host",
    )
    restored.load_run(saved.run_id)

    rendered = "\n".join(layer.content for layer in restored.instruction_layers)
    assert "tool mode: host" in rendered
    assert "tool mode: sandbox" not in rendered
    assert "inside an OS sandbox" not in rendered


def test_load_run_preserves_caller_owned_instruction_bundle(tmp_path):
    llm_config = {
        "provider": "chat_completions",
        "model_name": "test",
        "api_key": "not-needed",
        "base_url": "http://127.0.0.1/v1",
    }
    runtime = AgentRuntimeV2(
        llm_config=llm_config,
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
    )
    runtime.run.state.current_node = "llm"
    runtime.run.state.done = False
    saved = runtime.save_run()

    custom = InstructionBundle()
    restored = AgentRuntimeV2(
        llm_config=llm_config,
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
        instructions=custom,
    )
    restored.load_run(saved.run_id)

    assert restored.instructions is custom


def test_rollback_reresolves_runtime_instructions_for_current_host(monkeypatch, tmp_path):
    import austere.core.instructions.sources as sources

    (tmp_path / "AGENTS.md").write_text("Project rule: initial.", encoding="utf-8")
    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-01")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
    )
    runtime.save_run()
    checkpoint = runtime.list_checkpoints()[-1]

    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-02")
    (tmp_path / "AGENTS.md").write_text("Project rule: current at rollback time.", encoding="utf-8")

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False)

    assert result.applied
    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)
    assert "current date: 2099-01-02" in rendered
    assert "Project rule: current at rollback time." in rendered
    assert "2099-01-01" not in rendered
    assert "Project rule: initial." not in rendered


def test_rollback_after_cross_mode_resume_keeps_current_tool_mode(tmp_path):
    # The reviewer scenario: a checkpoint captured under sandbox mode, resumed
    # by a host-mode process, then rolled back — the prompt must keep the
    # host-mode guidance instead of reviving the sandbox claim.
    llm_config = {
        "provider": "chat_completions",
        "model_name": "test",
        "api_key": "not-needed",
        "base_url": "http://127.0.0.1/v1",
    }
    runtime = AgentRuntimeV2(
        llm_config=llm_config,
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
        tool_mode="sandbox",
    )
    runtime.run.state.current_node = "llm"
    runtime.run.state.done = False
    saved = runtime.save_run()
    checkpoint = runtime.list_checkpoints()[-1]

    restored = AgentRuntimeV2(
        llm_config=llm_config,
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
        tool_mode="host",
    )
    restored.load_run(saved.run_id)
    result = restored.rollback(checkpoint.checkpoint_id, restore_workspace=False)

    assert result.applied
    rendered = "\n".join(layer.content for layer in restored.instruction_layers)
    assert "tool mode: host" in rendered
    assert "tool mode: sandbox" not in rendered
    assert "inside an OS sandbox" not in rendered


def test_load_legacy_run_keeps_current_runtime_instructions(monkeypatch, tmp_path):
    import austere.core.instructions.sources as sources

    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-02")
    (tmp_path / "AGENTS.md").write_text("Project rule: current legacy fallback.", encoding="utf-8")
    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
    )
    legacy = Run(id="run_legacy_runtime_instructions", history=HistoryStore())
    legacy.state.current_node = "llm"
    legacy.state.done = False
    restored.run_store.save(snapshot_run(legacy, graph_name="plannable_react"))

    restored.load_run(legacy.id)

    rendered = "\n".join(layer.content for layer in restored.instruction_layers)
    assert "current date: 2099-01-02" in rendered
    assert "Project rule: current legacy fallback." in rendered


@pytest.mark.asyncio
async def test_react_execution_does_not_refresh_runtime_instructions(monkeypatch, tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
    )
    runtime.model_router = SingleModelRouter(FinalOnlyLLM())
    runtime.executor = ToolExecutor(LocalToolProvider())

    def fail_refresh():
        raise AssertionError("runtime instructions must stay stable within a loaded run")

    monkeypatch.setattr(runtime, "refresh_runtime_instructions", fail_refresh)

    await run_react_v2(runtime, "hello")

    messages = list(runtime.history.items(kind=HistoryItemKind.MESSAGE))
    assert llm_text(messages[-1].content) == "ok"


@pytest.mark.asyncio
async def test_resume_react_execution_uses_reresolved_runtime_instructions(monkeypatch, tmp_path):
    import austere.core.instructions.sources as sources

    (tmp_path / "AGENTS.md").write_text("Project rule: initial.", encoding="utf-8")
    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-01")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "resume this"}))
    runtime.run.state.current_node = "llm"
    runtime.run.state.done = False
    saved = runtime.save_run()

    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-02")
    (tmp_path / "AGENTS.md").write_text("Project rule: changed before resume.", encoding="utf-8")
    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
    )
    restored.model_router = SingleModelRouter(FinalOnlyLLM())
    restored.executor = ToolExecutor(LocalToolProvider())
    restored.load_run(saved.run_id)

    await resume_react_v2(restored)

    rendered = "\n".join(layer.content for layer in restored.instruction_layers)
    assert "current date: 2099-01-02" in rendered
    assert "Project rule: changed before resume." in rendered
    assert "2099-01-01" not in rendered
    assert "Project rule: initial." not in rendered


def test_explicit_refresh_runtime_instructions_picks_up_current_workspace_state(monkeypatch, tmp_path):
    import austere.core.instructions.sources as sources

    (tmp_path / "AGENTS.md").write_text("Project rule: initial.", encoding="utf-8")
    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-01")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
    )

    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-02")
    (tmp_path / "AGENTS.md").write_text("Project rule: refreshed.", encoding="utf-8")
    runtime.refresh_runtime_instructions()

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)
    assert "current date: 2099-01-02" in rendered
    assert "Project rule: refreshed." in rendered
    assert "2099-01-01" not in rendered
    assert "Project rule: initial." not in rendered


def test_reload_skills_only_refreshes_skill_manifest_layer(monkeypatch, tmp_path):
    import austere.core.instructions.sources as sources

    (tmp_path / "AGENTS.md").write_text("Project rule: initial.", encoding="utf-8")
    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-01")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
    )
    before_non_skill = tuple(layer for layer in runtime.instruction_layers if layer.name != "instructions.skills")

    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-02")
    (tmp_path / "AGENTS.md").write_text("Project rule: changed mid-run.", encoding="utf-8")
    skill_dir = tmp_path / ".austere" / "skills" / "project-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: project-skill\ndescription: project skill visible after reload\n---\nUse it.\n",
        encoding="utf-8",
    )

    runtime.reload_skills()

    after_non_skill = tuple(layer for layer in runtime.instruction_layers if layer.name != "instructions.skills")
    assert after_non_skill == before_non_skill
    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)
    assert "project-skill: project skill visible after reload" in rendered
    assert "current date: 2099-01-01" in rendered
    assert "Project rule: initial." in rendered
    assert "2099-01-02" not in rendered
    assert "changed mid-run" not in rendered


@pytest.mark.asyncio
async def test_runtime_v2_skills_disabled_drops_manifest_and_tool_together(monkeypatch, tmp_path):
    # skills_enabled=False must remove BOTH the Available Skills manifest and
    # the skill tool (a manifest without the tool, or the tool without the
    # manifest, would each be a capability lie).
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())
    skill_dir = tmp_path / ".austere" / "skills" / "project-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: project-skill\ndescription: should stay invisible\n---\nUse it.\n",
        encoding="utf-8",
    )

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        tool_mode="host",
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        skills_enabled=False,
    )

    assert "instructions.skills" not in {layer.name for layer in runtime.instruction_layers}
    runtime.reload_skills()
    assert "instructions.skills" not in {layer.name for layer in runtime.instruction_layers}

    await runtime.start(approval_callback=None)
    assert "skill" not in {definition.name for definition in runtime.provider.list()}


def test_reload_skills_after_resume_only_refreshes_skill_manifest_layer(monkeypatch, tmp_path):
    import austere.core.instructions.sources as sources

    (tmp_path / "AGENTS.md").write_text("Project rule: initial.", encoding="utf-8")
    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-01")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
    )
    runtime.run.state.current_node = "llm"
    runtime.run.state.done = False
    saved = runtime.save_run()

    monkeypatch.setattr(sources, "_current_date", lambda: "2099-01-02")
    (tmp_path / "AGENTS.md").write_text("Project rule: changed before resume.", encoding="utf-8")
    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
    )
    restored.load_run(saved.run_id)
    before_non_skill = tuple(layer for layer in restored.instruction_layers if layer.name != "instructions.skills")
    skill_dir = tmp_path / ".austere" / "skills" / "resumed-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: resumed-skill\ndescription: visible after resume reload\n---\nUse it.\n",
        encoding="utf-8",
    )

    restored.reload_skills()

    after_non_skill = tuple(layer for layer in restored.instruction_layers if layer.name != "instructions.skills")
    assert after_non_skill == before_non_skill
    rendered = "\n".join(layer.content for layer in restored.instruction_layers)
    assert "resumed-skill: visible after resume reload" in rendered
    assert "current date: 2099-01-02" in rendered
    assert "Project rule: changed before resume." in rendered
    assert "2099-01-01" not in rendered
    assert "Project rule: initial." not in rendered


def test_refresh_runtime_instructions_preserves_caller_owned_bundle(tmp_path):
    # A caller-provided bundle is owned by the caller; explicit refresh must not
    # replace it with workspace-discovered environment/project/memory layers.
    (tmp_path / "AGENTS.md").write_text("Project rule: keep CLI stable.", encoding="utf-8")
    custom = InstructionBundle()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        instructions=custom,
    )

    runtime.refresh_runtime_instructions()

    assert runtime.instructions is custom
    assert runtime.instruction_layers == ()

    runtime.executor = ToolExecutor(LocalToolProvider())
    llm_context, _compact_context = runtime.build_context_builders()
    assert llm_context.react.instruction_layers == ()
    assert llm_context.plan.instruction_layers == ()


def test_runtime_v2_marks_first_party_tool_environment(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="sandbox",
        instruction_cwd=tmp_path,
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert "first-party tools: enabled" in rendered
    assert "tool mode: sandbox" in rendered
    assert "external MCP: disabled" in rendered
    assert "shell env: sensitive values filtered" in rendered


def _guidance_probe_provider(*, skip: frozenset[str] = frozenset()) -> LocalToolProvider:
    """A provider listing one representative anchor tool per guidance family,
    mirroring the real tools' static risks and planner listability."""
    provider = LocalToolProvider()

    async def _noop(**_kwargs) -> ToolResult:
        return ToolResult(status="ok", text="")

    registrations = (
        ("read_file", RiskLevel.READS_FS, None),
        ("git_status", RiskLevel.READS_FS, None),
        ("ask_user_question", RiskLevel.USER_INPUT, None),
        ("write_file", RiskLevel.WRITES_FS, None),
        ("bash", RiskLevel.RUNS_CODE, None),
        ("web_search", RiskLevel.NETWORK, None),
        # Task tools are SAFE but planner-unlisted, like the real ones.
        ("task_create", RiskLevel.SAFE, ToolPlanning(available=False)),
        # Flag-gated tools whose guidance must also follow the listing.
        ("explore", RiskLevel.READS_FS, None),
        ("enter_plan_mode", RiskLevel.SAFE, None),
    )
    for name, risk, planning in registrations:
        if name in skip:
            continue
        kwargs = {"risk": risk}
        if planning is not None:
            kwargs["planning"] = planning
        provider.register(name, f"{name} probe", {"type": "object", "properties": {}}, _noop, **kwargs)
    return provider


def test_runtime_v2_bundle_carries_no_tool_guidance(tmp_path):
    # Tool guidance follows each surface's actual tool listing (appended in
    # build_context_builders); the runtime-owned bundle keeps only
    # environment/project/memory/skills layers.
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="sandbox",
        instruction_cwd=tmp_path,
    )

    layer_names = {layer.name for layer in runtime.instruction_layers}
    assert not any(
        name in layer_names
        for name in (
            "instructions.filesystem_read",
            "instructions.git_tools",
            "instructions.ask_user_question",
            "instructions.filesystem_write",
            "instructions.shell_execution",
            "instructions.web_tools",
            "instructions.task_tools",
        )
    )
    assert "instructions.environment" in layer_names


def test_runtime_v2_tool_guidance_follows_each_surface_listing(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="sandbox",
        instruction_cwd=tmp_path,
    )

    runtime.executor = ToolExecutor(_guidance_probe_provider())
    llm_context, _compact_context = runtime.build_context_builders()

    # React lists the full probe set, so every guidance family appears.
    react_names = {layer.name for layer in llm_context.react.instruction_layers}
    assert "instructions.filesystem_read" in react_names
    assert "instructions.git_tools" in react_names
    assert "instructions.ask_user_question" in react_names
    assert "instructions.filesystem_write" in react_names
    assert "instructions.shell_execution" in react_names
    assert "instructions.web_tools" in react_names
    assert "instructions.task_tools" in react_names

    # The planner listing keeps only safe/read-only/user-input tools, so its
    # guidance shrinks to read/git/ask plus the exit contract.
    plan_names = {layer.name for layer in llm_context.plan.instruction_layers}
    assert "instructions.filesystem_read" in plan_names
    assert "instructions.git_tools" in plan_names
    assert "instructions.ask_user_question" in plan_names
    assert "instructions.filesystem_write" not in plan_names
    assert "instructions.shell_execution" not in plan_names
    assert "instructions.web_tools" not in plan_names
    assert "instructions.task_tools" not in plan_names
    assert "instructions.exit_plan_mode" in plan_names


def test_runtime_v2_tool_selection_removes_guidance_with_the_tool(tmp_path):
    # Capability honesty for any tool_selection embedder: a filtered-out tool
    # takes its usage guidance with it.
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="sandbox",
        instruction_cwd=tmp_path,
    )

    selection = ToolSelection(allow_risks=frozenset({RiskLevel.SAFE, RiskLevel.READS_FS}))
    runtime.executor = ToolExecutor(FilteredToolProvider(_guidance_probe_provider(), selection))
    llm_context, _compact_context = runtime.build_context_builders()

    react_names = {layer.name for layer in llm_context.react.instruction_layers}
    assert "instructions.filesystem_read" in react_names
    assert "instructions.git_tools" in react_names
    assert "instructions.filesystem_write" not in react_names
    assert "instructions.shell_execution" not in react_names
    assert "instructions.web_tools" not in react_names
    assert "instructions.ask_user_question" not in react_names


def test_runtime_v2_plan_and_subagent_guidance_follow_listing(tmp_path):
    # The flag-gated guidance layers (enter_plan_mode, explore) must ALSO
    # follow the listing: a ToolSelection denying those tools by name takes
    # their guidance with it, or the model keeps calling absent tools.
    async def fake_spawn(request, *, on_event=None):  # pragma: no cover - never invoked
        raise NotImplementedError

    def react_layer_names(selection):
        runtime = AgentRuntimeV2(
            llm_config={
                "provider": "chat_completions",
                "model_name": "test",
                "api_key": "not-needed",
                "base_url": "http://127.0.0.1/v1",
            },
            mcp_mode="sandbox",
            instruction_cwd=tmp_path,
            tool_selection=selection,
            subagent_executor=fake_spawn,
        )
        provider = _guidance_probe_provider()
        runtime.executor = ToolExecutor(
            FilteredToolProvider(provider, selection) if selection is not None else provider
        )
        llm_context, _compact_context = runtime.build_context_builders()
        return {layer.name for layer in llm_context.react.instruction_layers}

    unrestricted = react_layer_names(None)
    assert "instructions.plan_mode_tool" in unrestricted
    assert "instructions.subagent_tool" in unrestricted

    denied = react_layer_names(ToolSelection(deny_names=frozenset({"explore", "enter_plan_mode"})))
    assert "instructions.plan_mode_tool" not in denied
    assert "instructions.subagent_tool" not in denied


def test_runtime_v2_read_only_selection_drops_shell_environment_facts(tmp_path):
    # A selection without RUNS_CODE cannot list bash/shell, so the environment
    # layer must not describe a shell environment (capability honesty for any
    # tool_selection embedder, most importantly the explore subagent runtime).
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="host",
        instruction_cwd=tmp_path,
        tool_selection=ToolSelection(allow_risks=frozenset({RiskLevel.SAFE, RiskLevel.READS_FS})),
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)
    assert "first-party tools: enabled" in rendered
    assert "shell env:" not in rendered
    assert "workspace paths:" not in rendered
    assert "Commands start at the workspace root" not in rendered


def test_runtime_v2_marks_shell_env_when_execution_server_configured(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="host",
        minimal_env=True,
        env_allow=["PATH"],
        instruction_cwd=tmp_path,
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert "tool mode: host" in rendered
    assert "external MCP: disabled" in rendered
    assert "shell env: minimal" in rendered
    assert "shell env allowlist additions: PATH" in rendered


@pytest.mark.asyncio
async def test_runtime_v2_caps_token_budget_to_model_context_window(monkeypatch, tmp_path):
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **_kwargs: CapabilityOnlyLLM())
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
        token_budget=1000,
        run_store_path=tmp_path,
    )

    await runtime.start(approval_callback=None)
    try:
        assert runtime.token_budget == 128
    finally:
        await runtime.close()


def test_runtime_exposes_skill_roots_as_readonly(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
        memory_enabled=False,
        run_store_path=tmp_path,
    )

    roots = runtime._filesystem_readonly_roots()

    # Built-in and global skill roots are exposed read-only so read_file can load
    # bundled files that live outside the workspace.
    assert str(builtin_skills_root()) in roots
    assert str(runtime._skills_root_path()) in roots


class FinalOnlyLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class SlowStreamingLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="partial")
        self.started.set()
        await asyncio.sleep(30)


class SlowNoTextLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        self.started.set()
        await asyncio.sleep(30)
        if False:
            yield StreamChunk(delta_type="done")


class ReasoningOnlyLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(
            delta_type="reasoning",
            text="hidden plan",
            reasoning_metadata={
                "wire_format": "chat_completions",
                "wire_reasoning_field": "reasoning_content",
            },
        )
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class DetailsOnlyReasoningLLM:
    def __init__(self, *, text: str, wire_format: str):
        self.text = text
        self.wire_format = wire_format

    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text=self.text)
        yield StreamChunk(
            delta_type="done",
            reasoning_metadata={"wire_format": self.wire_format},
            reasoning_details=[{"type": "reasoning_item", "text": "hidden detail"}],
            usage={"total_tokens": 3},
        )


class InterruptedStreamLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="partial")
        raise LLMStreamInterrupted("peer closed connection without sending complete message body")


class RawTransportInterruptedStreamLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="partial")
        raise ssl.SSLError("record layer failure")


class ConnectFailingLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        raise RuntimeError("connect failed")
        if False:
            yield StreamChunk(delta_type="done")


class RetryThenSuccessLLM:
    def __init__(self, *failures: Exception):
        self.failures = list(failures)
        self.calls = 0

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class AlwaysFailingLLM:
    def __init__(self, exc: Exception):
        self.exc = exc
        self.calls = 0

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        raise self.exc
        if False:
            yield StreamChunk(delta_type="done")


class StatusCodeError(RuntimeError):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}")


async def _llm_node_context(runtime: AgentRuntimeV2, events: list[tuple[EventKind, dict]] | None = None) -> NodeContext:
    def emit(kind: EventKind, payload: dict) -> None:
        if events is not None:
            events.append((kind, payload))

    return NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=emit,
    )


class RecordingStructLLM:
    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls.append((messages, tools, kwargs))
        yield StreamChunk(delta_type="text", text='{"ok":true}')
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


class PromptOnlyStructLLM(RecordingStructLLM):
    capabilities = ModelCapabilities(json_mode=False)


class DoneMessageStructLLM:
    def __init__(
        self,
        message: LLMMessage,
        *,
        emit_tool_delta: bool = True,
        emit_tool_args: bool = True,
    ):
        self.message = message
        self.emit_tool_delta = emit_tool_delta
        self.emit_tool_args = emit_tool_args

    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="delta plan")
        if self.emit_tool_delta:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="read_file")
            if self.emit_tool_args:
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"path":"AGENTS.md"}')
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3}, message=self.message)


class CancelingRouter:
    def __init__(self, state):
        self.state = state

    async def acquire(self, node_id: str, purpose: str):
        self.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
        self.state.data[InterruptStateKey.CANCEL_REASON.value] = InterruptReason.USER_STOP.value
        raise asyncio.CancelledError


class CapabilityOnlyLLM:
    capabilities = ModelCapabilities(context_window=128)

    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="done")


def test_runtime_v2_default_run_store_is_under_home_austere():
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
    )

    assert runtime.run_store.root == Path.home() / ".austere"


def test_runtime_bootstraps_memory_index_skeleton(tmp_path):
    workspace = tmp_path / "workspace"
    memory_root = tmp_path / "memory"
    workspace.mkdir()

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store_path=tmp_path / "runs",
        memory_root=memory_root,
    )
    project_id = runtime._current_workspace_id()
    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert (memory_root / "index.md").is_file()
    assert (memory_root / "global" / "index.md").is_file()
    assert not (memory_root / "projects" / project_id).exists()
    assert "Index from austere://memory/index.md:" in rendered
    assert "Index from austere://memory/global/index.md:" in rendered
    assert f"current project memory: austere://memory/projects/{project_id}/" in rendered
    assert f"Index from austere://memory/projects/{project_id}/index.md:" not in rendered


def test_runtime_memory_bootstrap_does_not_overwrite_existing_indexes(tmp_path):
    workspace = tmp_path / "workspace"
    memory_root = tmp_path / "memory"
    project_id = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store_path=tmp_path / "probe-runs",
        memory_root=tmp_path / "probe-memory",
    )._current_workspace_id()
    project_index = memory_root / "projects" / project_id / "index.md"
    project_index.parent.mkdir(parents=True)
    (memory_root / "index.md").write_text("custom root\n", encoding="utf-8")
    (memory_root / "global").mkdir()
    (memory_root / "global" / "index.md").write_text("custom global\n", encoding="utf-8")
    project_index.write_text("custom project\n", encoding="utf-8")

    AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store_path=tmp_path / "runs",
        memory_root=memory_root,
    )

    assert (memory_root / "index.md").read_text(encoding="utf-8") == "custom root\n"
    assert (memory_root / "global" / "index.md").read_text(encoding="utf-8") == "custom global\n"
    assert project_index.read_text(encoding="utf-8") == "custom project\n"


def test_runtime_project_memory_id_is_frozen_after_startup_cwd_changes(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    other = tmp_path / "other"
    workspace.mkdir()
    other.mkdir()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store_path=tmp_path / "runs",
        memory_root=tmp_path / "memory",
    )
    project_id = runtime._current_workspace_id()

    monkeypatch.chdir(other)

    assert runtime._current_workspace_id() == project_id
    rendered = "\n".join(layer.content for layer in runtime._resolve_runtime_instructions().layers)
    assert f"current project memory: austere://memory/projects/{project_id}/" in rendered


def test_runtime_project_memory_id_uses_git_root_for_subdirectories(tmp_path):
    repo = tmp_path / "repo"
    subdir = repo / "pkg" / "module"
    subdir.mkdir(parents=True)
    (repo / ".git").mkdir()

    root_runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=repo,
        run_store_path=tmp_path / "root-runs",
        memory_root=tmp_path / "root-memory",
    )
    subdir_runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=subdir,
        run_store_path=tmp_path / "subdir-runs",
        memory_root=tmp_path / "subdir-memory",
    )

    assert subdir_runtime._current_workspace_id() == root_runtime._current_workspace_id()


def test_runtime_project_memory_id_uses_first_workspace_git_root(tmp_path):
    first = tmp_path / "first"
    first_subdir = first / "src"
    second = tmp_path / "second"
    first_subdir.mkdir(parents=True)
    second.mkdir()
    (first / ".git").mkdir()
    (second / ".git").mkdir()

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=second,
        mcp_workspace=[str(first_subdir), str(second)],
        run_store_path=tmp_path / "runs",
        memory_root=tmp_path / "memory",
    )
    expected = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=first,
        run_store_path=tmp_path / "expected-runs",
        memory_root=tmp_path / "expected-memory",
    )

    assert runtime._current_workspace_id() == expected._current_workspace_id()


def test_runtime_memory_can_be_disabled(tmp_path):
    memory_root = tmp_path / "memory"
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        run_store_path=tmp_path / "runs",
        memory_enabled=False,
        memory_root=memory_root,
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert not memory_root.exists()
    assert "Memory:" not in rendered
    with pytest.raises(ResourceError, match="unsupported austere resource namespace: 'memory'"):
        runtime.resource_resolver.resolve("austere://memory/global/preferences.md", ResourceCapability.READ_TEXT)


def test_runtime_memory_bootstrap_failure_is_reported_without_crashing(tmp_path, monkeypatch):
    original_mkdir = Path.mkdir
    memory_root = tmp_path / "memory"

    def fail_memory_mkdir(self, *args, **kwargs):
        if self == memory_root / "global":
            raise PermissionError(13, "Permission denied", str(self))
        return original_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", fail_memory_mkdir)

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        run_store_path=tmp_path / "runs",
        memory_root=memory_root,
    )
    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert "Memory:" in rendered
    assert "memory initialization failed" in rendered
    assert "PermissionError" in rendered
    assert "Permission denied" not in rendered
    assert str(memory_root) not in rendered


@pytest.mark.asyncio
async def test_llm_node_user_stop_suppresses_partial_message():
    runtime = _make_runtime()
    llm = SlowStreamingLLM()
    node = LLMNode("llm", SingleModelRouter(llm))
    events = []
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    task = asyncio.create_task(node.run(ctx))
    await llm.started.wait()
    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    task.cancel()

    result = await task

    assert result.stop is True
    assert len(result.llm_messages) == 1
    message = result.llm_messages[0]
    assert message.role == "assistant"
    assert llm_text(message) == f"partial\n\n{InterruptMessage.USER_STOP.value}"
    assert result.message_metadata == {
        0: HistoryMetadata(
            interrupted=True,
            partial=True,
            reason=InterruptReason.USER_STOP.value,
            canceled_by="user",
        )
    }
    assert result.output_text == "partial"


@pytest.mark.asyncio
async def test_llm_struct_node_buffers_text_without_json_response_format():
    runtime = _make_runtime()
    llm = RecordingStructLLM()
    node = LLMStructNode("plan_draft", SingleModelRouter(llm))
    events = []
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    result = await node.run(ctx)

    assert result.output_text == '{"ok":true}'
    assert "response_format" not in llm.calls[0][2]
    assert [kind for kind, _payload in events if kind in {EventKind.TEXT_DELTA, EventKind.CONTENT}] == []


@pytest.mark.asyncio
async def test_llm_struct_node_prefers_stream_done_message_for_history_output_and_pending_tool_calls():
    runtime = _make_runtime()
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final plan")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="read_file",
                arguments={"path": "FINAL.md"},
                wire_arguments='{"path":"FINAL.md"}',
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final plan"}],
                },
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "read_file",
                    "arguments": '{"path":"FINAL.md"}',
                },
            ]
        },
    )
    node = LLMStructNode(
        "plan_draft",
        SingleModelRouter(DoneMessageStructLLM(done_message)),
        outcome_extractor=lambda text: "final" if text == "adapter final plan" else "delta",
    )
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[LLMMessage(role="user", content=[TextBlock("draft a plan")])],
            llm_tools=[LLMToolSchema(name="read_file", description="Read file.", input_schema={"type": "object"})],
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.output_text == "adapter final plan"
    assert result.outcome == "final"
    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "read_file", '{"path":"FINAL.md"}')
    ]


@pytest.mark.asyncio
async def test_llm_struct_node_uses_done_message_tool_calls_without_stream_delta():
    runtime = _make_runtime()
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final plan")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="read_file",
                arguments={"path": "AGENTS.md"},
                wire_arguments='{"path":"AGENTS.md"}',
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final plan"}],
                },
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "read_file",
                    "arguments": '{"path":"AGENTS.md"}',
                },
            ]
        },
    )
    node = LLMStructNode(
        "plan_draft",
        SingleModelRouter(DoneMessageStructLLM(done_message, emit_tool_delta=False)),
    )
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[LLMMessage(role="user", content=[TextBlock("draft a plan")])],
            llm_tools=[LLMToolSchema(name="read_file", description="Read file.", input_schema={"type": "object"})],
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "read_file", '{"path":"AGENTS.md"}')
    ]


@pytest.mark.asyncio
async def test_llm_struct_node_uses_done_message_arguments_over_empty_stream_delta():
    runtime = _make_runtime()
    done_message = LLMMessage(
        role="assistant",
        content=[TextBlock("adapter final plan")],
        tool_calls=[
            LLMToolCall(
                id="call_1",
                name="read_file",
                arguments={"path": "AGENTS.md"},
                wire_arguments='{"path":"AGENTS.md"}',
            )
        ],
        metadata={
            "responses_output_items": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "adapter final plan"}],
                },
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "read_file",
                    "arguments": '{"path":"AGENTS.md"}',
                },
            ]
        },
    )
    node = LLMStructNode(
        "plan_draft",
        SingleModelRouter(DoneMessageStructLLM(done_message, emit_tool_args=False)),
    )
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[LLMMessage(role="user", content=[TextBlock("draft a plan")])],
            llm_tools=[LLMToolSchema(name="read_file", description="Read file.", input_schema={"type": "object"})],
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.llm_messages == [done_message]
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "read_file", '{"path":"AGENTS.md"}')
    ]


@pytest.mark.asyncio
async def test_llm_struct_node_materializes_artifact_images_before_provider_call():
    runtime = _make_runtime()
    artifact = runtime.run.artifacts.put(
        Artifact(id="image_1", name="image.png", mime_type="image/png", content=b"png bytes")
    )
    llm = RecordingStructLLM()
    node = LLMStructNode("plan_draft", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[
                LLMMessage(
                    role="user",
                    content=[ImageBlock(source="artifact", artifact_id=artifact.id, mime_type=artifact.mime_type)],
                )
            ]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
        artifacts=runtime.run.artifacts,
    )

    await node.run(ctx)

    image_block = next(block for block in llm.calls[0][0][0].content if isinstance(block, ImageBlock))
    assert image_block.source == "base64"
    assert image_block.artifact_id == artifact.id


@pytest.mark.asyncio
async def test_llm_struct_node_does_not_emit_structured_output_metadata_without_json_mode():
    runtime = _make_runtime()
    llm = PromptOnlyStructLLM()
    node = LLMStructNode("plan_draft", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.output_text == '{"ok":true}'
    assert "response_format" not in llm.calls[0][2]
    assert result.message_metadata == {}


@pytest.mark.asyncio
async def test_llm_struct_node_user_stop_during_acquire_does_not_mask_cancel():
    runtime = _make_runtime()
    node = LLMStructNode("plan_draft", CancelingRouter(runtime.run.state))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.stop is True
    assert result.output_text == ""
    assert result.message_metadata == {
        0: HistoryMetadata(
            interrupted=True,
            partial=False,
            reason=InterruptReason.USER_STOP.value,
            canceled_by="user",
        )
    }


@pytest.mark.asyncio
async def test_llm_node_user_stop_without_text_records_interruption_message():
    runtime = _make_runtime()
    llm = SlowNoTextLLM()
    node = LLMNode("llm", SingleModelRouter(llm))
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    task = asyncio.create_task(node.run(ctx))
    await llm.started.wait()
    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    task.cancel()

    result = await task

    assert result.stop is True
    assert len(result.llm_messages) == 1
    assert result.llm_messages[0].role == "assistant"
    assert llm_text(result.llm_messages[0]) == InterruptMessage.USER_STOP.value
    assert result.message_metadata == {
        0: HistoryMetadata(
            interrupted=True,
            partial=False,
            reason=InterruptReason.USER_STOP.value,
            canceled_by="user",
        )
    }
    assert result.output_text == ""


@pytest.mark.asyncio
async def test_llm_node_reasoning_only_response_does_not_persist_empty_assistant_message():
    runtime = _make_runtime()
    node = LLMNode("llm", SingleModelRouter(ReasoningOnlyLLM()))
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.llm_messages == []
    assert result.reasoning == "hidden plan"
    assert result.output_text == ""


@pytest.mark.asyncio
async def test_llm_node_preserves_done_chunk_reasoning_metadata_for_details_only_stream():
    runtime = _make_runtime()
    node = LLMNode(
        "llm",
        SingleModelRouter(DetailsOnlyReasoningLLM(text="answer", wire_format="openai_responses")),
    )
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert len(result.llm_messages) == 1
    reasoning = result.llm_messages[0].reasoning
    assert reasoning is not None
    assert reasoning.details == [{"type": "reasoning_item", "text": "hidden detail"}]
    assert reasoning.metadata == {"wire_format": "openai_responses"}
    assert serialize_llm_message_to_openai_chat(result.llm_messages[0]) == {
        "role": "assistant",
        "content": "answer",
    }


@pytest.mark.asyncio
async def test_llm_struct_node_reasoning_only_response_does_not_persist_empty_assistant_message():
    runtime = _make_runtime()
    llm = ReasoningOnlyLLM()
    node = LLMStructNode("plan_draft", SingleModelRouter(llm))
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.llm_messages == []
    assert result.reasoning == "hidden plan"
    assert result.output_text == ""


@pytest.mark.asyncio
async def test_llm_struct_node_preserves_done_chunk_reasoning_metadata_for_details_only_stream():
    runtime = _make_runtime()
    node = LLMStructNode(
        "plan_draft",
        SingleModelRouter(DetailsOnlyReasoningLLM(text='{"ok":true}', wire_format="anthropic_messages")),
    )
    ctx = NodeContext(
        window=ContextWindow(
            llm_messages=[llm_from_dict(message) for message in [{"role": "system", "content": "Return JSON."}]]
        ),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="plan_draft",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert len(result.llm_messages) == 1
    reasoning = result.llm_messages[0].reasoning
    assert reasoning is not None
    assert reasoning.details == [{"type": "reasoning_item", "text": "hidden detail"}]
    assert reasoning.metadata == {"wire_format": "anthropic_messages"}
    assert serialize_llm_message_to_openai_chat(result.llm_messages[0]) == {
        "role": "assistant",
        "content": '{"ok":true}',
    }


@pytest.mark.asyncio
async def test_llm_node_stream_interrupt_records_partial_message_instead_of_failing():
    runtime = _make_runtime()
    node = LLMNode("llm", SingleModelRouter(InterruptedStreamLLM()))
    events: list[tuple[EventKind, dict]] = []
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    result = await node.run(ctx)

    assert result.stop is True
    assert len(result.llm_messages) == 1
    assert result.llm_messages[0].role == "assistant"
    assert llm_text(result.llm_messages[0]) == f"partial\n\n{InterruptMessage.STREAM_INTERRUPTED.value}"
    assert result.message_metadata == {
        0: HistoryMetadata(
            interrupted=True,
            partial=True,
            reason="peer closed connection without sending complete message body",
            source="provider_stream",
        )
    }
    assert result.output_text == "partial"
    assert [payload for kind, payload in events if kind == EventKind.LLM_STREAM_INTERRUPTED] == [
        {
            "partial": True,
            "reason": "peer closed connection without sending complete message body",
            "message": InterruptMessage.STREAM_INTERRUPTED.value,
        }
    ]


@pytest.mark.asyncio
async def test_llm_node_raw_transport_error_after_delta_is_stream_interrupted():
    runtime = _make_runtime()
    node = LLMNode("llm", SingleModelRouter(RawTransportInterruptedStreamLLM()))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    result = await node.run(ctx)

    assert result.stop is True
    assert llm_text(result.llm_messages[0]) == f"partial\n\n{InterruptMessage.STREAM_INTERRUPTED.value}"
    assert result.message_metadata[0].source == "provider_stream"
    assert "record layer failure" in result.message_metadata[0].reason
    assert [kind for kind, _payload in events].count(EventKind.LLM_STREAM_INTERRUPTED) == 1


@pytest.mark.asyncio
async def test_llm_node_retries_retryable_setup_failure_before_delta(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    llm = RetryThenSuccessLLM(ssl.SSLError("record layer failure"))
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    result = await node.run(ctx)

    assert llm.calls == 2
    assert result.output_text == "ok"
    retry_events = [payload for kind, payload in events if kind == EventKind.LLM_RETRYING]
    assert retry_events == [
        {
            "attempt": 1,
            "max_retries": 5,
            "next_attempt": 2,
            "delay_seconds": 1.0,
            "error_type": "SSLError",
            "phase": "stream_setup_or_pre_delta",
        }
    ]


@pytest.mark.asyncio
async def test_llm_node_retries_pre_delta_transport_failure(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    llm = RetryThenSuccessLLM(httpx.RemoteProtocolError("server disconnected before model output"))
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    result = await node.run(ctx)

    assert llm.calls == 2
    assert result.output_text == "ok"
    assert [kind for kind, _payload in events].count(EventKind.LLM_RETRYING) == 1


@pytest.mark.asyncio
async def test_llm_node_retry_exhausted_reports_attempts(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    llm = AlwaysFailingLLM(ssl.SSLError("record layer failure"))
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    with pytest.raises(RuntimeError, match="failed after 6 attempts"):
        await node.run(ctx)

    assert llm.calls == 6
    assert [payload["attempt"] for kind, payload in events if kind == EventKind.LLM_RETRYING] == [1, 2, 3, 4, 5]


@pytest.mark.asyncio
async def test_llm_node_does_not_retry_non_retryable_status(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("austere.core.llm.retry.asyncio.sleep", no_sleep)
    runtime = _make_runtime()
    llm = AlwaysFailingLLM(StatusCodeError(401))
    node = LLMNode("llm", SingleModelRouter(llm))
    events: list[tuple[EventKind, dict]] = []
    ctx = await _llm_node_context(runtime, events)

    with pytest.raises(StatusCodeError):
        await node.run(ctx)

    assert llm.calls == 1
    assert [kind for kind, _payload in events if kind == EventKind.LLM_RETRYING] == []


@pytest.mark.asyncio
async def test_llm_node_preserves_stream_setup_failures_as_node_errors():
    runtime = _make_runtime()
    node = LLMNode("llm", SingleModelRouter(ConnectFailingLLM()))
    ctx = NodeContext(
        window=await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="step-1",
        node_id="llm",
        emit=lambda _kind, _payload: None,
    )

    with pytest.raises(RuntimeError, match="connect failed"):
        await node.run(ctx)


@pytest.mark.asyncio
async def test_interrupted_message_metadata_is_persisted():
    runtime = _make_runtime()
    llm = SlowStreamingLLM()
    runtime.model_router = SingleModelRouter(llm)
    runtime.begin_turn("start")
    graph = build_react_graph(runtime.model_router, runtime.executor)
    engine = GraphEngine(max_auto_steps=runtime.max_auto_steps)

    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "frontend stop signal"
    task = asyncio.create_task(engine.run(graph, runtime.run))
    await llm.started.wait()
    task.cancel()
    await task

    messages = [item for item in runtime.history.items(kind=HistoryItemKind.MESSAGE)]
    interrupted = messages[-1]

    assert interrupted.content.role == "assistant"
    assert interrupted.metadata.interrupted is True
    assert interrupted.metadata.partial is True
    assert interrupted.metadata.reason == "frontend stop signal"
    assert interrupted.metadata.canceled_by == "user"


@pytest.mark.asyncio
async def test_runtime_v2_uses_explicit_mcp_server_configs(monkeypatch):
    captured = {}
    explicit_configs = [
        MCPServerConfig(name="filesystem", transport="streamable-http", url="http://fs/mcp"),
        MCPServerConfig(name="bash", transport="streamable-http", url="http://bash/mcp"),
    ]

    async def fake_build_provider(configs):
        captured["configs"] = configs
        return LocalToolProvider()

    monkeypatch.setattr("austere.app.runtime.assembly.build_mcp_provider", fake_build_provider)
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_server_configs=explicit_configs,
    )
    await runtime.start(approval_callback=None)

    assert captured["configs"] is explicit_configs


@pytest.mark.asyncio
async def test_runtime_v2_defaults_to_first_party_tools_without_mcp(monkeypatch, tmp_path):
    async def fail_build_provider(configs):
        pytest.fail("MCP provider should only be built from explicit configs")

    monkeypatch.setattr("austere.app.runtime.assembly.build_mcp_provider", fail_build_provider)
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: object())

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        tool_mode="host",
        mcp_workspace=[str(tmp_path)],
    )
    await runtime.start(approval_callback=None)

    names = {definition.name for definition in runtime.provider.list()}
    exec_tool = "shell" if os.name == "nt" else "bash"
    assert {"web_search", "web_fetch", "read_file", "write_file", exec_tool} <= names
    assert not (ALL_BUILTIN_TOOL_NAMES & names)
    decision = runtime.executor.evaluate_policy(
        ToolInvocation(
            run_id=runtime.run.id,
            tool_name="web_fetch",
            arguments={"url": "https://example.com"},
            node_id="tools",
        )
    )
    assert decision.decision == PolicyDecision.REQUIRE_APPROVAL
    assert decision.rule_name == "manual_approval_for_risky_tools"


@pytest.mark.asyncio
async def test_runtime_v2_reuses_one_run_for_repl_session(monkeypatch):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
    )
    runtime.model_router = SingleModelRouter(FinalOnlyLLM())
    runtime.executor = ToolExecutor(LocalToolProvider())

    first = await run_react_v2(runtime, "first")
    artifact = Artifact(name="first.txt", content="content")
    first.artifacts.put(artifact)
    second = await run_react_v2(runtime, "second")

    assert first is second is runtime.run
    assert second.artifacts.get(artifact.id) is artifact
    assert [step.node_id for step in second.state.steps] == [
        "gate",
        "llm",
        "human",
        "human",
        "gate",
        "llm",
        "human",
    ]
    assert second.state.current_node == "human"
    assert is_awaiting_human(second.state) is True


def test_runtime_v2_saves_and_loads_run_snapshot(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "persist me"}))

    snapshot = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    loaded = restored.load_run(snapshot.run_id)

    assert loaded.run_id == snapshot.run_id
    assert restored.run.id == runtime.run.id
    assert llm_text(list(restored.history.items())[0].content) == "persist me"
    assert [item.run_id for item in restored.list_saved_runs()] == [snapshot.run_id]


def test_runtime_resource_resolver_tracks_loaded_run(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    assert runtime.tool_output_store is not None
    uri = "austere://tool-output/shared.txt"

    runtime.history.append_message(llm_from_dict({"role": "user", "content": "first"}))
    first = runtime.save_run()
    first_path = runtime.tool_output_store.output_dir(first.run_id) / "shared.txt"
    first_path.parent.mkdir(parents=True, exist_ok=True)
    first_path.write_text("first run\n", encoding="utf-8")

    runtime.clear_history()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "second"}))
    second = runtime.save_run()
    second_path = runtime.tool_output_store.output_dir(second.run_id) / "shared.txt"
    second_path.parent.mkdir(parents=True, exist_ok=True)
    second_path.write_text("second run\n", encoding="utf-8")

    runtime.load_run(first.run_id)
    assert runtime.resource_resolver.resolve(uri, ResourceCapability.READ_TEXT).path == first_path

    runtime.load_run(second.run_id)
    assert runtime.resource_resolver.resolve(uri, ResourceCapability.READ_TEXT).path == second_path


def test_runtime_resource_resolver_reports_memory_only_tool_outputs_unavailable():
    from austere.app.factory import InMemoryRunStore

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store=InMemoryRunStore(),
    )

    assert runtime.tool_output_store is None
    with pytest.raises(ResourceError, match="durable tool output resources are not available"):
        runtime.resource_resolver.resolve("austere://tool-output/x.txt", ResourceCapability.READ_TEXT)


@pytest.mark.asyncio
@pytest.mark.parametrize("restore_workspace", [False, True])
async def test_runtime_rollback_prunes_tool_outputs_after_checkpoint(tmp_path, restore_workspace):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        autosave=True,
        mcp_workspace=[str(workspace)],
    )
    assert runtime.tool_output_store is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "baseline"}))
    runtime.save_run()
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    kept = runtime.tool_output_store.write_text(
        run_id=runtime.run.id,
        invocation_id="before_checkpoint",
        text="kept output\n",
    )
    stale = runtime.tool_output_store.write_text(
        run_id=runtime.run.id,
        invocation_id="after_checkpoint",
        text="stale output\n",
    )
    missing = runtime.tool_output_store.write_text(
        run_id=runtime.run.id,
        invocation_id="missing_after_checkpoint",
        text="already gone\n",
    )
    missing.path.unlink()

    _record_finished_tool_output(runtime, "before_checkpoint", kept, created_at=checkpoint.created_at - 1)
    _record_finished_tool_output(runtime, "after_checkpoint", stale, created_at=checkpoint.created_at + 1)
    _record_finished_tool_output(runtime, "missing_after_checkpoint", missing, created_at=checkpoint.created_at + 2)
    _record_finished_tool_output_path(
        runtime,
        "invalid_after_checkpoint",
        str(tmp_path / "outside.txt"),
        created_at=checkpoint.created_at + 3,
    )

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=restore_workspace)

    assert result.applied is True
    assert kept.path.exists()
    assert not stale.path.exists()
    assert runtime.tool_journal.get("after_checkpoint") is None

    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            readonly_roots_provider=runtime._filesystem_readonly_roots,
            resource_resolver=runtime.resource_resolver,
        )
    )
    list_result = await provider.invoke("list_directory", {"path": "austere://tool-output/"})
    kept_read = await provider.invoke("read_file", {"file_path": kept.uri})
    stale_read = await provider.invoke("read_file", {"file_path": stale.uri})

    assert kept.path.name in list_result.text
    assert stale.path.name not in list_result.text
    assert "kept output" in kept_read.text
    assert "file not found" in stale_read.text


def _record_finished_tool_output(runtime: AgentRuntimeV2, invocation_id: str, stored, *, created_at: float) -> None:
    _record_finished_tool_output_path(
        runtime,
        invocation_id,
        str(stored.path),
        created_at=created_at,
        full_output_uri=stored.uri,
    )


def _record_finished_tool_output_path(
    runtime: AgentRuntimeV2,
    invocation_id: str,
    full_output_path: str,
    *,
    created_at: float,
    full_output_uri: str = "austere://tool-output/output.txt",
) -> None:
    runtime.tool_journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=runtime.run.id,
            step_id="step_1",
            node_id="tools",
            tool_call_id=invocation_id,
            batch_index=0,
            tool_name="bash",
            arguments={"command": "long output"},
            risk=RiskLevel.RUNS_CODE,
            provider="first_party",
            created_at=created_at,
            updated_at=created_at,
        )
    )
    runtime.tool_journal.record_finished(
        invocation_id,
        ToolResult(
            status="ok",
            text="truncated",
            output=ToolResultOutput(
                persisted=PersistedToolOutput(
                    path=full_output_path,
                    uri=full_output_uri,
                    chars=0,
                    sha256="",
                )
            ),
        ),
        continue_batch=True,
        continue_graph=True,
    )


def test_runtime_save_run_preserves_user_attachment_content(tmp_path):
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    runtime.begin_turn("describe", attachments=[image_path])
    snapshot = runtime.save_run()
    image_path.unlink()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    restored.load_run(snapshot.run_id)
    message = next(restored.history.items()).content
    resolved = resolve_artifact_images_for_llm([message], restored.run.artifacts)
    image_block = next(block for block in resolved[0].content if isinstance(block, ImageBlock))

    assert image_block.source == "base64"
    assert restored.run.artifacts.get(image_block.artifact_id).content == b"png bytes"


@pytest.mark.asyncio
async def test_context_builder_replays_historical_image_attachments(tmp_path):
    # Historical images stay in the projection: rewriting a past user message
    # would mutate the prompt prefix and break provider prompt caching.
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    runtime = _make_runtime()
    runtime.begin_turn("describe image", attachments=[image_path])
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "ok"}))
    runtime.begin_turn("no attachment this time")

    window = await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id)
    user_messages = [message for message in window.llm_messages if message.role == "user"]
    historical = next(message for message in user_messages if "describe image" in message.content[0].text)
    current = user_messages[-1]

    assert any(isinstance(block, ImageBlock) for block in historical.content)
    assert any(isinstance(block, TextBlock) and block.text.startswith("Attachments:\n") for block in historical.content)
    assert not any(isinstance(block, ImageBlock) for block in current.content)


def test_runtime_save_run_creates_manual_save_checkpoint(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "manual save"}))

    runtime.save_run()

    checkpoints = runtime.list_checkpoints()
    assert [checkpoint.kind for checkpoint in checkpoints] == ["manual_save"]
    assert checkpoints[0].summary == "manual save"


def test_runtime_incremental_checkpoint_summary_reads_llm_message(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        autosave=True,
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "incremental summary"}))

    checkpoint = runtime.create_run_checkpoint(kind="turn_start")

    assert checkpoint is not None
    assert checkpoint.summary == "incremental summary"


def test_runtime_v2_save_run_records_workspace_metadata(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=workspace,
    )

    snapshot = runtime.save_run()

    assert snapshot.graph.metadata.cwd == str(workspace.resolve())
    assert snapshot.graph.metadata.workspaces == (str(workspace.resolve()),)
    assert snapshot.graph.metadata.tool_mode == "host"


def test_runtime_v2_loads_latest_run_snapshot(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "older"}))
    older = runtime.save_run()

    runtime.clear_history()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "newer"}))
    newer = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == newer.run_id
    assert loaded.run_id != older.run_id
    assert llm_text(list(restored.history.items())[0].content) == "newer"


def test_runtime_v2_loads_latest_matching_current_workspace_before_global_latest(tmp_path):
    first_workspace = tmp_path / "first"
    second_workspace = tmp_path / "second"
    first_workspace.mkdir()
    second_workspace.mkdir()
    first = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=first_workspace,
    )
    first.history.append_message(llm_from_dict({"role": "user", "content": "first"}))
    first_saved = first.save_run()
    time.sleep(0.001)

    second = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=second_workspace,
    )
    second.history.append_message(llm_from_dict({"role": "user", "content": "second"}))
    second.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=first_workspace,
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == first_saved.run_id
    assert restored.latest_run_used_workspace_fallback is False
    assert llm_text(list(restored.history.items())[0].content) == "first"


def test_runtime_v2_loads_latest_matching_non_primary_workspace_before_global_latest(tmp_path):
    primary_workspace = tmp_path / "primary"
    shared_workspace = tmp_path / "shared"
    other_workspace = tmp_path / "other"
    primary_workspace.mkdir()
    shared_workspace.mkdir()
    other_workspace.mkdir()
    matching = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=primary_workspace,
        mcp_workspace=[str(primary_workspace), str(shared_workspace)],
    )
    matching.history.append_message(llm_from_dict({"role": "user", "content": "shared"}))
    matching_saved = matching.save_run()
    time.sleep(0.001)

    global_latest = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=other_workspace,
    )
    global_latest.history.append_message(llm_from_dict({"role": "user", "content": "other"}))
    global_latest.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=shared_workspace,
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == matching_saved.run_id
    assert restored.latest_run_used_workspace_fallback is False
    assert llm_text(list(restored.history.items())[0].content) == "shared"


def test_runtime_v2_load_latest_falls_back_to_global_latest_when_workspace_has_no_match(tmp_path):
    saved_workspace = tmp_path / "saved"
    other_workspace = tmp_path / "other"
    saved_workspace.mkdir()
    other_workspace.mkdir()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=saved_workspace,
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "global"}))
    saved = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=other_workspace,
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == saved.run_id
    assert restored.latest_run_used_workspace_fallback is True


@pytest.mark.asyncio
async def test_runtime_v2_autosaves_checkpoints(monkeypatch, tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        autosave=True,
        run_store_path=tmp_path / "runs",
    )
    runtime.model_router = SingleModelRouter(FinalOnlyLLM())
    runtime.executor = ToolExecutor(LocalToolProvider())

    await run_react_v2(runtime, "persist automatically")

    loaded = runtime.run_store.load(runtime.run.id)
    assert loaded.state["done"] is False
    assert loaded.state["current_node"] == "human"
    assert loaded.state["data"][HumanStateKey.AWAITING_HUMAN.value] is True


@pytest.mark.asyncio
async def test_runtime_v2_resumes_loaded_incomplete_run(monkeypatch, tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    runtime.model_router = SingleModelRouter(FinalOnlyLLM())
    runtime.executor = ToolExecutor(LocalToolProvider())
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "resume this"}))
    runtime.run.state.current_node = "llm"
    runtime.run.state.done = False
    saved = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    restored.model_router = SingleModelRouter(FinalOnlyLLM())
    restored.executor = ToolExecutor(LocalToolProvider())
    restored.load_run(saved.run_id)

    assert restored.can_resume() is True
    await resume_react_v2(restored)

    assert restored.run.state.done is False
    assert restored.run.state.current_node == "human"
    assert is_awaiting_human(restored.run.state) is True
    assert [step.node_id for step in restored.run.state.steps] == ["llm", "human"]


def _make_runtime() -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
    )
    runtime.executor = ToolExecutor(LocalToolProvider())
    return runtime


def test_begin_turn_synthesizes_denied_observation_with_cancel_reason():
    runtime = _make_runtime()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "build it"}))
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="bash", arguments='{"command": "cmake ."}'),
    ]
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = (
        "reached the max_auto_steps limit (30) before the tool ran"
    )

    runtime.begin_turn("try a smaller scope instead")

    items = list(runtime.history.items())
    tool_items = [item for item in items if item.kind == HistoryItemKind.TOOL_RESULT]
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.tool_call_id == "call_1"
    assert observation.tool_name == "bash"
    assert observation.arguments == {"command": "cmake ."}
    assert observation.result.status == "denied"
    assert "max_auto_steps limit (30)" in observation.result.text
    assert observation.result.termination is not None
    assert observation.result.termination.canceled_by == "runtime"

    # New user message must follow the synthetic tool result, so OpenAI-shaped
    # APIs see a legal assistant(tool_calls) -> tool -> user chain. The
    # interrupt reminder rides behind the user message.
    assert items[-2].content.role == "user"
    assert llm_text(items[-2].content) == "try a smaller scope instead"
    assert items[-1].metadata.runtime_reminder is True
    assert "max_auto_steps limit (30)" in llm_text(items[-1].content)
    # pending_tool_calls and cancel_reason are consumed.
    assert runtime.run.state.pending_tool_calls == []
    assert InterruptStateKey.CANCEL_REASON.value not in runtime.run.state.data
    # current_node is reset so the graph re-plans from the entry node.
    assert runtime.run.state.current_node is None


@pytest.mark.asyncio
async def test_begin_turn_clears_recovered_stop_after_batch_marker_before_new_task():
    runtime = _make_runtime()
    runtime.run.state.current_node = "tools"
    runtime.run.state.pending_tool_calls = [ToolCall(id="old_call", name="echo", arguments='{"command": "old"}')]
    runtime.run.state.data[RECOVERED_TOOL_STOP_AFTER_BATCH_KEY] = ["tools"]

    runtime.begin_turn("new unrelated task")

    assert RECOVERED_TOOL_STOP_AFTER_BATCH_KEY not in runtime.run.state.data
    provider = LocalToolProvider()
    provider.register(
        "echo",
        "Echo.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command: command,
    )
    runtime.executor = ToolExecutor(provider)
    runtime.run.state.current_node = "tools"
    runtime.run.state.pending_tool_calls = [ToolCall(id="new_call", name="echo", arguments='{"command": "new"}')]
    node = ToolNode("tools", runtime.executor)
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(runtime.history, node_id="tools", run_id=runtime.run.id),
        history=runtime.history,
        state=runtime.run.state,
        run_id=runtime.run.id,
        step_id="new_step",
        node_id="tools",
        emit=lambda _kind, _payload: None,
    )

    result = await node.run(ctx)

    assert result.stop is False
    assert [(observation.tool_call_id, observation.result.status) for observation in result.tool_observations] == [
        ("new_call", "ok")
    ]


def test_begin_turn_marks_human_input_ready_when_awaiting_human():
    runtime = _make_runtime()
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True

    runtime.begin_turn("continue")

    assert list(runtime.history.items())[-1].content.role == "user"
    assert llm_text(list(runtime.history.items())[-1].content) == "continue"
    assert runtime.run.state.done is False
    assert runtime.run.state.current_node == "human"
    assert runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] is True
    assert runtime.run.state.data[HumanStateKey.HUMAN_INPUT_READY.value] is True
    assert runtime.can_resume() is True


def test_begin_turn_falls_back_to_default_reason_when_unrecorded():
    runtime = _make_runtime()
    runtime.run.state.pending_tool_calls = [
        ToolCall(id="call_x", name="bash", arguments="not-json"),
    ]

    runtime.begin_turn("ok stop")

    tool_items = [item for item in runtime.history.items() if item.kind == HistoryItemKind.TOOL_RESULT]
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.result.status == "denied"
    assert "interrupted before execution" in observation.result.text
    # Invalid JSON arguments are preserved verbatim so the model still sees
    # what its previous plan tried to do.
    assert observation.arguments == {"_raw": "not-json"}


def test_begin_turn_consumes_cancel_reason_even_without_pending_calls():
    runtime = _make_runtime()
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "stale reason from earlier failure"

    runtime.begin_turn("fresh task")

    tool_items = [item for item in runtime.history.items() if item.kind == HistoryItemKind.TOOL_RESULT]
    assert tool_items == []
    # Stale cancel_reason is dropped so it can't leak into a future turn.
    assert InterruptStateKey.CANCEL_REASON.value not in runtime.run.state.data


class CalculatorLoopLLM:
    """Always emits a calculator tool_call so the gate->llm->tools->gate loop
    never pauses. With a tight max_auto_steps this trips RuntimeError after
    a few graph steps."""

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_loop")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="calculator")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"expression": "1+1"}')
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_run_react_v2_writes_cancel_reason_on_max_auto_steps(monkeypatch):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        max_auto_steps=4,
    )
    runtime.model_router = SingleModelRouter(CalculatorLoopLLM())
    runtime.executor = ToolExecutor(LocalToolProvider())

    with pytest.raises(RuntimeError, match="max_auto_steps"):
        await run_react_v2(runtime, "go")

    reason = runtime.run.state.data.get(InterruptStateKey.CANCEL_REASON.value)
    assert reason is not None
    assert "max_auto_steps limit (4)" in reason


@pytest.mark.asyncio
async def test_run_react_v2_autosaves_cancel_reason_on_max_auto_steps(monkeypatch, tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        max_auto_steps=4,
        autosave=True,
        run_store_path=tmp_path / "runs",
    )
    runtime.model_router = SingleModelRouter(CalculatorLoopLLM())
    runtime.executor = ToolExecutor(LocalToolProvider())

    with pytest.raises(RuntimeError, match="max_auto_steps"):
        await run_react_v2(runtime, "go")

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    restored.load_run(runtime.run.id)

    reason = restored.run.state.data.get(InterruptStateKey.CANCEL_REASON.value)
    assert reason is not None
    assert "max_auto_steps limit (4)" in reason
    assert "paused, stopped, or completed" in reason


def _runtime_for_sqlite_journal(tmp_path, store: SQLiteRunStore) -> AgentRuntimeV2:
    return AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
        run_store_path=tmp_path / "runs",
        run_store=store,
    )


def _save_pending_tool_run(store: SQLiteRunStore, run_id: str, *, call_id: str = "call_1") -> None:
    run = Run(id=run_id, history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id=call_id, name="bash", arguments='{"command": "touch x"}')]
    store.save(snapshot_run(run, graph_name="plannable_react"))


def test_runtime_load_marks_started_tool_invocation_unknown_and_clears_pending(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    _save_pending_tool_run(store, "run_unknown")
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_unknown:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_unknown",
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
    journal.record_started(invocation_id)

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_unknown")

    restored = runtime.tool_journal.get(invocation_id)
    assert restored.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH
    assert runtime.run.state.pending_tool_calls == []
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.tool_call_id == "call_1"
    assert observation.result.status == "error"
    assert "may have executed" in observation.result.text
    unknown_event = next(
        event for event in runtime.run.events if event.kind == EventKind.TOOL_INVOCATION_UNKNOWN
    )
    # The durable event carries only the minimal identifier (the command), so
    # recovery can name the affected target without persisting full arguments.
    assert unknown_event.payload.get("arguments") == {"command": "touch x"}


def test_unknown_event_arguments_keeps_only_minimal_identifier():
    from austere.app.runtime.recovery import _unknown_event_arguments

    # Write payloads are stripped to the target path — content never persisted.
    assert _unknown_event_arguments({"file_path": "a.py", "content": "x" * 10_000}) == {"file_path": "a.py"}
    assert _unknown_event_arguments(
        {"file_path": "a.py", "old_string": "y" * 10_000, "new_string": "z" * 10_000}
    ) == {"file_path": "a.py"}
    # Commands are normalized and truncated for display.
    assert _unknown_event_arguments({"command": "  make    test  "}) == {"command": "make test"}
    assert _unknown_event_arguments({"command": "a" * 200}) == {"command": "a" * 80}
    # Nothing identifying → empty payload, not an error.
    assert _unknown_event_arguments({"expression": "2+2"}) == {}


def test_runtime_load_uses_file_tool_invocation_journal_for_file_run_store(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_file_runtime", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id="call_1", name="bash", arguments='{"command": "touch x"}')]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(tmp_path / "runs")
    invocation_id = "run_file_runtime:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_file_runtime",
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
    journal.record_started(invocation_id)

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
        run_store_path=tmp_path / "runs",
        run_store=store,
    )
    runtime.load_run("run_file_runtime")

    assert isinstance(runtime.tool_journal, SQLiteToolInvocationJournal)
    assert runtime.run.state.pending_tool_calls == []
    restored = runtime.tool_journal.get(invocation_id)
    assert restored.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(tool_items) == 1
    assert tool_items[0].content.result.termination is not None
    assert tool_items[0].content.result.termination.kind == ToolTerminationKind.UNKNOWN_AFTER_CRASH


def test_runtime_load_recovers_completed_journal_result_missing_from_memory(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    _save_pending_tool_run(store, "run_completed")
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_completed:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_completed",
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
    journal.record_started(invocation_id)
    journal.record_finished(invocation_id, ToolResult(status="ok", text="created"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_completed")

    assert runtime.run.state.pending_tool_calls == []
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.result.status == "ok"
    assert observation.result.text == "created"
    assert tool_items[0].metadata.recovered_from_journal is True


def test_runtime_load_keeps_planned_unstarted_invocation_pending(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    _save_pending_tool_run(store, "run_planned")
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_planned:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_planned",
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

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_planned")

    assert [call.id for call in runtime.run.state.pending_tool_calls] == ["call_1"]
    assert list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)) == []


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


def test_runtime_load_replays_successful_batch_stop_for_remaining_pending_tools(tmp_path):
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
        ToolResult(status="ok", text="Entering plan mode"),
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
