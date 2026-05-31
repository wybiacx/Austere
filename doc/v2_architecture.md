# Austere 分层架构

本文说明 Austere 当前 runtime-first 架构的分层边界和关键数据流。

## 分层

```text
austere/app        CLI、REPL、runtime 装配
austere/tui        typed event -> terminal UI
────────────────────────────────────────────
austere/core/agents          预置 graph builder
austere/core/orchestration   Graph / Node / GraphEngine
austere/core/runtime         Run / RunState / Step / Event
austere/core/persistence     Snapshot / RunStore / codec
austere/core/context         MemoryStore / ContextBuilder / ContextWindow
austere/core/artifacts       Artifact / ArtifactRef / ArtifactStore
austere/core/tools           Provider / Policy / Executor / Result
austere/core/llm             LLM abstraction and providers
```

核心约束：

- `agents/` 只装配 graph，不运行主循环。
- `orchestration/` 推进 node，记录 step，更新 run state。
- `context/` 只负责 memory 到 context 的投影。
- `tools/` 负责 tool schema、policy、approval、provider invoke 和结果规范化。
- `tui/` 只渲染 typed runtime event，不实现 provider 策略。
- `persistence/` 不序列化 graph/LLM/provider/executor。

## Run 数据流

```text
user input
  -> MemoryStore.append_message()
  -> GraphEngine
  -> ContextBuilder.build()
  -> Node.run()
  -> NodeResult
  -> GraphEngine persist result
  -> Step / Event / checkpoint
```

`RunState.current_node` 是恢复协议的一部分：

- node 开始前指向即将执行的 node
- node 成功后指向路由得到的下一个 node
- graph 完成时为 `None`
- node 失败时保持失败 node

## ReAct graph

```text
gate -> [llm | compact]
llm -> [tools | END]
tools -> gate
compact -> gate
```

`gate` 使用和 `llm` 相同的 context policy 预估上下文。超过阈值或设置 `force_compact` 时进入 `compact`，由 `SummarizeNode` 调用 LLM 生成 summary。summary 写入 memory 后再回到 `gate`。

## LLM 和 tool call 数据流

```text
LLM stream chunks
  -> ToolCall
  -> RunState.pending_tool_calls
  -> ToolNode
  -> ToolInvocation
  -> ToolExecutor.execute()
  -> PolicySet
  -> optional approval callback
  -> ToolProvider.invoke()
  -> ToolExecutionOutcome
  -> ToolObservation
  -> GraphEngine stores artifacts
  -> MemoryStore
  -> ContextBuilder projects observation.to_message()
```

`LLMNode` 不持有 `ToolExecutor`；它只接收 `ContextWindow.messages` 和 `ContextWindow.tools`，调用 `BaseLLM.generate_stream()` 并组装文本、reasoning 和 tool calls。

`ToolNode` 不实现 policy；它只解析 tool call 参数、构造 `ToolInvocation`、调用 executor，并把 tools 层 audit event 适配为 runtime `EventKind`。

## Tool policy

`ToolExecutor.execute()` 是唯一策略入口：

1. 根据 `PolicySet` 做 allow / deny / require approval。
2. deny 时返回 synthetic denied result，不调用 provider。
3. require approval 时调用 approval callback。
4. approval allow 后调用 provider。
5. 发出 invocation started/completed/failed audit event。

默认 app policy 对以下风险工具要求审批：

- `WRITES_FS`
- `RUNS_CODE`
- `DANGEROUS`

## MCP Provider

`MCPToolProvider` 直接使用 MCP SDK，支持：

- stdio transport
- streamable-http transport
- per-server headers/auth/default risk
- per-tool risk overrides
- duplicate tool name 检测

默认本地 stdio server module path：

```text
austere.core.mcp.servers.safe_server
austere.core.mcp.servers.filesystem_server
austere.core.mcp.servers.bash_server
```

`load_mcp_server_configs()` 可从 `config/mcp.servers.json` 加载混合 stdio / streamable-http 配置。

## Artifacts

工具结果可能包含大型内容。GraphEngine 会把完整 `Artifact` 放入 `Run.artifacts`，memory 和 context 中只保留 `ArtifactRef` 与 summary。这样可以保留可追踪性，同时避免把大对象直接塞进 LLM context。

## Persistence

`RunSnapshot` 保存：

- schema version
- run id
- graph identity
- state
- memory
- artifacts
- steps
- events

codec 会保留 JSON-safe 值；bytes 用 base64；不可序列化对象降级为 metadata + `None`。恢复上下文主要依赖 tool result text、status、metadata 和 artifact refs，因此这种降级不会破坏常规恢复。

## TUI event 策略

- `TEXT_DELTA`：进入 streaming markdown display。
- `THINKING_DELTA`：显示 spinner。
- `TOOL_CALL_STARTED` / `TOOL_CALL_COMPLETED` / `TOOL_DENIED`：走 tool renderer registry。
- `POLICY_DECIDED(allow)`：静默。
- `APPROVAL_REQUIRED` / `TOOL_INVOCATION_*`：默认静默，避免和 policy/tool call 展示重复。
- `CONTENT`：不渲染，避免重复打印。
- `RUN_COMPLETED`：收尾 streaming display。

## 已知限制

- CLI 当前只接 ReAct。
- PlanSolve / Reflection 还没有 REPL mode。
- resume 是 node-boundary，不保证 mid-stream 或 mid-tool exactly-once。
- bash sandbox 不是所有平台上的完整文件系统隔离。
