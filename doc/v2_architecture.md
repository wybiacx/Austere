# v2 架构设计

这篇文档说明 v2 的层次边界和 M1 已经落地的核心抽象。它接在 `doc/v2_direction.md` 后面：

- `v2_direction.md`：v2 想解决什么问题、整体态度是什么。
- 本文：代码如何切层、M1 当前怎么运行、后续扩展边界在哪里。

## 1. v1 中要解决的问题

v2 的设计动机来自 v1 代码里几个具体问题：

- `AustereReAct`、`AusterePlanSolve`、`AustereReflection` 都把非流式和流式流程各写一份，编排逻辑重复。
- Plan-Solve / Reflection 的 phase 被写死成 Python 方法，不容易组合、fallback、统计或恢复。
- `MemoryBuffer` 同时负责消息存储、system prompt、token budget、裁剪和 usage 更新。
- 工具结果在 v1 `ToolRegistry.execute()` 出口被拍平成字符串，结构化信息丢失。
- 工具 approval 只有 `requires_approval: bool`，权限、scope、audit 没有集中模型。
- `agent.run(prompt)` 没有 run id、step trace、typed event、失败 step、恢复点。

v2 不继续扩展大 Agent 类，而是从 runtime、graph、node、context、tools 这些底层抽象开始。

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
tools           Definition / Provider / Policy / Executor / Result / Observation
─────────────────────────
llm             沿用 v1 BaseLLM / LLMFactory
```

当前约束：

- `agents/` 只装配 `CompiledGraph`，不承载运行时主循环。
- `orchestration/` 推进 node，记录 step，更新 run state。
- `context/` 决定 memory 如何投影成一次 LLM call 的上下文。
- `tools/` 负责工具 schema、调用、policy、结果规范化。
- v2 暂时复用 v1 的 `core.llm`，不重写模型层。

## 3. M1 当前实现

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

入口：

- `core_v2/agents/react.py`：`build_react_graph(llm, tool_executor)`
- `core_v2/agents/plan_solve.py`：`build_plan_solve_graph(llm, tool_executor)`
- `core_v2/agents/reflection.py`：`build_reflection_graph(llm, tool_executor, reflection_rounds=2)`
- `core_v2/agents/react_plan_solve.py`：`build_react_plan_solve_graph(llm, tool_executor)`
- `core_v2/orchestration/engine.py`：`GraphEngine.run(graph, run, on_event=...)`
- `tests/v2/`：M0/M1 行为回归
- `tests/v2/react_playground.py`、`tests/v2/react_plan_solve_playground.py`：v2 playground

M1 不做：

- context 压缩
- artifact store
- MCP provider
- 完整 approval/denial 控制流
- `HumanApprovalNode`
- TUI 接入
- Run 持久化和恢复

## 4. Runtime

### Run / RunState

`Run` 是一次运行对象，当前包含：

- `id`
- `memory: MemoryStore`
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

`Event` 是 typed event，包含 `run_id`、`step_id`、`node_id`、`kind`、`payload`、timestamp。`GraphEngine` 在 node start/completed/failed 和 run completed 时发事件，`LLMNode` 和 `ToolNode` 发 streaming/tool lifecycle 事件。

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
| `ToolNode` | 执行 pending tool calls，产出结构化 `ToolObservation` |

`LLMNode` 是唯一的流式装配点，并且不持有 `ToolExecutor`。它只消费 `ContextWindow.messages` 和 `ContextWindow.tools`，工具 schema 暴露由 context policy 决定。

## 6. Context

v2 明确区分 memory 和 context：

- `MemoryStore` 是真实存储。
- `ContextBuilder` 是投影策略。
- `ContextWindow` 是某一次 node/LLM call 实际看到的 messages/tools/token report。

通用 context 层包含 `FullHistoryBuilder`：

- `ItemKind.MESSAGE` 原样进入 messages。
- `ItemKind.TOOL_RESULT` 中的 `ToolObservation` 通过 `to_message()` 投影成 OpenAI tool message。

这保证了 tool result 在 memory 中是结构化对象，但给 LLM 的上下文仍符合 OpenAI tool calling 协议。

M1 的 graph-aware context policy 位于 `orchestration/context.py`，包含 `GraphContextBuilder`、`NodeContextPolicy` 和基于 `node_id` / `run_id` 的 memory helper。它不放在 `context/` 层，避免底层 context 依赖 graph 语义。

## 7. Tools

当前工具层包含：

- `ToolDefinition`
- `RiskLevel`
- `ToolProvider`
- `LocalToolProvider`
- `ToolExecutor`
- `ToolInvocation`
- `ToolCall`
- `ToolResult`
- `ToolObservation`
- `PolicySet`

数据流：

```text
LLM stream chunks
  -> ToolCall
  -> RunState.pending_tool_calls
  -> ToolNode
  -> ToolInvocation
  -> ToolExecutor
  -> ToolResult
  -> ToolObservation
  -> MemoryStore
  -> ContextBuilder projects observation.to_message()
