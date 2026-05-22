# v2 架构设计

这篇文档说明 v2 的层次边界和 M2 已经落地的核心抽象。它接在 `doc/v2_direction.md` 后面：

- `v2_direction.md`：v2 想解决什么问题、整体态度是什么。
- 本文：代码如何切层、当前怎么运行、后续扩展边界在哪里。

## 1. v1 中要解决的问题

v2 的设计动机来自 v1 代码里几个具体问题：

- `AustereReAct`、`AusterePlanSolve`、`AustereReflection` 都把非流式和流式流程各写一份，编排逻辑重复。
- Plan-Solve / Reflection 的 phase 被写死成 Python 方法，不容易组合、fallback、统计或恢复。
- `MemoryBuffer` 同时负责消息存储、system prompt、token budget、裁剪和 usage 更新。
- 工具结果在 v1 `ToolRegistry.execute()` 出口被拍平成字符串，结构化信息丢失。
- 工具 approval 只有 `requires_approval: bool`，权限、scope、audit 没有集中模型。
- `agent.run(prompt)` 没有 run id、step trace、typed event、失败 step、恢复点。

v2 不继续扩展大 Agent 类，而是从 runtime、graph、node、context、tools、artifacts 这些底层抽象开始。

## 2. 分层

```text
app / tui                              # v1 REPL/TUI，暂不接 v2
─────────────────────────
agents          预置 compiled graph 的薄壳
─────────────────────────
orchestration   Graph / CompiledGraph / Node / GraphEngine
─────────────────────────
runtime         Run / RunState / Step / Event
─────────────────────────
context         MemoryStore / ContextBuilder / ContextWindow
─────────────────────────
artifacts       Artifact / ArtifactRef / ArtifactStore
─────────────────────────
tools           Definition / Provider / Policy / Executor / Result / Observation
─────────────────────────
llm             沿用 v1 BaseLLM / LLMFactory
```

当前约束：

- `agents/` 只装配 `CompiledGraph`，不承载运行时主循环。
- `orchestration/` 推进 node，记录 step，更新 run state。
- `context/` 决定 memory 如何投影成一次 LLM call 的上下文。
- `artifacts/` 管理 run-scoped 大结果和引用，不依赖 graph 或 provider。
- `tools/` 负责工具 schema、调用、policy、approval、audit、结果规范化。
- v2 暂时复用 v1 的 `core.llm`，不重写模型层。
- v2 MCP provider 不导入 v1 `MCPToolManager`；只可复用现有 MCP server module 作为子进程入口。

## 3. 当前实现

M0 跑通了最小 ReAct：

```text
LLMNode -> RouterNode -> ToolNode -> LLMNode -> RouterNode(done)
```

M1 在此基础上新增了状态图组合：

```text
PlanSolve:  planner -> executor <-> executor_tools -> summarizer
Reflection: generator <-> generator_tools -> critic -> improver <-> improver_tools
Hybrid:     plan_decider -> (planner)? -> react <-> react_tools
```

M2 补齐了工具执行边界：

```text
ToolNode
  -> ToolExecutor.execute()
  -> PolicySet
  -> optional approval callback
  -> ToolProvider.invoke()
  -> ToolExecutionOutcome
  -> ToolObservation
  -> GraphEngine stores artifacts and refs
```

入口：

- `core_v2/agents/react.py`：`build_react_graph(llm, tool_executor)`
- `core_v2/agents/plan_solve.py`：`build_plan_solve_graph(llm, tool_executor)`
- `core_v2/agents/reflection.py`：`build_reflection_graph(llm, tool_executor, reflection_rounds=2)`
- `core_v2/agents/react_plan_solve.py`：`build_react_plan_solve_graph(llm, tool_executor)`
- `core_v2/orchestration/engine.py`：`GraphEngine.run(graph, run, on_event=...)`
- `core_v2/tools/providers/mcp.py`：`MCPToolProvider`
- `core_v2/tools/providers/mcp_config.py`：v2 MCP server config factory
- `tests/v2/`：M0/M1/M2 行为回归
- `tests/v2/react_playground.py`、`tests/v2/react_plan_solve_playground.py`：v2 playground

当前仍不做：

- context 压缩
- `HumanApprovalNode` 暂停/恢复
- TUI 接入
- Run 持久化和恢复
- artifact 的文件/对象存储后端

