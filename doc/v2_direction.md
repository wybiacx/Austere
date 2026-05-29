# V2 Design Direction

本文记录当前项目从学习型 agent framework 继续演进到更正规 runtime 的方向。

当前仓库已经完成了 v1 学习目标：能清楚展示 tool calling loop、流式输出、MCP 工具接入、REPL/TUI、Plan-Solve、Reflection 等基本模式。但如果继续叠加更复杂的 agent 编排，不应该在现有 austere agent 类里继续硬扩展。

v2 的方向已经落到 `core_v2/`：保留 `core/agent/austere_*` 作为 v1/learning baseline，在旁边实现 runtime-first 原型。M0 跑通最小 ReAct；M1 把 PlanSolve、Reflection 落到 `CompiledGraph + GraphEngine + LLMNode + ToolNode + ConditionalRoute` 上；M2 已补齐 tool policy、approval/denial、artifact store、tool audit event 和 v2 MCP provider；M3 已完成 adaptive context + compact 的最小闭环；M4 已把 v2 typed Event 接入独立 Rich TUI，并通过 `austere` CLI（推荐）和 `main.py --v2` 提供独立 v2 ReAct REPL（与 v1 REPL 并存）；M5 已完成本地 run snapshot、node-boundary checkpoint/resume、`/runs` `/save` `/resume` 和 `austere --resume [RUN_ID]`。`austere` 默认启用 MCP host 模式、当前目录 workspace 和 deepseek-v4-pro 模型。

## Current Constraints

### Austere agent 边界过窄

当前 `AustereReAct`、`AusterePlanSolve`、`AustereReflection` 的价值在于极简和可读，但它们更像固定模式 agent，而不是通用编排 runtime。

主要限制：

- phase 固化在 agent 类内部，不容易组合。
- loop、tool policy、memory、event callback 耦合在具体 agent 实现里。
- agent 间通信没有统一协议。
- 缺少任务、步骤、状态机、子 agent、恢复执行等概念。

v2 的原则是：Agent 是 graph/runtime 的薄封装，不是最底层抽象。

### Context、Memory 和 Artifact 需要分开

v1 的 `MemoryBuffer` 同时承担 conversation history、token budget、pruning、system prompt 管理、usage 更新等职责。

v2 已经拆开：

- `MemoryStore` 保存真实记忆项，包括 message、结构化 tool observation 和 artifact ref。
- `ContextBuilder` 在每次 LLM 调用前把 memory 投影成 `ContextWindow`。
- `FullHistoryBuilder` 是通用策略：message 原样进入上下文，tool observation 通过 `to_message()` 投影成 OpenAI tool message。
- `Run.artifacts` 持有 `ArtifactStore`，当前默认是 `InMemoryArtifactStore`。
- tool result 的完整 artifact 内容进入 artifact store；memory/context 只保存 `ArtifactRef` 和 summary，避免大型内容直接塞进上下文。
- graph-aware context policy 位于 `orchestration/context.py`，因为它依赖 `node_id` / `run_id` 这类 graph metadata。

核心原则保持不变：

- Memory 不直接等于 messages。
- ContextBuilder 是可替换策略。
- 大型 tool result 进入 artifact 或 compressed observation，而不是直接塞满上下文。
- 每个 phase/node 后续可以有自己的 context policy。

### Tools 和 MCP 权限模型

M2 已经把工具执行拆成更清晰的策略入口：

- `ToolProvider` 只声明和执行能力。
- `PolicySet` 负责 allow、deny、require approval，并可按 tool/provider/node/risk 匹配。
- `ToolExecutor.execute()` 是 policy、approval、provider invoke 的单一策略入口，返回 `ToolExecutionOutcome`。
- `ToolApprovalResult` 用 `approved`、`feedback`、`reason`、`continue_batch`、`continue_graph` 表达审批结果和控制流。
- `ToolAuditKind` / `ToolAuditEvent` 是 tools 层事件模型；`ToolNode` 负责把它适配成 runtime `EventKind`，避免 tools 层依赖 runtime。
- `MCPToolProvider` 是 v2 provider，直接使用 MCP SDK 连接 server，不从 v1 `core.mcp.client.MCPToolManager` 导入或包装。
- `create_default_mcp_server_configs()` 可用字符串 module path 启动 `core_v2.mcp.servers.*` server；`load_mcp_server_configs()` 可从 JSON 文件加载多个 stdio/streamable-http MCP server，支持 per-server bearer auth、headers、`default_risk` 和 `risk_overrides`；approval/policy 留在 v2 tools 层。
- v2 filesystem server 提供 `update_file(path, old_text, new_text, expected_replacements=1, ...)`，以精确 old/new 文本替换和 unified diff 支持可审查的文件更新；该工具按 `WRITES_FS` 风险进入审批。
- v2 默认 in-process local tools 位于 `core_v2.tools.builtins`，由 `build_local_provider()` 注册，不再从 v1 `core.tools.*` 入口装配。

