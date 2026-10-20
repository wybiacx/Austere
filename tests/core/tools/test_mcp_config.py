from __future__ import annotations

import json

import pytest

from austere.core.tools.providers import (
    RiskLevel,
    load_mcp_server_configs,
)
from austere.core.tools.providers.mcp import MCPServerConfig
from austere.core.tools.providers.mcp_server_config import MCPTimeouts


def test_m2_mcp_server_config_from_mapping_ignores_unknown_fields():
    config = MCPServerConfig.from_mapping(
        {
            "name": "bash",
            "command": "python",
            "minimal_env": True,
            "env_allow": ["FOO", "BAR"],
        }
    )

    assert config.name == "bash"
    assert config.command == "python"


@pytest.mark.parametrize(
    ("legacy_name", "replacement"),
    [
        ("metadata", "provider_metadata"),
        ("tool_metadata_overrides", "tool_provider_metadata_overrides"),
    ],
)
def test_m2_mcp_server_config_from_mapping_rejects_legacy_metadata_fields(
    legacy_name: str,
    replacement: str,
):
    with pytest.raises(ValueError, match=f"{legacy_name}.*{replacement}"):
        MCPServerConfig.from_mapping(
            {
                "name": "bash",
                "command": "python",
                legacy_name: {},
            }
        )


def test_m2_mcp_server_config_from_mapping_allows_http_without_command():
    config = MCPServerConfig.from_mapping(
        {
            "name": "remote-filesystem",
            "transport": "streamable-http",
            "url": "http://127.0.0.1:8081/mcp",
        }
    )

    assert config.command == ""
    assert config.transport == "streamable-http"
    assert config.url == "http://127.0.0.1:8081/mcp"


def test_m2_mcp_server_config_from_mapping_allows_sse_without_command():
    config = MCPServerConfig.from_mapping(
        {
            "name": "remote-bash",
            "transport": "sse",
            "url": "http://127.0.0.1:9020/sse",
        }
    )

    assert config.command == ""
    assert config.transport == "sse"
    assert config.url == "http://127.0.0.1:9020/sse"
    assert config.trust_env is False


def test_m2_mcp_server_config_from_mapping_rejects_non_bool_trust_env():
    with pytest.raises(ValueError, match="trust_env"):
        MCPServerConfig.from_mapping(
            {
                "name": "remote-bash",
                "transport": "sse",
                "url": "http://127.0.0.1:9020/sse",
                "trust_env": "false",
            }
        )


def test_mcp_server_config_timeout_defaults_align_with_mcp_sdk():
    from mcp.shared._httpx_utils import MCP_DEFAULT_SSE_READ_TIMEOUT, MCP_DEFAULT_TIMEOUT

    config = MCPServerConfig.from_mapping({"name": "remote", "transport": "streamable-http", "url": "http://x/mcp"})

    assert config.timeout == MCPTimeouts(connect=MCP_DEFAULT_TIMEOUT, read=MCP_DEFAULT_SSE_READ_TIMEOUT)
    assert config.timeout.tool_call is None


def test_mcp_server_config_parses_timeout_object():
    http = MCPServerConfig.from_mapping(
        {
            "name": "remote",
            "transport": "streamable-http",
            "url": "http://x/mcp",
            "timeout": {"connect": 10, "read": 600, "tool_call": 590.5},
        }
    )
    stdio = MCPServerConfig.from_mapping({"name": "local", "command": "python", "timeout": {"tool_call": 5}})

    assert http.timeout == MCPTimeouts(connect=10.0, read=600.0, tool_call=590.5)
    assert stdio.timeout == MCPTimeouts(tool_call=5.0)