## 4. Runtime

### Run / RunState

`Run` 是一次运行对象，当前包含：

- `id`
- `memory: MemoryStore`
- `artifacts: ArtifactStore`
- `state: RunState`

`RunState` 当前包含：

- `iteration`
- `steps`
- `current_node`
- `done`
- `pending_tool_calls: list[ToolCall]`
- `data`

`pending_tool_calls` 是 LLM node 和 tool node 之间的显式协议。`LLMNode` 产出 tool calls 后由 `GraphEngine` 写入，`RouterNode` / `ConditionalRoute` / `ToolNode` 读取，`ToolNode` 完成 observations 后由 `GraphEngine` 清空。

`data` 保留给后续实验，但不再承载 ReAct tool call 主路径。

### Step / Event

`Step` 记录一次 node 执行：

- 输入的 `ContextWindow`
- 输出的 `StepOutput`
- usage
- duration
- 该 step 内产生的 events

`StepOutput` 当前包含文本、reasoning、error、tool calls、tool observations。

`Event` 是 typed event，包含 `run_id`、`step_id`、`node_id`、`kind`、`payload`、timestamp。`GraphEngine` 在 node start/completed/failed 和 run completed 时发事件，`LLMNode` 发 streaming 事件，`ToolNode` 发 tool lifecycle 和从 tools audit 适配来的事件。

M2 新增的 runtime event kind 包括：

- `POLICY_DECIDED`
- `TOOL_INVOCATION_STARTED`
- `TOOL_INVOCATION_COMPLETED`
- `TOOL_INVOCATION_FAILED`

失败路径：`GraphEngine._run_node()` 捕获 node 异常，发 `NODE_FAILED`，记录一个带 `StepOutput.error` 的失败 step，然后重新抛出原异常。

## 5. Orchestration

### Graph

`Graph` 当前是纯拓扑数据结构：

- `nodes: dict[str, Node]`
- `entry: str`
- `edges: list[Edge]`
- `conditional_routes: list[ConditionalRoute]`
- `metadata`

`Edge` 只表示 direct edge。多分支路由用 `ConditionalRoute` 表示：route 函数返回 path label，`path_map` 把 label 映射到目标 node 或 `None`（END）。

`CompiledGraph` 包装 graph-level runtime 配置：

- `graph`
- `context_builder`
- `initial_state`
- `metadata`

这样低层 `Graph` 不依赖 context/runtime 配置，而 agent builder 仍可返回一个可直接交给 `GraphEngine.run()` 的对象。

### GraphEngine

`GraphEngine` 负责：

- 接收 `Graph | CompiledGraph`。
- 根据 `graph.entry` 或 `run.state.current_node` 找到当前节点。
- 用 compiled graph 的 `ContextBuilder` 或 engine 默认 builder 为每个 node 构造 `ContextWindow`。
- 执行 node。
- 将普通 messages 写入 `MemoryStore`，并标注 `node_id`、`step_id`、`run_id`。
- 将 full `Artifact` 写入 `Run.artifacts`，再把 memory item 和 tool observation 中的 artifact 替换为 `ArtifactRef`。
- 将 `ToolObservation` 按 `ItemKind.TOOL_RESULT` 写入 `MemoryStore`，并标注 `node_id`、`step_id`、`run_id`。
- 根据 `NodeResult.tool_calls` / `tool_observations` 更新 `RunState.pending_tool_calls`。
- 记录 `Step` 和 typed events。
- 按 `NodeResult.next_node`、`ConditionalRoute`、direct `Edge` 的顺序选择下一节点。

### Nodes

当前内置三个 node：

| Node | 作用 |
|---|---|
| `LLMNode` | 调用 `generate_stream()`，统一装配 text/reasoning/tool call chunks |
| `RouterNode` | 根据 `RunState.pending_tool_calls` 决定是否进入 `ToolNode` |
| `ToolNode` | 消费 pending tool calls，委托 `ToolExecutor.execute()`，产出结构化 `ToolObservation` |

`LLMNode` 是唯一的流式装配点，并且不持有 `ToolExecutor`。它只消费 `ContextWindow.messages` 和 `ContextWindow.tools`，工具 schema 暴露由 context policy 决定。

