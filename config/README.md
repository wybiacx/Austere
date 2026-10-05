<a id="mcp-server-config-examples"></a>
# MCP 配置

这里维护外部 MCP 的配置操作；运行时策略与第一方工具边界见
[工具参考](../doc/agent_reference.md#execution-and-mcp)，日常启动见[用户指南](../doc/user_guide.md)。
配置文件是严格 JSON，不能放注释。仓库中的 `mcp.server.json.example` 是空模板，
个人/网络配置放入 Git 忽略的 `mcp.local.json`，只保留实际可达的服务。
空模板不能直接作为启动配置：解析器要求 servers 是非空列表。

在 Austere 源码仓库中：

```bash
cp config/mcp.server.json.example config/mcp.local.json
# 编辑 mcp.local.json，填入实际服务后启动。
uv run austere --mcp-config config/mcp.local.json
```

从其他工作区启动时，使用实际配置路径。Austere 自带第一方工具，不需要为它们另开 MCP server；
只有显式配置服务器才添加外部工具。外部工具与内置共用模型可见名称，若服务器暴露
read_file/bash/web_search 等同名工具，启动失败，不自动加前缀或覆盖。

<a id="streamable-http-without-auth"></a>
## HTTP 服务

无鉴权的本地 Streamable HTTP 示例：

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

<a id="streamable-http-with-bearer-auth"></a>

需要 bearer 时，在服务条目中添加以下片段（不是完整配置），由环境变量提供真实 token：

```json
"auth": {"type": "bearer", "token_env": "MCP_BASH_TOKEN"}
```

<a id="streamable-http-with-explicit-headers"></a>

额外 header 也写在服务条目中，例如：

```json
"headers": {"X-Workspace": "austere"}
```

不要把真实 token 提交到 JSON、日志或聊天。检查凭据只能报告是否存在。

<a id="sse-with-bearer-auth"></a>
## 兼容 SSE 服务

legacy SSE 使用长连接 `/sse`，请求发送到服务器公布的 `/messages?...`。
下面是本地或可信隧道入口示例，不代表推荐向不可信网络明文传输 bearer：

```json
{
  "servers": [
    {
      "name": "remote-shell",
      "transport": "sse",
      "url": "http://127.0.0.1:9020/sse",
      "default_risk": "runs_code",
      "trust_env": false,
      "auth": {"type": "bearer", "token_env": "MCP_BASH_TOKEN"}
    }
  ]
}
```

Austere 未实现 `cert_sha256` 证书 pinning，添加该字段不提供 pinning 保护。
HTTPS 证书验证与证书 pinning 是不同能力；按服务的可信 TLS/网络路径配置，不靠无效字段绕过验证。

<a id="http-proxy-environment"></a>
## 代理环境

streamable-http/sse 默认 `trust_env: false`，忽略 HTTP_PROXY/HTTPS_PROXY 等代理环境，
避免把本地、内网或带 bearer 的 MCP 流量意外发给 shell 中的代理。
只有确实通过可信代理访问时才显式设 true：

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

<a id="mixed-stdio-and-http-servers"></a>
## Stdio、混合服务与风险覆盖

servers 可包含多个传输类型。下面的可执行文件变量、模块、URL 和工具名都需按实际服务替换；
`example_mcp_server` 不是随 Austere 提供的模块。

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
      "risk_overrides": {"remote_read_file": "reads_fs"}
    }
  ]
}
```

risk_overrides 必须匹配服务器实际导出的工具名；上例假设它使用不与内置冲突的 remote_read_file。
风险声明不等于审批授权，也不能把有写副作用的工具伪装成只读。

外部服务器的隔离、信任与鉴权由它自己实现，Austere 的 shell 沙箱不会自动约束远程服务。
MCP 结果正规化为 ToolResult 文本，但不会自动获得第一方 filesystem preview、preflight、
精确 rollback mutation 或 Austere resource 解析集成。