@pytest.mark.parametrize(
    ("server", "message"),
    [
        ({"transport": "sse", "url": "http://x/sse", "timeout": 30}, "must be an object"),
        ({"transport": "sse", "url": "http://x/sse", "timeout": {"total": 3}}, "unknown keys: total"),
        ({"transport": "sse", "url": "http://x/sse", "timeout": {"read": True}}, "timeout.read.*positive"),
        ({"transport": "sse", "url": "http://x/sse", "timeout": {"connect": 0}}, "timeout.connect.*positive"),
        ({"transport": "sse", "url": "http://x/sse", "timeout": {"tool_call": "5"}}, "timeout.tool_call.*positive"),
        ({"command": "python", "timeout": {"read": 30}}, "timeout.read.*streamable-http and sse"),
        ({"command": "python", "timeout": {"connect": 30}}, "timeout.connect.*streamable-http and sse"),
        (
            {"transport": "streamable-http", "url": "http://x/mcp", "timeout": {"tool_call": 301}},
            "tool_call.*301s.*must not exceed.*read.*300s",
        ),
        (
            {"transport": "sse", "url": "http://x/sse", "timeout": {"read": 10, "tool_call": 20}},
            "tool_call.*must not exceed",
        ),
    ],
)
def test_mcp_server_config_rejects_invalid_timeout(server, message):
    with pytest.raises(ValueError, match=message):
        MCPServerConfig.from_mapping({"name": "bad", **server})


