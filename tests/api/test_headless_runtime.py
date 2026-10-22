from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import austere
from austere.api import AustereConfigurationError
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.core.llm import LLMFactory
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.policy import ApprovalMode
from tests.helpers.sdk_api import _FinalOnlyLLM, _write_settings
from tests.helpers.shell_sandbox import requires_sandbox


def _alias_settings(tmp_path) -> Path:
    return _write_settings(
        tmp_path,
        {
            "active": {"provider": "myds", "model": "pro"},
            "providers": {
                "myds": {
                    "type": "chat_completions",
                    "base_url": "https://my.test/v1",
                    "api_key_env": "MY_KEY",
                    "defaults": {"token_budget": 333_000, "compact_threshold": 0.7},
                    "models": {
                        "pro": {
                            "model_name": "my-model",
                            "params": {"temperature": 0.1},
                            "capabilities": {"vision": False, "context_window": 50_000},
                        }
                    },
                }
            },
        },
    )


def test_headless_runtime_maps_approval_mode(tmp_path):
    manual = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", approval="manual")
    )
    auto_edits = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", approval="auto_edits")
    )
    auto = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", approval="auto")
    )

    assert manual.policy.approval_mode == ApprovalMode.MANUAL
    assert auto_edits.policy.approval_mode == ApprovalMode.AUTO_EDITS
    assert auto.policy.approval_mode == ApprovalMode.AUTO


def test_headless_runtime_disables_plan_mode_tool_by_default(tmp_path):
    default = build_headless_runtime(HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory"))
    enabled = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", plan_mode_tool=True)
    )

    assert default.plan_mode_tool is False
    assert enabled.plan_mode_tool is True


def test_headless_runtime_uses_provider_specific_token_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    default_budget = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    )
    explicit_budget = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", token_budget=32_000)
    )

    assert default_budget.token_budget == 1_000_000
    assert explicit_budget.token_budget == 32_000


# Core validates the value matrix; this entry point owns exception translation.
@pytest.mark.asyncio
@pytest.mark.parametrize("value", [0])
async def test_client_rejects_invalid_compact_threshold_as_configuration_error(value):
    client = austere.Client(
        config=austere.ClientConfig(provider="deepseek", compact_threshold=value, read_settings=False)
    )
    with pytest.raises(AustereConfigurationError, match="compact_threshold"):
        await client.start()


def test_headless_runtime_threads_explicit_retry_delays(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    default_delays = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    )
    explicit_delays = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", retry_delays=[1, 2.5])
    )

    assert default_delays.retry_delays is None
    assert explicit_delays.retry_delays == (1.0, 2.5)


def test_headless_runtime_reads_settings_file(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_KEY", "secret")
    settings_path = _alias_settings(tmp_path)

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(workspace=tmp_path, run_store="memory", settings_file=settings_path)
    )

    # active provider/model alias, params, capabilities, and runtime overrides all
    # come from the file (the SDK no longer ignores setting.json).
    assert runtime.llm_config["provider"] == "chat_completions"
    assert runtime.llm_config["model_name"] == "my-model"
    assert runtime.llm_config["base_url"] == "https://my.test/v1"
    assert runtime.llm_config["api_key"] == "secret"
    assert runtime.llm_config["temperature"] == 0.1
    assert runtime.llm_config["capabilities"].context_window == 50_000
    assert runtime.token_budget == 333_000
    assert runtime.compact_threshold == 0.7


def test_headless_runtime_builds_when_safety_review_key_missing(monkeypatch, tmp_path):
    """配置了 safety_review 但审查模型的 key 缺失时,启动不受影响。

    key 解析被懒化进审查器工厂:会话照常构建,只有真正触发一次命令审查
    (manual/auto_edits 档)时才降级为 unavailable。
    """
    monkeypatch.setenv("MY_KEY", "secret")
    monkeypatch.delenv("MISSING_SAFETY_KEY", raising=False)
    settings_path = _write_settings(
        tmp_path,
        {
            "active": {"provider": "myds", "model": "pro"},
            "providers": {
                "myds": {
                    "type": "chat_completions",
                    "base_url": "https://my.test/v1",
                    "api_key_env": "MY_KEY",
                    "models": {"pro": {"model_name": "my-model"}},
                },
                "reviewer": {
                    "type": "chat_completions",
                    "base_url": "https://reviewer.test/v1",
                    "api_key_env": "MISSING_SAFETY_KEY",
                    "models": {"mini": {"model_name": "mini-model"}},
                },
            },
            "safety_review": {"provider": "reviewer", "model": "mini"},
        },
    )

    # 修复前:这里在启动阶段就抛 RuntimeError(env_missing),与审查是否被使用无关。
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(workspace=tmp_path, run_store="memory", settings_file=settings_path)
    )
    assert runtime.llm_config["api_key"] == "secret"


