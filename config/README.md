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

<a id="mcp-timeouts"></a>
## 超时与调用失败

每个服务条目可以带可选的 `timeout` 对象，单位为秒，值必须是正数：

| 字段 | 默认 | 适用传输 | 含义 |
|---|---|---|---|
| `connect` | 30 | streamable-http、sse | HTTP 连接、写入与连接池等待的时限 |
| `read` | 300 | streamable-http、sse | 两次收到数据之间的最长间隔（SSE 为事件流读取） |
| `tool_call` | 不限时 | 全部 | 单次 `tools/call` 从发出到收到结果的总时限 |

默认值与 MCP SDK 推荐的一致。stdio 服务只接受 `tool_call`；写 `connect` / `read` 会在启动时报配置错误。
HTTP 服务的 `tool_call` 不能大于 `read`：返回 JSON 响应的服务在工具结束前不发送任何字节，读超时会先触发。
未知键、非正数或非数值都会在启动时报错，错误信息带服务名。

```json
{
  "servers": [
    {
      "name": "data-tools",
      "transport": "streamable-http",
      "url": "http://127.0.0.1:8090/mcp",
      "default_risk": "dangerous",
      "timeout": {"connect": 10, "read": 600, "tool_call": 590}
    }
  ]
}
```

单次调用失败只影响这一次调用，回合、会话、其他工具都不受影响：

- 超过 `tool_call`：本次调用以工具错误返回，文本为
  `MCP tool '<name>' timed out after <N>s. The call may have started on the server; check its state before retrying.`
  连接保持可用；MCP SDK 会尝试通知服务取消这次请求，但服务是否真正停止由服务自己决定。
- 连接在调用中途失效（读超时、连接断开等）：本次调用以工具错误返回，文本以
  `Connection to MCP server '<server>' was lost during '<name>' (<原因>).` 开头，同样说明调用可能已在服务端开始执行。
- 服务端没有给出结果就结束了这次请求（例如 SSE 响应流提前结束）：文本以
  `MCP server '<server>' closed '<name>' without returning a result (<原因>).` 开头。会话可能已不可靠，按连接失效处理。
- 失败的调用不会自动重试。之后第一次调用该服务的工具时，Austere 重新建立连接（旧连接在后台关闭），然后执行这次调用；
  重连失败时，这次调用返回 `MCP server '<server>' is unavailable: reconnect failed: ...`，下一次调用再试。
  重连会建立新的 MCP 会话：服务端按会话保存的状态不会保留，工具列表也不会重新发现。
- 这些情况都以工具结果的形式交给模型，回合照常继续，不改变 `finish_reason`。

因此，长时间运行的工具要么配置 `tool_call`（并相应调大 `read`），要么由服务自己尽快返回、改用后台任务。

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
