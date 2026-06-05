# MCP Server Config Examples

`mcp.servers.json` is strict JSON, so it cannot contain comments. Keep examples and notes here, and keep the JSON file parseable.

Run with:

```bash
austere --mcp-config config/mcp.servers.json
```

## Streamable HTTP Without Auth

```json
{
  "servers": [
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

The CLI `--trust` flag is rejected together with `--mcp-config` (a custom config
is used as-is). To relax the bash/shell blocklist to its hard red line in a
custom config, add `"--trust"` to that server's own `args`, e.g.
`"args": ["-m", "austere.core.mcp.servers.bash_server", "--mode", "host", "--workspace", "/proj", "--trust"]`.
`--trust` is not a security boundary; see the bash/shell notes in the main README.