def test_load_mcp_server_configs_reads_timeout_and_names_the_server_on_error(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "osgx",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8081/mcp",
                        "timeout": {"read": 600, "tool_call": 590},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert load_mcp_server_configs(path)[0].timeout == MCPTimeouts(read=600.0, tool_call=590.0)

    path.write_text(
        json.dumps({"servers": [{"name": "osgx", "transport": "stdio", "command": "x", "timeout": {"read": 1}}]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="MCP server 'osgx': .*timeout.read"):
        load_mcp_server_configs(path)


def test_m2_load_mcp_server_configs_loads_multiple_servers_with_independent_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_FS_TOKEN", "fs-token")
    monkeypatch.setenv("MCP_BASH_TOKEN", "bash-token")
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "filesystem",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8081/mcp",
                        "default_risk": "writes_fs",
                        "auth": {"type": "bearer", "token_env": "MCP_FS_TOKEN"},
                    },
                    {
                        "name": "bash",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8082/mcp",
                        "default_risk": "runs_code",
                        "auth": {"type": "bearer", "token_env": "MCP_BASH_TOKEN"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert [config.name for config in configs] == ["filesystem", "bash"]
    assert [config.headers for config in configs] == [
        {"Authorization": "Bearer fs-token"},
        {"Authorization": "Bearer bash-token"},
    ]
    assert configs[0].default_risk == RiskLevel.WRITES_FS
    assert configs[1].default_risk == RiskLevel.RUNS_CODE


def test_m2_load_mcp_server_configs_loads_sse_server_with_bearer_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_BASH_TOKEN", "bash-token")
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "remote-bash",
                        "transport": "sse",
                        "url": "http://127.0.0.1:9020/sse",
                        "default_risk": "runs_code",
                        "trust_env": True,
                        "auth": {"type": "bearer", "token_env": "MCP_BASH_TOKEN"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert configs[0].name == "remote-bash"
    assert configs[0].transport == "sse"
    assert configs[0].url == "http://127.0.0.1:9020/sse"
    assert configs[0].headers == {"Authorization": "Bearer bash-token"}
    assert configs[0].default_risk == RiskLevel.RUNS_CODE
    assert configs[0].trust_env is True


def test_m2_load_mcp_server_configs_loads_mixed_stdio_and_http(monkeypatch, tmp_path):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "safe",
                        "transport": "stdio",
                        "command": "python",
                        "args": ["-m", "example_mcp_server"],
                        "default_risk": "safe",
                        "env": {"TAVILY_API_KEY": "${TAVILY_API_KEY}", "OMITTED": "${MISSING_VAR}"},
                        "risk_overrides": {"web_search": "network", "web_fetch": "network"},
                    },
                    {
                        "name": "remote",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8083/mcp",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert configs[0].transport == "stdio"
    assert configs[0].env == {"TAVILY_API_KEY": "tvly-test"}
    assert configs[0].risk_overrides["web_search"] == RiskLevel.NETWORK
    assert configs[0].risk_overrides["web_fetch"] == RiskLevel.NETWORK
    assert configs[1].transport == "streamable-http"
    assert configs[1].default_risk == RiskLevel.DANGEROUS


def test_m2_load_mcp_server_configs_expands_current_python_placeholder(tmp_path):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "safe",
                        "transport": "stdio",
                        "command": "${AUSTERE_PYTHON}",
                        "args": ["-m", "example_mcp_server"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert configs[0].command
    assert configs[0].command.endswith("python") or "python" in configs[0].command


def test_m2_load_mcp_server_configs_expands_scalar_env_placeholders(monkeypatch, tmp_path):
    monkeypatch.setenv("REMOTE_MCP_URL", "http://127.0.0.1:8081/mcp")
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "remote",
                        "transport": "streamable-http",
                        "url": "${REMOTE_MCP_URL}",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert configs[0].url == "http://127.0.0.1:8081/mcp"


def test_m2_load_mcp_server_configs_rejects_missing_scalar_env_placeholder(tmp_path):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "remote",
                        "transport": "streamable-http",
                        "url": "${MISSING_REMOTE_MCP_URL}",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="MISSING_REMOTE_MCP_URL"):
        load_mcp_server_configs(config_path)


def test_m2_load_mcp_server_configs_requires_json_file(tmp_path):
    config_path = tmp_path / "mcp.servers.toml"
    config_path.write_text("", encoding="utf-8")

    with pytest.raises(ValueError, match="JSON"):
        load_mcp_server_configs(config_path)


def test_m2_load_mcp_server_configs_rejects_missing_auth_env(monkeypatch, tmp_path):
    monkeypatch.delenv("MCP_FS_TOKEN", raising=False)
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "filesystem",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8081/mcp",
                        "auth": {"type": "bearer", "token_env": "MCP_FS_TOKEN"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="MCP_FS_TOKEN"):
        load_mcp_server_configs(config_path)


def test_m2_load_mcp_server_configs_rejects_duplicate_server_names(tmp_path):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {"name": "remote", "transport": "streamable-http", "url": "http://127.0.0.1:8081/mcp"},
                    {"name": "remote", "transport": "streamable-http", "url": "http://127.0.0.1:8082/mcp"},
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Duplicate MCP server name"):
        load_mcp_server_configs(config_path)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"servers": []},
        {"servers": "remote"},
    ],
)
def test_m2_load_mcp_server_configs_requires_non_empty_servers_list(tmp_path, payload):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="servers"):
        load_mcp_server_configs(config_path)


def test_m2_load_mcp_server_configs_rejects_unsupported_auth_type(tmp_path):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "remote",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8081/mcp",
                        "auth": {"type": "basic", "token_env": "MCP_TOKEN"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="unsupported auth.type"):
        load_mcp_server_configs(config_path)


@pytest.mark.parametrize(
    ("server", "error"),
    [
        ({"name": "remote", "transport": "websocket", "url": "http://127.0.0.1:8081/mcp"}, "unsupported transport"),
        ({"name": "safe", "transport": "stdio"}, "must define 'command'"),
        ({"name": "remote", "transport": "streamable-http"}, "must define 'url'"),
        ({"name": "remote", "transport": "sse"}, "must define 'url'"),
        (
            {"name": "remote", "transport": "sse", "url": "http://127.0.0.1:9020/sse", "trust_env": "false"},
            "trust_env",
        ),
    ],
)
def test_m2_load_mcp_server_configs_validates_server_shape(tmp_path, server, error):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(json.dumps({"servers": [server]}), encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        load_mcp_server_configs(config_path)
