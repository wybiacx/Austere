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
