from __future__ import annotations

import pytest

from austere.app.config import ROLE_PROMPT
from austere.app.runners import resume_react_v2, run_react_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter
from austere.core.persistence import (
    snapshot_run,
)
from austere.core.prompts.catalog import AUSTERE_IDENTITY_PROMPT, REACT_IDENTITY_PROMPT, REACT_TURN_ENDING_PROMPT
from austere.core.runtime.run import Run
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.runtime import FinalOnlyLLM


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
    assert AUSTERE_IDENTITY_PROMPT in system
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