模型层也已经移入 v2 边界：`core_v2.llm` 拥有 v2 runtime 使用的 `BaseLLM`、`StreamChunk`、`LLMFactory` 和 OpenAI-compatible provider 实现；v1 `core.llm` 继续保留给 learning baseline。

后续仍需要：

- 更完整的 risk/scope/network/filesystem policy schema。
- 可持久化 audit log。
- graph 级暂停/恢复式 human approval。
- artifact store 的文件/对象存储后端。

## V2 Shape

v2 从 runtime 和 node/graph 抽象切入：

```text
Run
  RunState
  MemoryStore
  ArtifactStore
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
  HumanApprovalNode      # future graph-pause model
  SubGraphNode           # future
```

当前已经实现：

- `Run` / `RunState`
- `Step` / `StepOutput` / `Usage`
- `Event` / `EventKind`
- `MemoryStore` / `ContextWindow` / `FullHistoryBuilder`
- `Artifact` / `ArtifactRef` / `ArtifactStore` / `InMemoryArtifactStore`
- `ToolCall` / `ToolInvocation` / `ToolResult` / `ToolObservation`
- `ToolApprovalResult` / `ToolExecutionOutcome` / `ToolAuditKind` / `ToolAuditEvent`
- `ToolProvider` / `LocalToolProvider` / `MCPToolProvider` / `ToolExecutor` / `PolicySet`
- `MCPServerConfig` / `create_default_mcp_server_configs()` / `load_mcp_server_configs()` / `build_mcp_provider()`
- `Graph` / `Edge` / `ConditionalRoute` / `CompiledGraph` / `GraphEngine`
- `ContextGateNode` / `LLMNode` / `ToolNode` / `SummarizeNode`
- `DispatchContextBuilder` / `PolicyContextBuilder` / `NullContextBuilder`
- `build_react_graph()`（含前置 context gate + compact route）
- `build_plan_solve_graph()`
- `build_reflection_graph()`
- `tests/v2/react_playground.py`
- v2 REPL 接入（M5）：`app/cli.py`（`austere` CLI，支持 `--resume [RUN_ID]` 和 `--mcp-config`）、`app/runtime_v2.py` / `app/runners_v2.py` / `app/repl_v2.py`、`tui/v2/*`、`main.py --v2`（legacy，支持 `--resume [RUN_ID]` 和 `--mcp-config`）

## Migration Path