@pytest.mark.asyncio
async def test_safety_reviewer_degrades_unavailable_when_key_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_KEY", "secret")
    monkeypatch.delenv("MISSING_SAFETY_KEY", raising=False)
    settings_path = _write_settings(
        tmp_path,
        {
            "active": {"provider": "myds", "model": "pro"},
            "providers": {
                "myds": {
                    "type": "chat_completions",
                    "base_url": "https://my.test/v1",
                    "api_key_env": "MY_KEY",
                    "models": {"pro": {"model_name": "my-model"}},
                },
                "reviewer": {
                    "type": "chat_completions",
                    "base_url": "https://reviewer.test/v1",
                    "api_key_env": "MISSING_SAFETY_KEY",
                    "models": {"mini": {"model_name": "mini-model"}},
                },
            },
            "safety_review": {"provider": "reviewer", "model": "mini"},
        },
    )
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(workspace=tmp_path, run_store="memory", settings_file=settings_path)
    )

    reviewer = runtime.models.build_safety_reviewer(runtime.workspace.roots)
    result = await reviewer.review(
        ToolInvocation(
            tool_name="bash",
            arguments={"command": "git status", "explanation": "检查状态"},
            run_id="run-1",
            node_id="tools",
        )
    )

    # 原始的 env_missing 错误信息在降级结果中保留,面板可直接展示。
    assert result.unavailable is True
    assert "MISSING_SAFETY_KEY" in result.unavailable_reason


def test_headless_runtime_read_settings_false_ignores_file(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setenv("MY_KEY", "secret")
    settings_path = _alias_settings(tmp_path)

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(workspace=tmp_path, run_store="memory", settings_file=settings_path, read_settings=False)
    )

    # File ignored: falls back to the built-in deepseek default and unified 0.9.
    assert runtime.llm_config["provider"] == "deepseek"
    assert runtime.compact_threshold == 0.9


def test_headless_runtime_explicit_config_overrides_file(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_KEY", "secret")
    settings_path = _alias_settings(tmp_path)

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            workspace=tmp_path,
            run_store="memory",
            settings_file=settings_path,
            token_budget=12_345,
            compact_threshold=0.55,
            max_steps=7,
        )
    )

    assert runtime.token_budget == 12_345
    assert runtime.compact_threshold == 0.55
    assert runtime.max_auto_steps == 7


def test_headless_runtime_llm_options_override_file_params(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_KEY", "secret")
    settings_path = _alias_settings(tmp_path)

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            workspace=tmp_path,
            run_store="memory",
            settings_file=settings_path,
            llm_options={"temperature": 0.9},
        )
    )

    # llm_options stay the highest-priority generation override.
    assert runtime.llm_config["temperature"] == 0.9


def test_headless_runtime_can_disable_memory(tmp_path):
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", memory_enabled=False)
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert runtime.memory_enabled is False
    assert "Memory:" not in rendered


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_alias", "adapter_type", "env_name", "expected_budget"),
    [
        ("anthropic-main", "anthropic_messages", "ANTHROPIC_API_KEY", 1_000_000),
        ("openai-main", "openai_responses", "OPENAI_API_KEY", 200_000),
    ],
)
async def test_headless_runtime_starts_with_multimodal_provider_aliases(
    monkeypatch, tmp_path, provider_alias, adapter_type, env_name, expected_budget
):
    captured = {}
    monkeypatch.setenv(env_name, "test-key")
    settings_path = _write_settings(
        tmp_path,
        {
            "providers": {
                provider_alias: {
                    "type": adapter_type,
                    "api_key_env": env_name,
                    "models": {"m": {"model_name": "model"}},
                }
            }
        },
    )

    def fake_create_llm(**kwargs):
        captured.update(kwargs)
        return _FinalOnlyLLM()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(fake_create_llm))
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider=provider_alias,
            workspace=tmp_path,
            run_store="memory",
            settings_file=settings_path,
        )
    )

    await runtime.start(approval_callback=None)
    try:
        assert captured["provider"] == adapter_type
        assert runtime.token_budget == expected_budget
    finally:
        await runtime.close()


def test_headless_runtime_merges_llm_options(monkeypatch, tmp_path):
    captured = {}

    def fake_create_llm(**kwargs):
        captured.update(kwargs)
        return _FinalOnlyLLM()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(fake_create_llm))
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            llm_options={"reasoning_effort": "low", "temperature": 0.1},
        )
    )

    assert runtime.llm_config["reasoning_effort"] == "low"
    assert runtime.llm_config["temperature"] == 0.1


def test_headless_runtime_rejects_control_keys_in_llm_options(tmp_path):
    with pytest.raises(ValueError, match="llm_options cannot override api_key"):
        build_headless_runtime(
            HeadlessRuntimeConfig(
                provider="deepseek",
                workspace=tmp_path,
                run_store="memory",
                llm_options={"api_key": "not-allowed"},
            )
        )


def test_workspace_does_not_change_cwd_and_updates_metadata(tmp_path):
    cwd = Path.cwd()
    other = tmp_path / "other"
    other.mkdir()

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=[tmp_path, other], run_store="memory")
    )

    assert Path.cwd() == cwd
    assert runtime.instruction_cwd == tmp_path
    metadata = runtime.workspace.snapshot_metadata()
    assert metadata.workspaces == (str(tmp_path.resolve(strict=False)), str(other.resolve(strict=False)))


