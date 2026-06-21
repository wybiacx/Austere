from __future__ import annotations

import inspect
import os

import pytest

from austere.app.cli import _get_version, _load_env_file, _resume_command_base, _run_store, build_parser, main
from austere.app.config import resolve_config, resolve_model_name, resolve_reasoning_display, resolve_token_budget
from austere.core.llm.local_llm import LocalLLM
from austere.core.persistence import SQLiteRunStore


def test_austere_module_entrypoint_exports_cli_main():
    from austere.__main__ import main as module_main

    assert module_main is main


def test_austere_cli_resume_defaults_to_latest():
    args = build_parser().parse_args(["--resume"])

    assert args.resume == "latest"


def test_austere_cli_resume_accepts_run_id():
    args = build_parser().parse_args(["--resume", "run-123"])

    assert args.resume == "run-123"


def test_austere_cli_run_store_defaults_to_sqlite(tmp_path):
    args = build_parser().parse_args(["--run-store-path", str(tmp_path / "runs")])

    store = _run_store(args)

    assert args.run_store == "sqlite"
    assert isinstance(store, SQLiteRunStore)
    assert store.db_path == tmp_path / "runs" / "runs.sqlite3"
    assert _resume_command_base(args) == ("austere", "--run-store-path", str(tmp_path / "runs"))


def test_austere_cli_default_resume_command_uses_implicit_sqlite_backend():
    args = build_parser().parse_args([])

    assert _resume_command_base(args) == ("austere",)


def test_austere_cli_accepts_sqlite_run_store(tmp_path):
    args = build_parser().parse_args(["--run-store", "sqlite", "--run-store-path", str(tmp_path / "runs")])

    store = _run_store(args)

    assert isinstance(store, SQLiteRunStore)
    assert store.db_path == tmp_path / "runs" / "runs.sqlite3"
    assert _resume_command_base(args) == (
        "austere",
        "--run-store-path",
        str(tmp_path / "runs"),
    )


def test_austere_cli_accepts_mcp_config_path():
    args = build_parser().parse_args(["--mcp-config", "mcp.servers.json"])

    assert args.mcp_config == "mcp.servers.json"


def test_austere_cli_defaults_to_builtin_host_tools():
    args = build_parser().parse_args([])

    assert args.tool_mode == "host"
    assert not hasattr(args, "no_mcp")
    assert args.no_memory is False


def test_austere_cli_accepts_no_memory_and_preserves_resume_command():
    args = build_parser().parse_args(["--no-memory"])

    assert args.no_memory is True
    assert _resume_command_base(args) == ("austere", "--no-memory")


def test_austere_cli_defaults_compact_threshold_to_ninety_percent():
    args = build_parser().parse_args([])

    assert args.compact_threshold == 0.9


def test_austere_cli_max_steps_is_optional_debug_cap():
    defaults = build_parser().parse_args([])
    capped = build_parser().parse_args(["--max-steps", "250"])

    assert defaults.max_steps is None
    assert capped.max_steps == 250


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


def test_austere_cli_model_default_is_provider_specific():
    args = build_parser().parse_args(["--provider", "openrouter"])

    assert args.model is None
    assert resolve_model_name(args.provider, args.model) == "openai/gpt-5.4-mini"


def test_austere_cli_token_budget_default_is_provider_specific():
    deepseek = build_parser().parse_args(["--provider", "deepseek"])
    openrouter = build_parser().parse_args(["--provider", "openrouter"])

    assert deepseek.token_budget is None
    assert openrouter.token_budget is None
    assert resolve_token_budget(deepseek.provider, deepseek.token_budget) == 1_000_000
    assert resolve_token_budget(openrouter.provider, openrouter.token_budget) == 200_000


def test_austere_cli_token_budget_explicit_value_wins():
    args = build_parser().parse_args(["--provider", "deepseek", "--token-budget", "32000"])

    assert resolve_token_budget(args.provider, args.token_budget) == 32_000


def test_provider_specific_default_models():
    assert resolve_model_name("deepseek", None) == "deepseek-v4-pro"
    assert resolve_model_name("openrouter", None) == "openai/gpt-5.4-mini"
    assert resolve_model_name("local", None) == "Qwen3.6-27B"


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


@pytest.fixture
def openai_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_REASONING_EFFORT", raising=False)


@pytest.fixture
def anthropic_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_EFFORT", raising=False)
    monkeypatch.delenv("ANTHROPIC_THINKING_TYPE", raising=False)


def test_deepseek_default_enables_thinking_with_high_effort(deepseek_env):
    config = resolve_config("deepseek", None)

    assert config["extra_body"] == {"thinking": {"type": "enabled"}}
    assert config["reasoning_effort"] == "high"
    assert resolve_reasoning_display(config) == "high"


