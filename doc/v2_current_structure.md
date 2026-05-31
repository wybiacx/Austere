# Austere 当前结构

本文记录当前独立 Austere 项目的代码结构。更宏观的设计背景见 `v2_direction.md`，分层和机制细节见 `v2_architecture.md`。

## 目录图

```text
austere/
├── core/
│   ├── agents/                 # ReAct / PlanSolve / Reflection graph builder
│   ├── artifacts/              # Artifact、ArtifactRef、ArtifactStore
│   ├── context/                # MemoryStore、ContextWindow、ContextBuilder
│   ├── llm/                    # OpenAI-compatible LLM adapter/provider
│   ├── mcp/servers/            # safe/filesystem/bash stdio MCP server
│   ├── orchestration/          # Graph、CompiledGraph、GraphEngine、Node
│   ├── persistence/            # RunSnapshot、RunStore、FileRunStore、codec
│   ├── runtime/                # Run、RunState、Step、Event
│   └── tools/                  # ToolProvider、ToolExecutor、PolicySet、MCP provider
├── app/
│   ├── cli.py                  # austere CLI
│   ├── config.py               # provider/model/env/role prompt
│   ├── runtime.py              # AgentRuntimeV2 装配
│   ├── runners.py              # run_react_v2 / resume_react_v2
│   └── repl.py                 # REPL loop 和 slash commands
├── tui/
│   ├── approval.py             # approval panel
│   ├── console.py              # Rich Console singleton
│   ├── display.py              # streaming/thinking DisplayManager
│   ├── events.py               # EventKind dispatch
│   ├── layout.py               # left-rule layout primitives
│   ├── markdown_stream.py      # streaming markdown paragraph commit
│   ├── prompt.py               # prompt_toolkit input/select prompt
│   ├── renderer.py             # static screens / run replay
│   ├── state.py                # UI_STATUS_V2
│   ├── theme.py                # Rich theme and palette
│   └── tool_renderers.py       # tool renderer registry
└── logging.py

tests/
├── test_*.py                   # core/app tests
└── tui/test_*.py               # TUI tests
```

## Runtime 层

`austere/core/runtime/` 定义一次运行产生的数据：

- `Run`：包含 run id、`MemoryStore`、`ArtifactStore`、`RunState` 和 run-level events。
- `RunState`：包含 iteration、steps、current_node、done、pending_tool_calls 和 data。
- `Step`：记录一次 node 执行的 context、output、usage、duration 和 step events。
- `Event`：typed event，用于 TUI 渲染、回放和 snapshot replay。

`pending_tool_calls` 是 `LLMNode` 和 `ToolNode` 之间的显式协议。LLM 产生 `ToolCall`，GraphEngine 写入 state；ToolNode 消费它们并产出 `ToolObservation`。

## Persistence 层

`austere/core/persistence/` 定义 M5 的 snapshot 边界：

- `RunSnapshot` 是 schema-versioned 的持久化对象。
- `snapshot_run()` 把 live `Run` 投影成 JSON-safe snapshot。
- `restore_run()` 从 snapshot 重建 `Run`。
- `FileRunStore` 默认写入 `~/.austere/<run_id>/snapshot.json`。

snapshot 不保存 graph、node、route callable、LLM/provider/executor 实例或 approval callback。恢复时由 app 层重新装配 graph。

## Context 层

`MemoryStore` 保存真实记忆项，当前包括 message、tool result、artifact ref 和 summary。

`AdaptiveHistoryBuilder` 是 ReAct 默认 context builder：

1. system prompt
2. latest summary
3. latest summary 之后的 message/tool-observation group
4. tool schemas

当估算 token 超过 `token_budget * compact_threshold` 时，它只填充 `TruncationReport`，不自行截断、不调用 LLM、不写 memory。compact 由 `ContextGateNode -> SummarizeNode` 显式完成。

## Orchestration 层

`Graph` 只描述拓扑：nodes、entry、direct edges、conditional routes、metadata。

`CompiledGraph` 包装运行时配置：graph、context builder、initial state、metadata。

`GraphEngine` 负责：

- 构建当前 node 的 `ContextWindow`
- 执行 node
- 写入 memory、artifact refs、pending tool calls
- 记录 step 和 typed events
- 通过 conditional route / direct edge 选择下一 node
- 在 node boundary 调用 checkpoint

内置节点包括 `ContextGateNode`、`LLMNode`、`ToolNode`、`SummarizeNode`。

## Tools 和 MCP

`austere/core/tools/` 包含：

- `ToolDefinition`
- `RiskLevel`
- `ToolProvider`
- `LocalToolProvider`
- `MCPToolProvider`
- `ToolExecutor`
- `ToolInvocation`
- `ToolCall`
- `ToolResult`
- `ToolObservation`
- `ToolApprovalResult`
- `ToolExecutionOutcome`
- `PolicySet`

默认 MCP stdio server：

```text
austere.core.mcp.servers.safe_server
austere.core.mcp.servers.filesystem_server
austere.core.mcp.servers.bash_server
```

默认 policy 会对 `WRITES_FS`、`RUNS_CODE`、`DANGEROUS` 风险工具请求审批。

## TUI 层

`austere/tui/` 是 Rich + prompt_toolkit 的独立渲染层：

- streaming `TEXT_DELTA` 进入 `DisplayManager.feed_markdown()`
- `THINKING_DELTA` 显示 spinner，不打印原始 reasoning
- tool call/result 通过 `tool_renderers.py` 注册表渲染
- read-only filesystem 成功结果默认静默
- `write_file` / `update_file` 的完整内容只在 approval 阶段展示
- `CONTENT` 不渲染，避免和 `TEXT_DELTA` 重复

## 当前测试

```bash
uv run pytest
uv run pytest tests
uv run pytest tests/tui
```
