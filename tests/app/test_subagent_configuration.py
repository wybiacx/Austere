from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from austere.app import subagent
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.app.model_selection import ModelSelection
from austere.app.settings_file import load_settings
from austere.core.context.compaction import compact_trigger_tokens
from austere.core.context.window import ContextWindow
from austere.core.llm import StreamChunk
from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.implementations.subagent import SubagentRequest
from tests.helpers.runtime_reminder_tools import _observation

_REQUEST = SubagentRequest(task="report briefly", expected_output="one sentence")


def _settings_data(*, fixed=False):
    return {
        "active": {"provider": "test", "model": "main"},
        "providers": {
            "test": {
                "type": "chat_completions",
                "base_url": "https://example.invalid/v1",
                "api_key_env": "TEST_SUBAGENT_KEY",
                "defaults": {"max_steps": 30, "retry_delays": [0.1]},
                "models": {
                    "main": {
                        "model_name": "main-model",
                        "token_budget": 250_000,
                        "compact_threshold": 0.75,
                        "capabilities": {"context_window": 200_000},
                    },
                    "small": {
                        "model_name": "small-model",
                        "token_budget": 180_000,
                        "compact_threshold": 0.6,
                        "capabilities": {"context_window": 120_000},
                    },
                },
            }
        },
        "subagent": {"timeout_seconds": 900, **({"provider": "test", "model": "small"} if fixed else {})},
    }


def _write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def _parent(tmp_path, path, **overrides):
    return build_headless_runtime(
        HeadlessRuntimeConfig(
            settings_file=path,
            workspace=tmp_path,
            run_store="memory",
            memory_enabled=False,
            skills_enabled=False,
            **overrides,
        )
    )


@pytest.fixture
def observed_spawns(monkeypatch, tmp_path):
    monkeypatch.setattr("austere.app.settings_file.DEFAULT_SETTINGS_PATH", tmp_path / "default-setting.json")
    monkeypatch.setenv("TEST_SUBAGENT_KEY", "test-only")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")

    async def generate(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="configuration checked")
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 100, "completion_tokens": 5})

    # Keep real factory/adapter capability merging and runtime.start(); replace only generation.
    monkeypatch.setattr(ChatCompletionsCompatibleLLM, "generate_stream", generate)
    observed = []
    build_reminders = subagent.build_subagent_budget_reminder_provider

    def capture(runtime, *, started, timeout_seconds):
        reminders = build_reminders(runtime, started=started, timeout_seconds=timeout_seconds)
        observed.append(
            SimpleNamespace(
                runtime=runtime,
                window=runtime.models.llm.capabilities.context_window,
                timeout=timeout_seconds,
                reminders=reminders,
            )
        )
        return reminders

    monkeypatch.setattr(subagent, "build_subagent_budget_reminder_provider", capture)
    return observed


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["edit", "delete", "corrupt"])
@pytest.mark.parametrize("default_path", [False, True])
async def test_spawn_uses_session_snapshot_after_file_changes(tmp_path, observed_spawns, change, default_path):
    path = tmp_path / ("default-setting.json" if default_path else "settings.json")
    config_path = None if default_path else path
    data = _settings_data()
    _write(path, data)
    parent = _parent(tmp_path, config_path)
    try:
        if change == "edit":
            model = data["providers"]["test"]["models"]["main"]
            model.update(model_name="changed-main", token_budget=140_000, compact_threshold=0.6)
            model["capabilities"]["context_window"] = 100_000
            data["providers"]["test"]["defaults"]["max_steps"] = 19
            data["subagent"] = {"provider": "test", "model": "small", "timeout_seconds": 45}
            _write(path, data)
        elif change == "delete":
            path.unlink()
        else:
            path.write_text("{broken", encoding="utf-8")

        assert (await parent.subagent_executor(_REQUEST)).status == "completed"
        spawn = observed_spawns[-1]
        assert spawn.runtime.llm_config["model_name"] == "main-model"
        assert spawn.window == 200_000
        assert spawn.runtime.token_budget == 200_000
        assert spawn.runtime.compact_threshold == 0.75
        assert spawn.runtime.max_auto_steps == 30
        assert spawn.timeout == 900

        if change == "edit":
            fresh = _parent(tmp_path, config_path)
            try:
                assert (await fresh.subagent_executor(_REQUEST)).status == "completed"
                assert observed_spawns[-1].runtime.llm_config["model_name"] == "small-model"
                assert observed_spawns[-1].runtime.token_budget == 120_000
                assert observed_spawns[-1].timeout == 45
            finally:
                await fresh.close()
    finally:
        await parent.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("read_settings", [False, True])
async def test_missing_or_disabled_settings_never_loads_later_file(
    tmp_path, monkeypatch, observed_spawns, read_settings
):
    path = tmp_path / "default-setting.json"
    if not read_settings:
        _write(path, _settings_data(fixed=True))
    parent = _parent(tmp_path, None, read_settings=read_settings)
    _write(path, _settings_data(fixed=True))

    def unexpected_load(*args, **kwargs):
        pytest.fail("spawn must not load settings, including when its snapshot is None")

    monkeypatch.setattr("austere.app.factory.load_settings", unexpected_load)
    try:
        assert (await parent.subagent_executor(_REQUEST)).status == "completed"
        spawn = observed_spawns[-1]
        assert spawn.runtime.llm_config["provider"] == "deepseek"
        assert spawn.runtime.token_budget == 1_000_000
        assert spawn.timeout == subagent.DEFAULT_SUBAGENT_TIMEOUT_SECONDS
    finally:
        await parent.close()


