# MCP Server Config Examples

MCP server config files are strict JSON, so they cannot contain comments. Keep
examples and notes here, and keep JSON files parseable.

`mcp.server.json.example` is the checked-in empty template. Personal or
network-specific configuration belongs in `mcp.local.json`, which is ignored by
git. Copy one of the stdio, streamable-http, or SSE snippets below into your
local config only for servers you actually run.

Austere already starts with first-party safe, filesystem, and execution tools;
external MCP tools are appended only when the config passed to `--mcp-config`
contains server entries.

Create a local config, edit it, and keep only server entries that are reachable
in your environment:

```bash
cp config/mcp.server.json.example config/mcp.local.json
$EDITOR config/mcp.local.json
austere --mcp-config config/mcp.local.json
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

## SSE With Bearer Auth

Use this for legacy MCP SSE servers that expose a long-lived `/sse` endpoint and
send JSON-RPC requests to the server-provided `/messages?...` endpoint. For
example, `remote-bash` can be reached this way over plain HTTP or a trusted
network tunnel:

```json
{
  "servers": [
    {
      "name": "remote-bash",
      "transport": "sse",
      "url": "http://127.0.0.1:9020/sse",
      "default_risk": "runs_code",
      "trust_env": false,
      "auth": {
        "type": "bearer",
        "token_env": "MCP_BASH_TOKEN"
      }
    }
  ]
}
```

`cert_sha256` certificate pinning is not implemented by Austere yet. Do not add
that field expecting it to affect TLS verification; use HTTP on a trusted
network path or a tunnel until TLS pinning is added.

## HTTP Proxy Environment

For `streamable-http` and `sse` transports, Austere ignores proxy-related
environment variables by default (`trust_env: false`). This avoids accidentally
sending localhost, private network, or bearer-authenticated MCP traffic through
`HTTP_PROXY`, `HTTPS_PROXY`, or similar shell environment settings.

Set `trust_env` to `true` only when the MCP server is intentionally reached
through a trusted proxy:

```json
{
  "servers": [
    {
      "name": "proxied-tools",
      "transport": "streamable-http",
      "url": "https://mcp.example.com/mcp",
      "default_risk": "dangerous",
      "trust_env": true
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
