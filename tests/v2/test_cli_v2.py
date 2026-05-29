from __future__ import annotations

import pytest

from app.cli import build_parser, main


def test_austere_cli_resume_defaults_to_latest():
    args = build_parser().parse_args(["--resume"])

    assert args.resume == "latest"


def test_austere_cli_resume_accepts_run_id():
    args = build_parser().parse_args(["--resume", "run-123"])

    assert args.resume == "run-123"


def test_austere_cli_accepts_mcp_config_path():
    args = build_parser().parse_args(["--mcp-config", "mcp.servers.json"])

    assert args.mcp_config == "mcp.servers.json"


def test_austere_cli_rejects_removed_docker_mcp_flag():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--docker-mcp"])


def test_austere_cli_rejects_mcp_config_with_no_mcp(monkeypatch):
    monkeypatch.setattr("sys.argv", ["austere", "--no-mcp", "--mcp-config", "mcp.servers.json"])

    with pytest.raises(SystemExit):
        main()