1. 保持 v1 austere agents 的定位：learning baseline 和行为参考，不继续向里面塞复杂编排能力。
2. 在 `core_v2/` 继续完善 runtime-first 原型。
3. M0 已稳定 ReAct 的节点协议、memory/context 投影、tool observation 数据流。
4. M1 已完成 Plan-Solve 和 Reflection 的 graph 组合。
5. M2 已完成 policy、artifact、MCP provider、approval/denial 和 audit event 的最小闭环。
6. M3 已完成 adaptive context + compact 的最小闭环：`AdaptiveHistoryBuilder` 实现 system + latest_summary + 之后全量内容投影；`ContextGateNode` 作为 ReAct 入口在普通 LLM 调用前判断 token threshold 和 `force_compact`；`TokenCounter` 估算 messages + exposed tool schemas；`SummarizeNode` 作为显式 graph 节点生成 summary；`DispatchContextBuilder` + `PolicyContextBuilder` 替代了 `GraphContextBuilder` + `NodeContextPolicy`。
7. M4 已完成 v2 typed Event → TUI 渲染路径 + v2 ReAct REPL 接入：`tui/v2/events.py` 按 `EventKind` 派发渲染到 `DisplayManager` 和 tool renderer 注册表；`tui/v2/display.py` 用 Rich Spinner 替代原始 thinking 内容输出，并用 incremental markdown commit 避免长内容 scrollback 重复；工具展示改为动作块，文件工具调用阶段只把 path 放到标题里，`left_ruled()` 对 wrapped 后每一行都绘制左侧 `▎`；审批面板对 `write_file` 展示完整内容、对 `update_file` 展示完整 diff + before/after、对 `bash` 只展示完整命令，均不显示无关参数；`app/cli.py`（`austere` CLI）和 `app/runtime_v2.py` / `app/runners_v2.py` / `app/repl_v2.py` 装配 v2 ReAct 并启动独立 REPL。
8. M5 已完成 Run 持久化和断点恢复：实现有版本 snapshot、文件后端、节点边界恢复、REPL autosave 和 CLI/REPL resume；仍不承诺 mid-stream / mid-tool exactly-once 恢复。

## M5: Run 持久化和恢复

M5 的目标是让 `Run` 成为可存档、可恢复的运行对象，而不是把当前 Python 对象图做一次 pickle。恢复对象必须能跨进程重建，且 schema 可演进。

### 目标

- 为 `RunState`、`Step`、`Event`、`MemoryItem`、`ToolObservation`、`ToolCall`、`ToolResult`、`ArtifactRef`、`Artifact`、`ContextWindow` 定义稳定序列化格式。
- 新增 `RunSnapshot`，保存 run id、schema version、graph identity、state、memory、artifacts、steps 和 events。
- 新增 `RunStore` 抽象和 `FileRunStore`，以 `~/.austere/<run_id>/snapshot.json` 为默认本地后端，并用 atomic replace 写入。
- 支持从 snapshot 恢复为 `Run`，重新传入同一个 `CompiledGraph` 后继续 `GraphEngine.run()`。
- 明确失败节点恢复策略：默认从 `run.state.current_node` 重试；如果是危险工具的 mid-node 崩溃，后续应进入人工确认，而不是静默重放副作用。

### 非目标

- M5 第一版不序列化 `CompiledGraph`、`Node`、`BaseLLM`、`ToolProvider`、`ToolExecutor` 或 route callable。恢复时由 app/runtime 根据 graph name 和配置重新装配 graph。
- M5 第一版不保证 LLM stream 中途恢复，也不保证 tool invocation 中途崩溃后的 exactly-once 语义。
- M5 第一版不引入远程对象存储；artifact 的文件/对象后端可以在后续阶段扩展。
- `HumanApprovalNode` 可以建立在 M5 的 pause/resume 基础上，但不是 M5a 的前置条件。

### Snapshot 边界

恢复粒度固定为 node boundary：

- node 开始前，`RunState.current_node` 表示即将执行的 node。
- node 成功并完成路由后，`RunState.current_node` 更新为下一 node。
- graph 完成时，`current_node = None` 且 `done = True`。
- node 失败时，`current_node` 保持为失败 node，`done = False`，失败 step 和 `NODE_FAILED` event 进入 snapshot。

这意味着恢复后的默认行为是从 `current_node` 继续。如果失败发生在 `LLMNode`，重试通常是安全的；如果失败发生在 `ToolNode`，尤其是 `WRITES_FS` / `RUNS_CODE` 工具，后续应结合 invocation journal 或 human approval 决定是否重放。

### Schema 形状

Snapshot 顶层建议保持简单：

```json
{
  "schema_version": 1,
  "run_id": "run-id",
  "graph": {"name": "react", "version": 1},
  "created_at": 0.0,
  "updated_at": 0.0,
  "state": {},
  "memory": [],
  "artifacts": [],
  "steps": [],
  "events": []
}
```

`Artifact.content` 和 `ToolResult.data` 都是 `Any`，因此 codec 必须区分 JSON-safe 值和不可序列化值。M5a 的策略是：JSON-safe 值原样保存，bytes 用 base64 保存，其他对象只保存 `repr` / type 标记并在恢复后降级为 `None`。恢复 agent 需要的上下文主要依赖 tool result text、status、metadata 和 artifact ref，因此这种降级不会破坏常规继续执行。

