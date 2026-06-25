# MCP Server Config Examples

`mcp.servers.json` is strict JSON, so it cannot contain comments. Keep examples and notes here, and keep the JSON file parseable.

The checked-in `mcp.servers.json` is intentionally an empty skeleton. Austere
already starts with first-party safe, filesystem, and execution tools; external
MCP tools are appended only when this file contains server entries.

Run after adding external, non-overlapping MCP tools:

```bash
austere --mcp-config config/mcp.servers.json
```

External MCP tool names share the same model-visible namespace as first-party
tools. If an external server exposes names like `read_file`, `grep`, `bash`, or
`web_search`, startup fails fast instead of silently giving the model ambiguous
schemas.

## Streamable HTTP Without Auth

```json
{
  "servers": [
    {
      "name": "remote-tools",
      "transport": "streamable-http",
      "url": "http://127.0.0.1:8090/mcp",
      "default_risk": "dangerous"
    }
  ]
}
```

## Streamable HTTP With Bearer Auth

```json
{
  "servers": [
    {
      "name": "remote-shell",
      "transport": "streamable-http",
      "url": "http://127.0.0.1:8082/mcp",
      "default_risk": "runs_code",
      "auth": {
        "type": "bearer",
        "token_env": "MCP_BASH_TOKEN"
      }
    }
  ]
}
```

## Streamable HTTP With Explicit Headers

```json
{
  "servers": [
    {
      "name": "remote-tools",
      "transport": "streamable-http",
      "url": "http://127.0.0.1:8090/mcp",
      "default_risk": "dangerous",
      "headers": {
        "X-Workspace": "austere"
      }
    }
  ]
}
```

## Mixed Stdio And HTTP Servers

Stdio entries are for external MCP servers only. Austere no longer ships local
MCP adapters for its first-party tools; built-in filesystem, execution, web, and
git capabilities are already available through the first-party provider.

```json
{
  "servers": [
    {
      "name": "external-stdio-tools",
      "transport": "stdio",
      "command": "${AUSTERE_PYTHON}",
      "args": ["-m", "example_mcp_server"],
      "default_risk": "dangerous"
    },
    {
      "name": "remote-filesystem",
      "transport": "streamable-http",
      "url": "http://127.0.0.1:8081/mcp",
      "default_risk": "writes_fs",
      "risk_overrides": {
        "read_file": "reads_fs",
        "find_files": "reads_fs",
        "list_directory": "reads_fs",
        "grep": "reads_fs",
        "file_info": "reads_fs"
      }
    },
    {
      "name": "remote-shell",
      "transport": "streamable-http",
      "url": "http://127.0.0.1:8082/mcp",
      "default_risk": "runs_code"
    }
  ]
}
```

The CLI `--trust` flag still applies to Austere's built-in first-party
execution provider when `--mcp-config` is present. External MCP servers are
configured as-is; any trust or sandbox behavior must be implemented by that
external server and represented through its own args, headers, or auth.
`--trust` is not a security boundary; see the bash/shell notes in the main
README.

MCP tool results are normalized into Austere `ToolResult` text. External MCP
tools do not get first-party-only integration such as filesystem preview,
preflight validation, rollback mutation recording, or Austere resource
resolution unless a future bridge explicitly adds those capabilities.
