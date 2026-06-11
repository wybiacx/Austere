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

## Mixed Local And HTTP Servers

The local stdio servers below are compatibility adapters around Austere's
first-party toolsets. Their default tool names overlap with the first-party
tools, so this is an adapter reference, not a config to append to the default
runtime unchanged.

```json
{
  "servers": [
    {
      "name": "safe",
      "transport": "stdio",
      "command": "${AUSTERE_PYTHON}",
      "args": ["-m", "austere.core.mcp.servers.safe_server"],
      "default_risk": "safe",
      "risk_overrides": {
        "web_search": "network"
      }
    },
    {
      "name": "filesystem",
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
      "name": "bash",
      "transport": "streamable-http",
      "url": "http://127.0.0.1:8082/mcp",
      "default_risk": "runs_code"
    }
  ]
}
```

On Windows, Austere's default host-mode local execution server is `shell`
(`austere.core.mcp.servers.shell_server`) instead of `bash`.

The CLI `--trust` flag still applies to Austere's built-in first-party
execution provider when `--mcp-config` is present. External MCP servers are
configured as-is; to relax an external bash/shell adapter's blocklist to its
hard red line, add `"--trust"` to that server's own `args`, e.g.
`"args": ["-m", "austere.core.mcp.servers.bash_server", "--mode", "host", "--workspace", "/proj", "--trust"]`.
`--trust` is not a security boundary; see the bash/shell notes in the main README.