### 分阶段落地

- M5a（已实现）：新增 `core_v2/persistence/`，完成 snapshot codec、`RunStore` / `FileRunStore` 和 round-trip 测试。
- M5b（已实现）：调整 `GraphEngine` 的 checkpoint 语义，使 `current_node` 始终表示下一次要执行的 node；增加 interrupted/resume 回归。
- M5c（已实现）：接入 app 层，支持保存、加载和继续当前 run；v2 REPL 增加 `/runs`、`/save`、`/resume [id|latest]`，`austere` / `main.py --v2` 增加 `--resume [RUN_ID]`，REPL 启用 node-boundary autosave，退出时提示 `You can resume this run with: austere --resume <run_id>`。
- M5d：补危险工具恢复策略，记录 tool invocation journal，为 `HumanApprovalNode` 和 graph pause/resume 打基础。

## When To Create A New Repository

暂时不建议立刻新建仓库。更好的方式是在当前仓库中继续验证 v2。

可以在以下条件出现时再拆新项目：

- v2 public API 已经清晰，且不希望兼容 v1 学习代码。
- README、包结构、测试分层已经明显从 learning project 转向 runtime/project。
- `demo/`、playground、austere agents 对新定位造成负担。
- 计划发布为独立包或长期维护的工具。
- 新项目需要更干净的历史、命名和用户入口。

## Near-term Design Questions

M0/M1/M2 已经回答或部分回答的问题：

- v2 选择轻量 custom graph runtime，而不是直接引入 LangGraph。
- node 间主协议通过 `RunState.pending_tool_calls`、`NodeResult`、`MemoryStore` 和 conditional route 表达。
- tool result 默认先变成结构化 `ToolObservation` 存入 memory，再由 context builder 投影成 message。
- typed event 已经替代 v1 的三字符串 callback。
- `Edge` 保持 direct-only；多分支路由用 `ConditionalRoute`。
- `Graph` 保持拓扑对象；`CompiledGraph` 承载 context builder 和 initial state。
- tool policy/approval/provider invoke 的入口收敛到 `ToolExecutor.execute()`。
- artifact 作为独立 package，完整内容由 `Run.artifacts` 管理，memory/context 只保存 ref。
- v2 MCP provider 与 v1 `MCPToolManager` 解耦。
- `DispatchContextBuilder` + `PolicyContextBuilder` + `NullContextBuilder` 替代 `GraphContextBuilder` + `NodeContextPolicy`：每个 node 持有独立的 `ContextBuilder` 实例，dispatch 按 `node_id` 派发；未注册节点 raise `KeyError`，工具节点显式 `NullContextBuilder()`。
- adaptive context 是 system + latest `ItemKind.SUMMARY` + summary 之后的完整 message/tool-observation group，不做按 item 数截断。
- summary 生成是显式 graph 节点（`SummarizeNode`），调用 LLM、写入 `NodeResult.summary`，由 `GraphEngine._persist_result()` 写入 `MemoryStore.append_summary()`。`AdaptiveHistoryBuilder` 只读取已有 latest summary，不调用 LLM、不隐式写 memory。
- ReAct compact 两种触发方式：token threshold（`TruncationReport.overflow_tokens > 0`，包含 messages 和 exposed tool schemas）和 `force_compact` flag，由入口 `ContextGateNode` 在普通 LLM 调用前判断。默认不在每轮回答结束后 compact。

仍待处理：

- approval/denial 是否需要从 inline callback 升级为 `HumanApprovalNode` 暂停图并支持恢复？
- 多 phase graph 的 context policy 当前绑定在 `CompiledGraph`，后续是否需要更强的 policy schema？
- artifact store 是否增加文件系统或对象存储后端？
- tool audit event 是否需要在 M5 snapshot 之外进一步索引、查询和重放？
- v2 REPL 当前只接 ReAct；PlanSolve / Reflection 何时接入，是否需要新的 graph-aware slash command 模型？
- `austere` CLI 已作为 v2 推荐入口；v1 仍保留 `main.py`。是否需要进一步合并或废弃 v1？