```

`ToolResult` 表示 provider/runtime 执行结果，包含 `status`、`text`、`data`、`artifacts`、`error`、`exit_code`、`duration_ms`、`metadata`。

`ToolObservation` 表示 agent 在一次 tool call 后观察到的内容，包含 `tool_call_id`、`tool_name`、`arguments`、`result`，并知道如何投影为 LLM tool message。

`PolicySet` 当前是 stub：默认 `ALLOW`。完整 policy、approval、audit 是 post-M0 内容。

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
| M3 | ContextBuilder 策略：Recent / Summarizing / compressed tool observations |
| M4 | typed Event 接到 TUI，弃用旧 `on_event` |
| M5 | Run 可持久化、可断点恢复 |
| M6 | SubGraphNode / 把 agent 当工具用 |

M0 的重点是让抽象可运行，而不是实现完整产品能力。后续每一步都应该用测试和 playground 验证抽象是否仍然干净。

### M1: PlanSolve / Reflection Graph 化（已完成）

目标：验证 v2 的组合性，而不是增加新能力。

已完成：

- 新增 `core_v2/agents/plan_solve.py`，用 graph 装配 planner、executor、summarizer。
- 新增 `core_v2/agents/reflection.py`，用 graph 装配 generator、critic、improver。
- 新增 `core_v2/agents/react_plan_solve.py`，由模型按需决定是否引入辅助 plan。
- 通过 `CompiledGraph + GraphContextBuilder` 允许不同 node 使用不同 prompt/context/tools。
- 用 `ConditionalRoute` 表达多分支路由，例如 done/tools/loop/rounds/direct/plan。
- 为 PlanSolve / Reflection / ReAct+Plan 增加 v2 测试。

验收标准：

- PlanSolve 和 Reflection 不需要继承新 Agent 基类，只是返回 `CompiledGraph`。
- 每个 phase 的 node 执行都能产生 Step 和 typed Event。
- phase 组合逻辑主要在 graph 装配处，不能重新出现 v1 那种大段 run/run_stream 复制。

不做：

- 不做持久化。
- 不做复杂 human clarification。
- 不把 v2 接入统一 REPL。

M1 设计决定：

- `LLMNode` 不知道 phase/prompt/tools，只调用 LLM API。
- phase prompt/tools/context policy 放在 `CompiledGraph.context_builder`。
- `Graph` 保持拓扑对象；`CompiledGraph` 承载 context builder 和 initial state。
- `Edge` direct-only；多分支条件用 `ConditionalRoute`。
- phase 产物优先保存在 memory/steps，context helper 按 `node_id` / `run_id` 派生输入。
- route 函数保持无副作用。

### M2: Policy / MCP Provider / Artifact

目标：把工具安全边界和大结果处理从 M0 stub 推进到可扩展模型。

要做：

- 扩展 `PolicySet`：支持 allow、deny、require approval、risk level、scope metadata。
- 设计 approval result：approved、feedback、reason、continue_batch、continue_graph。
- 增加 MCP provider，包装 v1 `MCPToolManager`，但 approval 判断留在 v2 policy 层。
- 增加 `ArtifactStore` 最小接口，用于保存大型 stdout、文件、二进制或结构化数据。
- 让 `ToolResult.artifacts` 从占位字段变成可用引用。
- 补充 tool audit event，例如 policy decision、invocation started/completed。

验收标准：

- provider 只声明和执行能力，不携带 approval policy。
- policy 判断入口只有 `ToolExecutor` 或明确的 policy node。
- 大型 tool output 可以不直接进入 LLM context。
- MCP tool 能通过 v2 `ToolProvider` 接入 ReAct graph。

不做：

- 不实现完整 UI approval。
- 不做数据库或远程对象存储。
- 不让 MCP server 成为 trust boundary。

主要设计问题：

- approval 是在 `ToolExecutor` inline 等待，还是拆成 `HumanApprovalNode`？
- `ToolExecutionOutcome` 是否需要成为正式类型？
- artifact store 默认用内存还是 workspace 文件？

### M3: ContextBuilder 策略

目标：把“Memory 不是 Context”真正用起来，避免 FullHistory 成为事实标准。

要做：

- 增加 `RecentBuilder`：system + 最近 N 条 message/observation。
- 增加 summarizing builder 的接口和最小实现。
- 支持 tool observation 压缩，例如保留 status/summary/artifact ref，而不是完整 text。
- 增加 token estimation 和 `TruncationReport` 的真实填充。
- 支持 node-level context policy：不同 node 可以使用不同 builder。

验收标准：

- 裁剪发生在 LLM 请求发出前，而不是 usage 返回后。
- ContextBuilder 能区分 message、tool observation、summary、artifact。
- ReAct、PlanSolve、Reflection 至少各有一个测试覆盖不同 context policy。

不做：

- 不引入向量数据库。
- 不做长期记忆。
- 不做复杂 retrieval ranking。

主要设计问题：

- token counter 放在 context 层还是 LLM adapter 层？
- summary 写回 MemoryStore 的 ItemKind 是 `SUMMARY` 还是普通 message？
- builder 选择由 GraphEngine、Node，还是 Graph 配置决定？

### M4: Typed Event 接到 TUI

目标：让 v2 的 typed event 能被真实 UI 消费，而不是只在 playground 里 print。

要做：

- 新增 `tui/events_v2.py`，按 `EventKind` 渲染。
- 新增 `app/runtime_v2.py` 或 v2 playground 级别的更正式入口。
- 将 `NODE_STARTED`、`NODE_COMPLETED`、`NODE_FAILED`、tool lifecycle、text/reasoning delta 渲染成终端输出。
- 保持 v1 `on_event(phase, event_type, detail)` 不受影响。

验收标准：

- v2 ReAct 可以在一个独立入口中交互运行。
- typed event 渲染不需要转换回 v1 三字符串协议。
- node failure 和 tool observation 能在 UI 中清楚显示。

不做：

- 不立刻替换 `main.py` 默认 REPL。
- 不要求 PlanSolve/Reflection v2 全部接入。

主要设计问题：

- Event 继续走 callback，还是升级为 async iterator / queue？
- 多消费者事件流是否需要背压？
- UI 是否显示 Step 边界，还是只显示用户可见内容？

### M5: Run 持久化和恢复

目标：让 `Run` 真正成为可存档、可恢复的运行对象。

要做：

- 为 RunState、Step、Event、MemoryItem、ToolObservation 定义序列化格式。
- 设计 Run snapshot：当前 node、pending tool calls、memory、steps、events。
- 支持从 snapshot 恢复并继续 GraphEngine。
- 处理失败节点恢复：从 failed current_node 重试，还是跳到 fallback。

验收标准：

- 一个 ReAct run 可以在 tool call 前后保存并恢复。
- failed run 可以保留失败 step 和错误信息。
- 序列化格式不依赖 Python 对象 repr。

不做：

- 不强制上数据库。
- 不做分布式调度。
- 不做长期任务队列。

主要设计问题：

- JSON schema 是否需要版本号？
- artifact 引用如何跨进程恢复？
- LLM/tool provider 的运行时对象如何从配置重建？

### M6: SubGraph / Agent-as-Tool

目标：支持把一段 graph 当作 node 或 tool 嵌入另一段 graph。

要做：

- 增加 `SubGraphNode`，运行子 graph 并返回结构化结果。
- 定义 parent/child Run 关系。
- 设计子 graph memory 是共享、复制，还是单独 store。
- 支持把 graph 包装成 tool definition，进入 `ToolProvider`。

验收标准：

- 一个 parent graph 能调用一个 child graph，并在 Step trace 中保留层级关系。
- 子 graph 的 final output 能作为 parent 的 observation 或 message 使用。
- agent-as-tool 不破坏 policy 和 context 边界。

不做：

- 不做复杂多 agent 调度框架。
- 不引入外部 scheduler。

主要设计问题：

- child run events 是否冒泡到 parent event stream？
- parent/child memory 如何隔离敏感信息？
- 子 graph failure 如何映射成 parent node failure 或 tool result？

## 11. 当前开放问题

- approval/denial 的正式模型放在 `ToolExecutor`、`ToolNode`，还是 `HumanApprovalNode`？
- `RunState.data` 是否保留为 escape hatch，还是尽快替换成 typed state patch？
- `CompiledGraph.context_builder` 是否需要升级成更正式的 policy schema？
- `ToolResult.artifacts` 的第一种真实 backend 选内存还是文件？
- v2 何时接入 `app/` 和 `tui/`，以及是否需要 `main.py --v2`？