@pytest.mark.asyncio
async def test_executor_snapshot_isolated_from_nested_mutation(tmp_path, observed_spawns):
    path = tmp_path / "settings.json"
    _write(path, _settings_data())
    settings = load_settings(path)
    execute = subagent.build_subagent_spawn_executor(
        settings=settings, parent_provider="test", parent_model="main", workspaces=[str(tmp_path)]
    )
    settings.providers["test"].models["main"].capabilities["context_window"] = 90_000
    settings.providers["test"].defaults["max_steps"] = 9
    assert (await execute(_REQUEST)).status == "completed"
    assert observed_spawns[-1].window == 200_000
    assert observed_spawns[-1].runtime.max_auto_steps == 30


@pytest.mark.asyncio
async def test_snapshot_keeps_subagent_key_resolution_lazy(tmp_path, monkeypatch, observed_spawns):
    from copy import deepcopy

    path = tmp_path / "settings.json"
    data = _settings_data()
    data["providers"]["private"] = deepcopy(data["providers"]["test"])
    data["providers"]["private"]["api_key_env"] = "TEST_PRIVATE_SUBAGENT_KEY"
    data["subagent"] = {"provider": "private", "model": "small"}
    monkeypatch.delenv("TEST_PRIVATE_SUBAGENT_KEY", raising=False)
    _write(path, data)
    parent = _parent(tmp_path, path)
    try:
        with pytest.raises(RuntimeError, match="TEST_PRIVATE_SUBAGENT_KEY"):
            await parent.subagent_executor(_REQUEST)
        assert observed_spawns == []
        monkeypatch.setenv("TEST_PRIVATE_SUBAGENT_KEY", "test-only")
        assert (await parent.subagent_executor(_REQUEST)).status == "completed"
        assert observed_spawns[-1].runtime.llm_config["model_name"] == "small-model"
    finally:
        await parent.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fixed", [False, True])
async def test_headless_explicit_knobs_stay_on_parent(tmp_path, observed_spawns, fixed):
    path = tmp_path / "settings.json"
    _write(path, _settings_data(fixed=fixed))
    parent = _parent(tmp_path, path, token_budget=80_000, compact_threshold=0.5, max_steps=9, retry_delays=[0.2])
    try:
        await parent.start(approval_callback=None)
        assert (parent.token_budget, parent.compact_threshold, parent.max_auto_steps) == (80_000, 0.5, 9)
        assert parent.retry_delays == (0.2,)
        assert (await parent.subagent_executor(_REQUEST)).status == "completed"
        child = observed_spawns[-1].runtime
        assert child.token_budget == (120_000 if fixed else 200_000)
        assert child.compact_threshold == (0.6 if fixed else 0.75)
        assert child.max_auto_steps == 30
        assert child.retry_delays == (0.1,)
    finally:
        await parent.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fixed", [False, True])
async def test_selection_switch_resolves_child_budget_from_snapshot(tmp_path, observed_spawns, fixed):
    path = tmp_path / "settings.json"
    _write(path, _settings_data(fixed=fixed))
    settings = load_settings(path)
    selection = ModelSelection(settings=settings, provider="test", model="main", token_budget=80_000)
    execute = subagent.build_subagent_spawn_executor(
        settings=settings,
        parent_provider="test",
        parent_model="main",
        parent_selection=selection.parent_selection,
        workspaces=[str(tmp_path)],
    )
    assert (await execute(_REQUEST)).status == "completed"
    first = observed_spawns[-1]
    small = next(choice for choice in selection.candidates() if choice.model == "small")
    selection.commit(selection.resolve(small))
    path.unlink()
    assert (await execute(_REQUEST)).status == "completed"
    assert observed_spawns[-1].runtime.llm_config["model_name"] == "small-model"
    assert observed_spawns[-1].runtime.token_budget == 120_000
    assert first.runtime.token_budget == (120_000 if fixed else 200_000)


@pytest.mark.asyncio
async def test_child_context_pressure_uses_own_capped_window(tmp_path, observed_spawns):
    path = tmp_path / "settings.json"
    _write(path, _settings_data(fixed=True))
    parent = _parent(tmp_path, path, token_budget=80_000, compact_threshold=0.5)
    try:
        assert (await parent.subagent_executor(_REQUEST)).status == "completed"
        spawn = observed_spawns[-1]
        child = spawn.runtime
        assert spawn.window == child.token_budget == 120_000
        assert compact_trigger_tokens(child.token_budget, child.compact_threshold) == 72_000
        builder, _ = child.build_context_builders()
        assert builder.token_budget == 120_000
        child.run.state.steps.append(
            Step(
                id="pressure",
                node_id="llm",
                inputs=ContextWindow(estimated_tokens=40_000),
                output=StepOutput(),
                usage=Usage(),
            )
        )
        assert spawn.reminders(_observation()) == ()
        child.run.state.steps[-1].inputs.estimated_tokens = 58_000
        assert [reminder.name for reminder in spawn.reminders(_observation())] == ["subagent_budget_wind_down"]
    finally:
        await parent.close()


@pytest.mark.asyncio
async def test_child_runtime_follows_the_parent_skill_roots(tmp_path, observed_spawns):
    path = tmp_path / "settings.json"
    _write(path, _settings_data())
    execute = subagent.build_subagent_spawn_executor(
        settings=load_settings(path),
        parent_provider="test",
        parent_model="main",
        workspaces=[str(tmp_path)],
        skill_roots=[tmp_path / "app-skills"],
    )
    assert (await execute(_REQUEST)).status == "completed"
    child = observed_spawns[-1].runtime
    assert child.workspace.skills_root_paths() == ((tmp_path / "app-skills").resolve(),)
    assert str(Path.home() / ".austere" / "skills") not in child.workspace.readonly_roots()
