from __future__ import annotations

import inspect
import os

import pytest

from austere.app.cli import _load_env_file, build_parser, main
from austere.app.config import resolve_config
from austere.core.llm.local_llm import LocalLLM


def test_austere_module_entrypoint_exports_cli_main():
    from austere.__main__ import main as module_main

    assert module_main is main


def test_austere_cli_resume_defaults_to_latest():
    args = build_parser().parse_args(["--resume"])

    assert args.resume == "latest"


def test_austere_cli_resume_accepts_run_id():
    args = build_parser().parse_args(["--resume", "run-123"])

    assert args.resume == "run-123"


def test_austere_cli_accepts_mcp_config_path():
    args = build_parser().parse_args(["--mcp-config", "mcp.servers.json"])

    assert args.mcp_config == "mcp.servers.json"


def test_austere_cli_defaults_to_builtin_host_tools():
    args = build_parser().parse_args([])

    assert args.tool_mode == "host"
    assert not hasattr(args, "no_mcp")


def test_austere_cli_accepts_legacy_tool_aliases():
    args = build_parser().parse_args(["--mcp-mode", "sandbox", "--mcp-workspace", "/tmp/work"])

    assert args.tool_mode == "sandbox"
    assert args.workspace == "/tmp/work"


def test_austere_cli_loads_dotenv_over_system_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "system-value")
    (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=dotenv-value\n", encoding="utf-8")

    _load_env_file()

    assert os.environ["DEEPSEEK_API_KEY"] == "dotenv-value"


def test_austere_cli_rejects_removed_docker_mcp_flag():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--docker-mcp"])


def test_austere_cli_rejects_removed_no_mcp_flag():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--no-mcp"])


def test_austere_cli_accepts_trust_with_mcp_config():
    args = build_parser().parse_args(["--trust", "--mcp-config", "mcp.servers.json"])

    assert args.trust is True
    assert args.mcp_config == "mcp.servers.json"


def test_local_provider_uses_local_base_url_env(monkeypatch):
    monkeypatch.setenv("LOCAL_BASE_URL", "http://localhost:9999/v1")

    config = resolve_config("local", "local-model")

    assert config["base_url"] == "http://localhost:9999/v1"


def test_local_provider_defaults_to_loopback_base_url(monkeypatch):
    monkeypatch.delenv("LOCAL_BASE_URL", raising=False)

    config = resolve_config("local", "local-model")

    assert config["base_url"] == "http://127.0.0.1:8000/v1"


def test_local_llm_does_not_define_base_url_default():
    parameter = inspect.signature(LocalLLM).parameters["base_url"]

    assert parameter.default is inspect.Signature.empty


@pytest.fixture
def deepseek_env(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.delenv("DEEPSEEK_THINKING_TYPE", raising=False)
    monkeypatch.delenv("DEEPSEEK_REASONING_EFFORT", raising=False)


@pytest.fixture
def openrouter_env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("OPENROUTER_REASONING_EFFORT", raising=False)


def test_deepseek_default_has_no_reasoning_overrides(deepseek_env):
    config = resolve_config("deepseek", None)

    assert "extra_body" not in config
    assert "reasoning_effort" not in config


def test_deepseek_thinking_type_disabled_sets_extra_body(deepseek_env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_THINKING_TYPE", " disabled ")

    config = resolve_config("deepseek", None)

    assert config["extra_body"] == {"thinking": {"type": "disabled"}}


def test_deepseek_reasoning_effort_mapping(deepseek_env, monkeypatch):
    cases = {
        "low": "high",
        "medium": "high",
        "high": "high",
        "max": "max",
        "xhigh": "max",
    }
    for raw, expected in cases.items():
        monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", raw)
        config = resolve_config("deepseek", None)
        assert config["reasoning_effort"] == expected


def test_deepseek_invalid_reasoning_envs_are_ignored(deepseek_env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_THINKING_TYPE", "maybe")
    monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", "turbo")

    config = resolve_config("deepseek", None)

    assert "extra_body" not in config
    assert "reasoning_effort" not in config


def test_openrouter_default_keeps_reasoning_enabled(openrouter_env):
    config = resolve_config("openrouter", None)

    assert config["extra_body"] == {"reasoning": {"enabled": True}}


@pytest.mark.parametrize(
    "effort",
    ["none", "minimal", "low", "medium", "high", "xhigh"],
)
def test_openrouter_reasoning_effort_sets_extra_body(openrouter_env, monkeypatch, effort):
    monkeypatch.setenv("OPENROUTER_REASONING_EFFORT", f" {effort.upper()} ")

    config = resolve_config("openrouter", None)

    assert config["extra_body"] == {"reasoning": {"effort": effort}}


def test_openrouter_invalid_reasoning_effort_keeps_default(openrouter_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_REASONING_EFFORT", "turbo")

    config = resolve_config("openrouter", None)

    assert config["extra_body"] == {"reasoning": {"enabled": True}}