`ToolNode` 不实现 policy 或 provider 策略。它只负责 node 层职责：解析参数、构造 `ToolInvocation`、调用 executor、适配 audit event、处理 batch/graph continue 标志，以及为非法 JSON 或被取消的剩余工具调用生成协议一致的 observation。

## 6. Context And Artifacts

v2 明确区分 memory、context 和 artifact：

- `MemoryStore` 是真实记忆顺序存储。
- `ContextBuilder` 是投影策略。
- `ContextWindow` 是某一次 node/LLM call 实际看到的 messages/tools/token report。
- `ArtifactStore` 保存 run-scoped 大结果。

通用 context 层包含 `FullHistoryBuilder`：

- `ItemKind.MESSAGE` 原样进入 messages。
- `ItemKind.TOOL_RESULT` 中的 `ToolObservation` 通过 `to_message()` 投影成 OpenAI tool message。
- `ItemKind.ARTIFACT` 保存的是 `ArtifactRef`，不是 full content。

这保证了 tool result 在 memory 中是结构化对象，但给 LLM 的上下文仍符合 OpenAI tool calling 协议。大型 artifact 的完整内容留在 `Run.artifacts`，tool message 只包含 summary/ref。

graph-aware context policy 位于 `orchestration/context.py`，包含 `GraphContextBuilder`、`NodeContextPolicy` 和基于 `node_id` / `run_id` 的 memory helper。它不放在 `context/` 层，避免底层 context 依赖 graph 语义。

## 7. Tools

当前工具层包含：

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
- `ToolAuditKind` / `ToolAuditEvent`
- `PolicySet` / `PolicyRule` / `PolicyResult`

数据流：

```text
LLM stream chunks
  -> ToolCall
  -> RunState.pending_tool_calls
  -> ToolNode
  -> ToolInvocation
  -> ToolExecutor.execute()
  -> PolicySet
  -> optional approval_callback
  -> ToolProvider.invoke()
  -> ToolExecutionOutcome
  -> ToolObservation
  -> GraphEngine stores artifacts
  -> MemoryStore
  -> ContextBuilder projects observation.to_message()
```

`ToolResult` 表示 provider/runtime 执行结果，包含 `status`、`text`、`data`、`artifacts`、`error`、`exit_code`、`duration_ms`、`metadata`。

`ToolObservation` 表示 agent 在一次 tool call 后观察到的内容，包含 `tool_call_id`、`tool_name`、`arguments`、`result`，并知道如何投影为 LLM tool message。

`PolicySet` 支持规则化决策。规则可匹配 tool name、provider、node id 和 risk level，并返回 allow、deny 或 require approval。deny/approval result 都可以通过 `continue_batch` / `continue_graph` 影响后续控制流。

`ToolExecutor.execute()` 是唯一策略入口：

- 先做 policy decision 并发出 `POLICY_DECIDED` audit。
- policy deny 时直接返回 denied outcome，不调用 provider，也不请求 approval。
- require approval 时先发出 `APPROVAL_REQUIRED` audit，再等待 approval callback。
- approval deny 会返回 synthetic denied `ToolResult`，并可携带反馈让 graph 继续。
- approval allow 后发出 invocation started/completed/failed audit，并调用 provider。

tools 层事件类型是 `ToolAuditKind`，不是 runtime `EventKind`。`ToolNode` 才负责把它映射到 runtime typed event，保持层次方向干净。

### MCP Provider

`MCPToolProvider` 是 v2 provider，直接使用 MCP SDK 的 stdio client 和 `ClientSession`：

- `connect()` 启动配置中的 MCP server 并发现工具。
- `schemas()` 输出 OpenAI function-calling schema。
- `invoke()` 通过 MCP session 调用工具并返回 `ToolResult`。
- `close()` 关闭所有 session 和进程资源。

`MCPServerConfig` 和 `create_default_mcp_server_configs()` 提供默认 server 配置。默认配置可以通过字符串 module path 启动现有 `core.mcp.servers.safe_server`、`filesystem_server`、`bash_server`，并转发 `TAVILY_API_KEY`。这复用了 server 实现，但 v2 不导入 v1 `MCPToolManager`，approval 也不由 provider 携带。

## 8. Agent Thin Shell

`core_v2/agents/*.py` 只负责装配 compiled graph：