@pytest.mark.asyncio
async def test_missing_api_key_raises_configuration_error(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    with pytest.raises(AustereConfigurationError) as exc:
        await austere.ask(
            "hello", config=austere.ClientConfig(provider="deepseek", run_store="memory", read_settings=False)
        )

    assert "DEEPSEEK_API_KEY not found in environment" in str(exc.value)


def test_headless_runtime_threads_sandbox_writable(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            tool_mode="sandbox",
            sandbox_writable=[str(tmp_path / "extra")],
            read_settings=False,
        )
    )

    assert runtime.sandbox_writable == [str(tmp_path / "extra")]


def test_headless_runtime_drops_sandbox_writable_in_host_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            tool_mode="host",
            sandbox_writable=[str(tmp_path / "extra")],
            read_settings=False,
        )
    )

    assert runtime.sandbox_writable == []


@requires_sandbox
@pytest.mark.asyncio
async def test_sandboxed_runtime_hands_extra_writable_roots_to_reviewer(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _FinalOnlyLLM()))
    # POSIX-only 模块:仅在有沙箱后端时才会走到这里。
    from austere.core.tools.implementations.shell import posix as bash_server

    # pytest 的 tmp_path 位于 macOS 每用户临时目录(本身就是沙箱 scratch 区)下,
    # 会触发与本测试无关的父目录可写(TOCTOU)拒绝;沿用既有做法把 scratch 区指向别处。
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(bash_server, "_sandbox_scratch_areas", lambda: (str(scratch),))
    workspace = tmp_path / "ws"
    extra = tmp_path / "extra"
    workspace.mkdir()
    extra.mkdir()
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=workspace,
            run_store="memory",
            tool_mode="sandbox",
            sandbox_writable=[str(extra)],
            read_settings=False,
        )
    )

    await runtime.start(approval_callback=None)
    try:
        # 审查模型看到的是沙箱实际放行的 realpath 拼写。
        assert runtime.models.safety_reviewer.extra_writable_roots == (os.path.realpath(extra),)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_unsandboxed_runtime_never_hands_extra_writable_roots_to_reviewer(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _FinalOnlyLLM()))
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", read_settings=False)
    )
    # 即便 options 里残留了可写目录，未受沙箱约束的执行也不能让审查模型以为它们可写。
    runtime.options.sandbox_writable = [str(tmp_path)]

    await runtime.start(approval_callback=None)
    try:
        assert runtime.models.safety_reviewer.extra_writable_roots == ()
    finally:
        await runtime.close()


def test_headless_runtime_sandbox_writable_follows_settings_file(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    settings_path = tmp_path / "setting.json"
    settings_path.write_text(
        json.dumps({"sandbox": {"writable": ["/from/file"]}}),
        encoding="utf-8",
    )

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            tool_mode="sandbox",
            settings_file=settings_path,
        )
    )

    assert runtime.sandbox_writable == ["/from/file"]


def test_headless_runtime_builds_custom_profile_from_system_prompt(tmp_path):
    from austere.core.prompts.model import PromptProfile

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            system_prompt="You are a careful technical writer.",
        )
    )

    assert isinstance(runtime.prompt_profile, PromptProfile)
    assert runtime.prompt_profile.name == "custom"
    assert runtime.prompt_profile.layers[1].content == "You are a careful technical writer."
    assert runtime.prompt_profile.layers[1].source == "HeadlessRuntimeConfig.system_prompt"


def test_headless_runtime_rejects_system_prompt_with_explorer(tmp_path):
    with pytest.raises(ValueError, match="explorer"):
        build_headless_runtime(
            HeadlessRuntimeConfig(
                provider="deepseek",
                workspace=tmp_path,
                run_store="memory",
                prompt_profile="explorer",
                system_prompt="You are a careful technical writer.",
            )
        )


def test_headless_runtime_rejects_empty_system_prompt(tmp_path):
    with pytest.raises(ValueError, match="empty"):
        build_headless_runtime(
            HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", system_prompt="  \n")
        )


@pytest.mark.parametrize("preset", ["writer", "intelligence"])
def test_headless_runtime_prompts_active_applies_and_system_prompt_wins(monkeypatch, tmp_path, preset):
    from austere.core.prompts.model import PromptProfile

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    prompt_file = tmp_path / "writer.md"
    prompt_file.write_text("Persona from settings file.", encoding="utf-8")
    settings_path = _write_settings(
        tmp_path,
        {"prompts": {"active": preset, "presets": {"writer": str(prompt_file)}}},
    )

    from_file = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", settings_file=settings_path)
    )
    explicit = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            settings_file=settings_path,
            system_prompt="Explicit persona wins.",
        )
    )
    ignored = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", read_settings=False)
    )

    assert isinstance(from_file.prompt_profile, PromptProfile)
    assert from_file.prompt_profile.name == preset
    if preset == "writer":
        assert from_file.prompt_profile.layers[1].content == "Persona from settings file."
    assert explicit.prompt_profile.layers[1].content == "Explicit persona wins."
    assert ignored.prompt_profile == "react"
