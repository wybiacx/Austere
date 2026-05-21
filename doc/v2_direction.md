# V2 Design Direction

本文记录当前项目从学习型 agent framework 继续演进到更正规 runtime 的方向。

当前仓库已经完成了 v1 学习目标：能清楚展示 tool calling loop、流式输出、MCP 工具接入、REPL/TUI、Plan-Solve、Reflection 等基本模式。但如果继续叠加更复杂的 agent 编排，不应该在现有 austere agent 类里继续硬扩展。

v2 的方向已经落到 `core_v2/`：保留 `core/agent/austere_*` 作为 v1/learning baseline，在旁边实现 runtime-first 原型。M0 已经能跑通最小 ReAct；M1 已经把 PlanSolve、Reflection、以及 ReAct 主/Plan 辅助的 hybrid graph 落到 `CompiledGraph + GraphEngine + LLMNode + ToolNode + ConditionalRoute` 上，并用 `tests/v2/` 固定基础行为。

## Current Constraints

### Austere agent 边界过窄

当前 `AustereReAct`、`AusterePlanSolve`、`AustereReflection` 的价值在于极简和可读，但它们更像固定模式 agent，而不是通用编排 runtime。

主要限制：

- phase 固化在 agent 类内部，不容易组合。
- loop、tool policy、memory、event callback 耦合在具体 agent 实现里。
- agent 间通信没有统一协议。
- 缺少任务、步骤、状态机、子 agent、恢复执行等概念。

v2 的原则是：Agent 是 graph/runtime 的薄封装，不是最底层抽象。

### Context 和 Memory 需要分开

v1 的 `MemoryBuffer` 同时承担 conversation history、token budget、pruning、system prompt 管理、usage 更新等职责。

v2 已经拆开：

- `MemoryStore` 保存真实记忆项，包括 message 和结构化 tool observation。
- `ContextBuilder` 在每次 LLM 调用前把 memory 投影成 `ContextWindow`。
- `FullHistoryBuilder` 是通用策略：message 原样进入上下文，tool observation 通过 `to_message()` 投影成 OpenAI tool message。
- M1 的 graph-aware context policy 位于 `orchestration/context.py`，因为它依赖 `node_id` / `run_id` 这类 graph metadata。

核心原则保持不变：

- Memory 不直接等于 messages。
- ContextBuilder 是可替换策略。
- 大型 tool result 后续应进入 artifact 或 compressed observation，而不是直接塞满上下文。
- 每个 phase/node 后续可以有自己的 context policy。

### Tools 和 MCP 权限模型仍需继续演进

M0/M1 已经把工具执行拆成 `ToolProvider`、`ToolExecutor`、`PolicySet`、`ToolInvocation`、`ToolResult`、`ToolObservation`，但权限模型仍是最小版。

当前状态：

- `PolicySet` 只实现默认 `ALLOW`。
- `ToolExecutor` 统一负责 policy check 和 provider invoke。
- `LocalToolProvider` 是当前唯一 provider。
- approval/denial 的完整控制流暂不属于 M0，后续应通过结构化 approval result 或 `HumanApprovalNode` 处理。

后续仍需要：

- 细粒度 risk/scope/network/filesystem policy。
- 结构化 audit log。
- MCP provider，把 MCP 当能力来源，而不是天然可信执行者。
- approval/denial 的图暂停、反馈、恢复语义。

## V2 Shape

v2 从 runtime 和 node/graph 抽象切入：

```text
Run
  RunState
  MemoryStore
  Step[]
  Events

Graph
  Node
  Edge
  ConditionalRoute
  CompiledGraph
  GraphEngine

Node
  LLMNode
  ToolNode
  RouterNode
  HumanApprovalNode      # post-M0
  SubGraphNode           # post-M0
```

当前已经实现：

- `Run` / `RunState`
- `Step` / `StepOutput` / `Usage`
- `Event` / `EventKind`
- `MemoryStore` / `ContextWindow` / `FullHistoryBuilder`
- `ToolCall` / `ToolInvocation` / `ToolResult` / `ToolObservation`
- `ToolProvider` / `LocalToolProvider` / `ToolExecutor` / `PolicySet`
- `Graph` / `Edge` / `ConditionalRoute` / `CompiledGraph` / `GraphEngine`
- `LLMNode` / `ToolNode` / `RouterNode`
- `build_react_graph()`
- `build_plan_solve_graph()`
- `build_reflection_graph()`
- `build_react_plan_solve_graph()`
- `tests/v2/react_playground.py`
- `tests/v2/react_plan_solve_playground.py`

## Migration Path

1. 保持 v1 austere agents 的定位：learning baseline 和行为参考，不继续向里面塞复杂编排能力。
2. 在 `core_v2/` 继续完善 runtime-first 原型。
3. 以 M0 为基线，让 ReAct 的节点协议、memory/context 投影、tool observation 数据流稳定。
4. M1 已完成 Plan-Solve 和 Reflection 的 graph 组合，并新增 ReAct 主/按需 Plan 辅助的 hybrid graph。
5. M2 补齐 policy、artifact、MCP provider、approval/denial 语义。
6. M3 以后再考虑更完整的 context 策略、TUI 接入、Run 持久化、断点恢复和是否拆独立仓库。

## When To Create A New Repository

暂时不建议立刻新建仓库。更好的方式是在当前仓库中继续验证 v2。

可以在以下条件出现时再拆新项目：

- v2 public API 已经清晰，且不希望兼容 v1 学习代码。
- README、包结构、测试分层已经明显从 learning project 转向 runtime/project。
- `demo/`、playground、austere agents 对新定位造成负担。
- 计划发布为独立包或长期维护的工具。
- 新项目需要更干净的历史、命名和用户入口。

## Near-term Design Questions

M0/M1 已经回答或部分回答的问题：

- v2 选择轻量 custom graph runtime，而不是直接引入 LangGraph。
- node 间主协议先通过 `RunState.pending_tool_calls`、`NodeResult`、`MemoryStore` 和 conditional route 表达。
- tool result 默认先变成结构化 `ToolObservation` 存入 memory，再由 context builder 投影成 message。
- typed event 已经替代 v1 的三字符串 callback。
- `Edge` 保持 direct-only；多分支路由用 `ConditionalRoute`。
- `Graph` 保持拓扑对象；`CompiledGraph` 承载 context builder 和 initial state。

仍待处理：

- approval/denial 是 inline 异步等待，还是进入 `HumanApprovalNode` 暂停图？
- 多 phase graph 的 context policy 当前绑定在 `CompiledGraph`，后续是否需要更强的 policy schema？
- artifact store 使用内存、文件，还是对象存储？
- MCP provider 的 trust boundary 和 policy 配置格式如何落地？