```text
react:            llm -> router -> tools -> llm
plan_solve:       planner -> executor <-> tools -> summarizer
reflection:       generator <-> tools -> critic -> improver <-> tools
react_plan_solve: plan_decider -> (planner)? -> react <-> tools
```

这符合 v2 原则：Agent 是预置 graph 配置，不是编排 runtime 本身。

## 9. Tests And Playground

`tests/v2/` 覆盖：

- 最小 ReAct graph 能跑完整 LLM/tool/LLM loop。
- `ToolObservation` 能投影成 tool message。
- `RunState.pending_tool_calls` 在 tool execution 后清空。
- `LocalToolProvider.schemas()` 和 `ToolExecutor.schemas()` 输出一致。
- node 异常会记录 failed step 和 `NODE_FAILED` event。
- `ConditionalRoute` 在 step/memory 写入后执行，并能显式路由到 END。
- PlanSolve 的 plan / clarification / executor tool loop / summarize 路径。
- Reflection 的 generator/improver tool loop 和 rounds 路径。
- ReAct 主、按需 Plan 辅助 graph 的 plan/direct 两条路径。
- approval allow/deny/feedback 的控制流。
- policy deny 和 hard stop。
- invalid JSON 的 tool failure event。
- artifact store、artifact ref 和 context projection。
- MCP provider discovery/invoke 和 default config factory。
- tool audit event 的 runtime event 适配。

`tests/v2/react_playground.py` 提供 v2 ReAct 交互入口：

```bash
PYTHONPATH=. uv run python tests/v2/react_playground.py
PYTHONPATH=. uv run python tests/v2/react_plan_solve_playground.py
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider openrouter
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider local --model Qwen3.6-27B
```

playground 使用 `MemoryStore + GraphEngine + build_react_graph`，不是 v1 austere agent。

## 10. 后续阶段路线图

| 阶段 | 内容 |
|---|---|
| M0 | runtime + graph engine + LLMNode / ToolNode / RouterNode + ReAct 跑通 |
| M1 | PlanSolve / Reflection / ReAct+Plan 改写成 Graph，验证组合性 |
| M2 | PolicySet 规则、MCP provider、ArtifactStore、approval/denial 语义 |
| M3 | ContextBuilder 策略：Adaptive projection / explicit summarize node / compressed tool observations |
| M4 | typed Event 接到 TUI，弃用旧 `on_event` |
| M5 | Run 可持久化、可断点恢复 |
| M6 | SubGraphNode / 把 agent 当工具用 |

M0/M1/M2 的重点是让 runtime/tool/artifact 抽象可运行并保持分层干净。M3 尚未开始实现，后续应先重新规划 context/summarization 的边界，再用测试和 playground 验证抽象是否仍然干净。

### M1: PlanSolve / Reflection Graph 化（已完成）

已完成：

- 新增 `core_v2/agents/plan_solve.py`，用 graph 装配 planner、executor、summarizer。
- 新增 `core_v2/agents/reflection.py`，用 graph 装配 generator、critic、improver。
- 新增 `core_v2/agents/react_plan_solve.py`，由模型按需决定是否引入辅助 plan。
- 通过 `CompiledGraph + GraphContextBuilder` 允许不同 node 使用不同 prompt/context/tools。
- 用 `ConditionalRoute` 表达多分支路由，例如 done/tools/loop/rounds/direct/plan。
- 为 PlanSolve / Reflection / ReAct+Plan 增加 v2 测试。

### M2: Policy / MCP Provider / Artifact（已完成最小闭环）

已完成：

- `PolicySet` 支持 allow、deny、require approval、risk level 和基础 scope metadata。
- `ToolApprovalResult` 表达 approved、feedback、reason、continue_batch、continue_graph。
- `ToolExecutionOutcome` 成为 executor 的正式返回类型。
- `ToolAuditKind` / `ToolAuditEvent` 补齐 policy decision、approval required、invocation started/completed/failed、tool completed 等事件。
- `MCPToolProvider` 作为 v2 provider 接入 MCP SDK，不包装 v1 `MCPToolManager`。
- `MCPServerConfig` 和 default factory 能连接 existing MCP server modules。
- `ArtifactStore`、`InMemoryArtifactStore`、`Artifact`、`ArtifactRef` 支持大型结果引用。
- `GraphEngine` 将 full artifact 放进 `Run.artifacts`，memory/context 只保留 refs。