def test_deepseek_thinking_type_disabled_sets_extra_body(deepseek_env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_THINKING_TYPE", " disabled ")

    config = resolve_config("deepseek", None)

    assert config["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in config
    assert resolve_reasoning_display(config) == "none"


def test_deepseek_disabled_omits_reasoning_effort_even_when_env_is_set(deepseek_env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_THINKING_TYPE", "disabled")
    monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", "max")

    config = resolve_config("deepseek", None)

    assert config["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in config
    assert resolve_reasoning_display(config) == "none"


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
        assert resolve_reasoning_display(config) == expected


def test_deepseek_invalid_reasoning_envs_fall_back_to_defaults(deepseek_env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_THINKING_TYPE", "maybe")
    monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", "turbo")

    config = resolve_config("deepseek", None)

    assert config["extra_body"] == {"thinking": {"type": "enabled"}}
    assert config["reasoning_effort"] == "high"
    assert resolve_reasoning_display(config) == "high"


def test_openrouter_default_uses_medium_reasoning_effort(openrouter_env):
    config = resolve_config("openrouter", None)

    assert config["extra_body"] == {"reasoning": {"effort": "medium"}}
    assert resolve_reasoning_display(config) == "medium"


@pytest.mark.parametrize(
    "effort",
    ["none", "minimal", "low", "medium", "high", "xhigh"],
)
def test_openrouter_reasoning_effort_sets_extra_body(openrouter_env, monkeypatch, effort):
    monkeypatch.setenv("OPENROUTER_REASONING_EFFORT", f" {effort.upper()} ")

    config = resolve_config("openrouter", None)

    assert config["extra_body"] == {"reasoning": {"effort": effort}}
    assert resolve_reasoning_display(config) == effort


def test_openrouter_invalid_reasoning_effort_keeps_default(openrouter_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_REASONING_EFFORT", "turbo")

    config = resolve_config("openrouter", None)

    assert config["extra_body"] == {"reasoning": {"effort": "medium"}}
    assert resolve_reasoning_display(config) == "medium"


@pytest.mark.parametrize(
    "effort",
    ["none", "minimal", "low", "medium", "high", "xhigh"],
)
def test_openai_reasoning_effort_sets_responses_option(openai_env, monkeypatch, effort):
    monkeypatch.setenv("OPENAI_REASONING_EFFORT", f" {effort.upper()} ")

    config = resolve_config("openai", None)

    assert config["reasoning_effort"] == effort
    assert resolve_reasoning_display(config) == effort


def test_openai_invalid_reasoning_effort_is_omitted(openai_env, monkeypatch):
    monkeypatch.setenv("OPENAI_REASONING_EFFORT", "turbo")

    config = resolve_config("openai", None)

    assert "reasoning_effort" not in config
    assert resolve_reasoning_display(config) == "default"


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_anthropic_effort_sets_output_config(anthropic_env, monkeypatch, effort):
    monkeypatch.setenv("ANTHROPIC_EFFORT", f" {effort.upper()} ")

    config = resolve_config("anthropic", None)

    assert config["output_config"] == {"effort": effort}
    assert resolve_reasoning_display(config) == effort


def test_anthropic_thinking_type_supports_adaptive_without_budget_tokens(anthropic_env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_THINKING_TYPE", " adaptive ")

    config = resolve_config("anthropic", None)

    assert config["thinking"] == {"type": "adaptive"}
    assert "budget_tokens" not in config["thinking"]
    assert resolve_reasoning_display(config) == "default"


def test_anthropic_effort_display_wins_over_adaptive_thinking(anthropic_env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_EFFORT", "high")
    monkeypatch.setenv("ANTHROPIC_THINKING_TYPE", "adaptive")

    config = resolve_config("anthropic", None)

    assert config["output_config"] == {"effort": "high"}
    assert config["thinking"] == {"type": "adaptive"}
    assert resolve_reasoning_display(config) == "high"


def test_anthropic_disabled_thinking_displays_none(anthropic_env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_THINKING_TYPE", "disabled")

    config = resolve_config("anthropic", None)

    assert config["thinking"] == {"type": "disabled"}
    assert resolve_reasoning_display(config) == "none"


def test_anthropic_invalid_reasoning_envs_are_omitted(anthropic_env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_EFFORT", "turbo")
    monkeypatch.setenv("ANTHROPIC_THINKING_TYPE", "enabled")

    config = resolve_config("anthropic", None)

    assert "output_config" not in config
    assert "thinking" not in config
    assert resolve_reasoning_display(config) == "default"


class TestVersionFlag:
    """Tests for --version."""

    def test_version_flag_exits_cleanly(self):
        """--version should trigger SystemExit(0) via argparse action='version'."""
        parser = build_parser()
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(["--version"])
        assert exc_info.value.code == 0

    def test_version_in_help_output(self):
        """--help should mention --version."""
        parser = build_parser()
        help_text = parser.format_help()
        assert "--version" in help_text

    def test_get_version_returns_string(self):
        """_get_version should return a non-empty string."""
        ver = _get_version()
        assert isinstance(ver, str)
        assert len(ver) > 0