保留问题：

- approval 当前是 inline callback；完整暂停/恢复模型应由未来 `HumanApprovalNode` 或 runtime pause 机制承载。
- artifact store 当前是内存实现，未提供文件或远程对象存储。
- audit event 当前是运行时事件流，未做持久化索引。

### M3: ContextBuilder 策略（尚未开始）

目标：把“Memory 不是 Context”真正用起来，避免 FullHistory 成为事实标准。

目标模型：

- 增加 `AdaptiveContextBuilder`：system messages + latest `ItemKind.SUMMARY`（如果存在）+ latest summary 之后的完整 message/tool-observation groups。
- latest summary 是 rolling checkpoint：一个 summary item 语义上覆盖它之前的 memory；它之后的新 message/observation 作为未压缩上下文继续保留。
- adaptive projection 不能按单条 memory item 粗暴截断；assistant tool_calls 与对应 tool observations 必须成组保留，不能产生孤立 tool message。
- 保持 `ContextBuilder` / `AdaptiveContextBuilder` 为纯投影：不调用 LLM、不写 `MemoryStore`，只读取已有 latest summary 和 summary 之后的 groups。
- 增加显式 summary 生成节点，例如 `SummarizeNode` / `MemoryCompactionNode`。该节点可以调用 LLM，产生 step/event/usage，并显式写入新的 `ItemKind.SUMMARY`。
- 增加 `MemoryStore.append_summary()`，让 summary 写入成为明确的 memory 操作。
- 增加 token estimation 和 `TruncationReport` 的真实填充。
- 增加 M3 回归测试，覆盖 adaptive rolling summary 投影、summary 后完整 group 投影、token budget、显式 summary node、ReAct 阈值触发和用户主动 compact。

待规划问题：

- `AdaptiveContextBuilder` 的 API 边界：它应只做纯投影，不拥有 LLM，不隐式写 memory。
- `SummarizeNode` / `MemoryCompactionNode` 如何自然接入 ReAct、PlanSolve、Reflection 等不同 graph：它应是显式节点或维护步骤，而不是 `ContextBuilder.build()` 的副作用。
- ReAct 只应在进入 LLM 前接近 context limit 或收到用户/调用方显式请求时 compact，默认不在每轮回答结束后 compact。
- 支持 tool observation 压缩，例如保留 status/summary/artifact ref/exit_code/duration，而不是完整 text。
- 为 summary 生成设计专用 prompt/context policy：通常输入 latest summary + latest summary 之后已完成的 memory，然后输出新的 rolling summary。

验收标准：

- `AdaptiveContextBuilder` 能区分 message、tool observation、summary、artifact ref projection。
- `AdaptiveContextBuilder` 输出满足 OpenAI tool calling 协议：没有孤立 tool message，也没有缺失对应 tool result 的 assistant tool_calls。
- latest summary 在未压缩原始上下文之前进入消息列表，用于承接被压缩的旧上下文。
- summary 生成是 graph/runtime 中可见的节点或维护步骤，不隐藏在 `ContextBuilder.build()` 里。
- PlanSolve、Reflection 的默认 graph 至少各有一个测试覆盖不同 context policy。

### M4: Typed Event 接到 TUI

目标：让 v2 的 typed event 能被真实 UI 消费，而不是只在 playground 里 print。

要做：

- 新增 `tui/events_v2.py`，按 `EventKind` 渲染。
- 新增 `app/runtime_v2.py` 或 v2 playground 级别的更正式入口。
- 将 `NODE_STARTED`、`NODE_COMPLETED`、`NODE_FAILED`、tool lifecycle、text/reasoning delta 渲染成终端输出。
- 保持 v1 `on_event(phase, event_type, detail)` 不受影响。

### M5: Run 持久化和恢复

目标：让 `Run` 真正成为可存档、可恢复的运行对象。

要做：

- 为 RunState、Step、Event、MemoryItem、ToolObservation、ArtifactRef 定义序列化格式。
- 设计 Run snapshot：当前 node、pending tool calls、memory、artifacts、steps、events。
- 支持从 snapshot 恢复并继续 GraphEngine。
- 处理失败节点恢复：从 failed current_node 重试，还是跳到 fallback。
