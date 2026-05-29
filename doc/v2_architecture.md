# v2 架构设计

这篇文档说明 v2 的层次边界和 M2-M5 已经落地的核心抽象。它接在 `doc/v2_direction.md` 后面：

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
app / tui                              # v1 REPL/TUI；v2 ReAct 通过 app/*_v2.py 接入（M5）
─────────────────────────
agents          预置 compiled graph 的薄壳
─────────────────────────
orchestration   Graph / CompiledGraph / Node / GraphEngine
─────────────────────────
runtime         Run / RunState / Step / Event
─────────────────────────
persistence     RunSnapshot / RunStore / FileRunStore / JSON codec
─────────────────────────
context         MemoryStore / ContextBuilder / ContextWindow
─────────────────────────
artifacts       Artifact / ArtifactRef / ArtifactStore
─────────────────────────
tools           Definition / Provider / Policy / Executor / Result / Observation
─────────────────────────
llm             core_v2 自有 BaseLLM / LLMFactory / OpenAI-compatible providers
```

当前约束：

- `agents/` 只装配 `CompiledGraph`，不承载运行时主循环。
- `orchestration/` 推进 node，记录 step，更新 run state。
- `context/` 决定 memory 如何投影成一次 LLM call 的上下文。
- `artifacts/` 管理 run-scoped 大结果和引用，不依赖 graph 或 provider。
- `persistence/` 管理 run snapshot、schema-versioned codec 和本地文件后端，不序列化 graph/LLM/provider/executor。
- `tools/` 负责工具 schema、调用、policy、approval、audit、结果规范化。
- v2 拥有 `core_v2.llm` 模型层实现；v1 的 `core.llm` 继续作为 learning baseline 保留。
- v2 MCP provider 不导入 v1 `MCPToolManager`；默认启动 `core_v2.mcp.servers.*` 作为子进程入口。

## 3. 当前实现

M0 跑通了最小 ReAct：

```text
LLMNode -> ToolNode -> LLMNode
```

M1 在此基础上新增了状态图组合：

```text
PlanSolve:  planner -> executor <-> executor_tools -> summarizer
Reflection: generator <-> generator_tools -> critic -> improver <-> improver_tools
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
- `core_v2/llm/`：v2 自有 `BaseLLM` / `LLMFactory` / OpenAI-compatible provider 实现
- `core_v2/tools/builtins/`：v2 local calculator / get_current_time / text/json/date/hash helper tools 及 `build_local_provider()`
- `core_v2/tools/providers/mcp.py`：`MCPToolProvider`
- `core_v2/tools/providers/mcp_config.py`：v2 MCP server config factory
- `core_v2/mcp/servers/`：v2 safe / filesystem / bash MCP server module entrypoints
- `tests/v2/`：M0-M5 行为回归
- `tests/v2/react_playground.py`：v2 playground

当前仍不做：

- `HumanApprovalNode` 暂停/恢复
- artifact 的文件/对象存储后端
- PlanSolve / Reflection 接入当前 REPL
- tool invocation journal 和危险工具 mid-invocation exactly-once 恢复

M3 已完成：adaptive context projection (`AdaptiveHistoryBuilder`)、显式 summary 节点 (`SummarizeNode`)、ReAct 前置 context gate（messages + tools schema token threshold + force_compact）、`DispatchContextBuilder` + `PolicyContextBuilder` 替代旧的 `GraphContextBuilder` + `NodeContextPolicy`。

M4 已完成：v2 typed Event → TUI 渲染路径（基于 Rich 的独立 `tui/v2/*` 模块，与 v1 `tui/*` 完全解耦），v2 ReAct 通过 `austere` CLI（推荐）和 `main.py --v2` 以独立 REPL 接入 app 层（`app/cli.py` / `app/runtime_v2.py` / `app/runners_v2.py` / `app/repl_v2.py`）。当前 v1/v2 交互入口都只保留 ReAct。详见 §10 「M4: Typed Event 接到 TUI」。

M5 已完成：Run 持久化和 node-boundary 恢复。`core_v2/persistence/` 提供 `RunSnapshot`、`snapshot_run()` / `restore_run()`、`RunStore` / `FileRunStore`；`GraphEngine.run(checkpoint=...)` 在节点边界保存，`RunState.current_node` 统一表示下一次要执行的节点；v2 REPL 增加 `/runs`、`/save`、`/resume [id|latest]`，`austere` 和 `main.py --v2` 增加 `--resume [RUN_ID]`。详见 §11 「M5: Run 持久化和恢复」。

## 4. Runtime

### Run / RunState

`Run` 是一次运行对象，当前包含：

- `id`
- `memory: MemoryStore`
- `artifacts: ArtifactStore`
- `state: RunState`
- `events: list[Event]`

`RunState` 当前包含：

- `iteration`
- `steps`
- `current_node`
- `done`
- `pending_tool_calls: list[ToolCall]`
- `data`

`pending_tool_calls` 是 LLM node 和 tool node 之间的显式协议。`LLMNode` 产出 tool calls 后由 `GraphEngine` 写入；`ConditionalRoute` 根据它决定是否路由到 `ToolNode`；`ToolNode` 完成 observations 后由 `GraphEngine` 清空。

`data` 承载 `force_compact`、`cancel_reason` 等控制信号，不再用于 ReAct tool call 主路径。

### Step / Event

`Step` 记录一次 node 执行：

- 输入的 `ContextWindow`
- 输出的 `StepOutput`
- usage
- duration
- 该 step 内产生的 events

`StepOutput` 当前包含文本、reasoning、reasoning_details、outcome、error、tool calls、tool observations。

`Event` 是 typed event，包含 `run_id`、`step_id`、`node_id`、`kind`、`payload`、timestamp。`GraphEngine` 在 node start/completed/failed 和 run completed 时发事件，`LLMNode` 发 streaming 事件，`ToolNode` 发 tool lifecycle 和从 tools audit 适配来的事件。

M2 新增的 runtime event kind 包括：

- `POLICY_DECIDED`
- `TOOL_INVOCATION_STARTED`
- `TOOL_INVOCATION_COMPLETED`
- `TOOL_INVOCATION_FAILED`

失败路径：`GraphEngine._run_node()` 捕获 node 异常，发 `NODE_FAILED`，记录一个带 `StepOutput.error` 的失败 step，并保持 `RunState.current_node` 指向失败节点，然后重新抛出原异常。所有 runtime events 会追加到 `Run.events`，用于 snapshot replay。

## 4.5 Persistence

`core_v2/persistence/` 是 M5 的持久化边界：

- `RunSnapshot` 保存 schema version、run id、graph identity、state、memory、artifacts、steps 和 events。
- `snapshot_run(run, graph_name=...)` 将运行对象投影为 JSON-safe snapshot；`restore_run(snapshot)` 跨进程重建 `Run`。
- `RunStore` 是后端协议；`FileRunStore` 默认写入 `~/.austere/<run_id>/snapshot.json`，并用 atomic replace 避免半写入。
- codec 对 JSON-safe 值原样保存，对 bytes 做 base64；对不可序列化对象只保存 type/repr metadata，恢复时降级为 `None`，避免把 Python 对象图或 provider 实例写进 snapshot。

M5 不序列化 `CompiledGraph`、`Node`、`BaseLLM`、`ToolProvider`、`ToolExecutor` 或 route callable。恢复时由 app/runtime 根据 graph name 和当前配置重新装配 graph，再把恢复出来的 `Run` 交给 `GraphEngine.run()`。

snapshot 顶层 `events` 字段只保存 graph-level events（`step_id == ""`，如 `RUN_COMPLETED`）；node 内 events 留在各自 `Step.events` 中，避免随节点数线性翻倍写盘。`restore_run()` 用 `step_id` 是否为空区分新旧快照：新格式从 `step.events + 顶层 events` 重建 `Run.events`；老格式（顶层包含 step-scoped events）直接采用作为权威值，保证向后兼容不会重复事件。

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
- 按 `ConditionalRoute`、direct `Edge` 的顺序选择下一节点。node 可通过 `NodeResult.stop` 提前终止 run。
- 在 node boundary 调用可选 `checkpoint(run)` callback，供 app 层 autosave。

`RunState.current_node` 是恢复协议的一部分：node 开始前表示即将执行的 node；node 成功并完成路由后更新为下一 node；graph 完成时为 `None` 且 `done=True`；node 失败时保留失败 node 且 `done=False`。因此恢复默认从 `current_node` 继续，已完成 run 不会重新执行。

### Nodes

当前内置 node：

| Node | 作用 |
|---|---|
| `ContextGateNode` | ReAct 入口节点，检查即将给 `LLMNode` 的 `ContextWindow` 是否 overflow 或被 `force_compact` 强制 compact，不调用 LLM |
| `LLMNode` | 调用 `generate_stream()`，统一装配 text/reasoning/tool call chunks，可选 `outcome_extractor` 提取结构化 outcome 供 `ConditionalRoute` 使用 |
| `ToolNode` | 消费 pending tool calls，委托 `ToolExecutor.execute()`，产出结构化 `ToolObservation` |
| `SummarizeNode` | (M3) 调用 LLM 生成 conversation summary，返回 `NodeResult.summary`，由 `AdaptiveHistoryBuilder` 在 compact 模式下提供 context |

`ContextGateNode` 让 compact 成为普通 LLM 调用前的保护节点，而不是 LLM 调用后的事后路由。它依赖 graph-level `DispatchContextBuilder` 为 `gate` 和 `llm` 绑定同一个 context policy；其 token threshold 来自 `ContextWindow.truncation_report`，当前估算包含 messages 和 exposed tool schemas。

`LLMNode` 是唯一的流式装配点，并且不持有 `ToolExecutor`。它只消费 `ContextWindow.messages` 和 `ContextWindow.tools`，工具 schema 暴露由 context policy 决定。

`ToolNode` 不实现 policy 或 provider 策略。它只负责 node 层职责：解析参数、构造 `ToolInvocation`、调用 executor、适配 audit event、处理 batch/graph continue 标志，以及为非法 JSON 或被取消的剩余工具调用生成协议一致的 observation。

`SummarizeNode` 调用 LLM 生成压缩后的 summary 文本；`GraphEngine._persist_result()` 检测到 `NodeResult.summary` 非空后调用 `MemoryStore.append_summary()` 写入 `ItemKind.SUMMARY`。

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

graph-aware context policy 位于 `orchestration/context.py`，包含 `DispatchContextBuilder`（按 `node_id` 派发到 per-node `ContextBuilder`，未注册节点且无 `default` 时抛 `KeyError`）、`PolicyContextBuilder`（`build_messages` 回调适配器）、`NullContextBuilder`（显式声明"无 context 需求"，供 `ToolNode` 等节点注册），以及基于 `node_id` / `run_id` 的 memory helper。它不放在 `context/` 层，避免底层 context 依赖 graph 语义。M3 新增 `AdaptiveHistoryBuilder`（`context/builders/adaptive.py`）实现 system + latest_summary + 之后全量内容投影。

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

默认 local tools 已收在 `core_v2.tools.builtins`：calculator、get_current_time、text_count、regex_match、json_parse、date_math、hash_text 及 `build_local_provider()`。这让 `app/runtime_v2.py` 和 v2 playground 不再从 v1 `core.tools.*` 装配工具。

v2 MCP filesystem server 目前暴露 `read_file`、`write_file`、`update_file`、`list_directory`、`grep`、`file_info`。其中 `update_file(path, old_text, new_text, expected_replacements=1, ...)` 是面向 review 的精确更新工具：只有 `old_text` 的非重叠匹配次数等于 `expected_replacements` 时才写入文件，否则返回错误且不修改文件；成功时返回 unified diff。默认 policy 把 `update_file` 标记为 `WRITES_FS`，因此和 `write_file` 一样进入审批。

v2 MCP bash server 暴露 `run_bash`，支持 sandbox/host 双模式。sandbox 模式在独立临时目录（`tempfile.mkdtemp`）中运行，具有 tight resource limits（CPU 60s、memory 512MB、fd 256）、网络 namespace 隔离（`unshare --net`，阻止任何网络外联）和进程组控制（`os.setpgrp` + `os.killpg`，超时时全组终止不留孤儿进程），禁止绝对路径和 tilde 路径；启动时若 `unshare` 不可用（macOS、最小化容器镜像）会立刻 `sys.exit(1)`，不会静默降级。host 模式在 workspace 目录运行，并将 `HOME`/`TMPDIR` 强制映射到 workspace，具有宽松 limits（CPU 300s、memory 4GB、fd 1024）和进程组控制，绝对路径需落在 workspace 内。两种模式均包含：命令 blocklist（覆盖破坏性文件系统操作、提权、系统控制、信号杀进程、防火墙、网络外联/下载器、fork bomb、挂载、以及 `xargs / base64 -d / xxd -r / bash -c / sh -c / python -c / perl -e / node -e / eval` 等间接执行与解码通道）、敏感环境变量过滤（子串匹配 API key/token/secret/password/credential/DSN/connection string 等模式 + 精确匹配 `DATABASE_URL`/`REDIS_URL`/`SENTRY_DSN` 等常见连接串变量）、`rm` 目标安全检查（禁止通配符、禁止删除 workspace 根目录/当前目录/父目录/根目录）、路径穿越防护（禁止 `..`、tilde 和 `$...` shell 变量展开）、safe path 白名单（`/dev/null`、`/dev/std{in,out,err}`、`/proc/self/fd/` 等无害设备路径可正常访问）、50K 字符输出截断、默认 30s 超时（最大 sandbox 120s / host 600s）、以及 `umask 0o077`。支持 `--minimal-env`（仅继承白名单环境变量）和 `--env-allow`（额外放行指定变量）CLI 参数。默认 policy 将其标记为 `RUNS_CODE | DANGEROUS`，因此进入审批。

#### Sandbox 威胁模型与硬化路线

当前 sandbox 模式的边界**只是「网络 + 临时 cwd + 资源 + 静态命令检查」**，**不包括文件系统隔离**。`unshare --net` 只切网络 namespace，`tempfile.mkdtemp` 只是把 cwd / `HOME` / `TMPDIR` 重定向到临时目录——subprocess 仍然能用绝对路径（如果绕过 path guard）读到主机的 `/etc/passwd`、`~/.ssh/id_rsa` 等。Path guard 用 `_ABS_PATH_RE` + `shlex.split` 做**静态字符串扫描**，无法穿透 `shell=True` 后的 shell 运行时语义。已验证的两类绕过手段：

1. **编码隐藏字面量**：`printf "\x2fetc\x2fpasswd" | xargs cat` —— `/` 以 hex 形式写入，静态扫描看不到绝对路径，`xargs` 把 printf stdout 转成 `cat` 的参数。
2. **解码再 pipe 到 shell**：`echo Y2F0IC9ldGMvcGFzc3dk | base64 -d | sh` —— 命令以 base64 形式传入，运行时解码后由 `sh` 执行。

**已采取的应对（方案 A，落地于 commit）**：扩展 blocklist 拦截「字符串→命令」的常见通道（`xargs / base64 -d / xxd -r / bash -c / sh -c / zsh -c / python -c / python3 -c / perl -e / perl -E / ruby -e / node -e / node -p / node --eval / eval`）。这能拦下已知 PoC，但**不关闭整个攻击面**——攻击者只要找到任意能把字符串转成命令并跨进程边界的工具（FIFO + nohup、tmux send-keys、写文件后 source 等），blocklist 就需要继续扩展。属于治标，不治本。

**长期方向（方案 C，尚未实现）**：sandbox 模式真正落实**文件系统隔离**。Linux 下用 `unshare --mount --pid --net` 同时切三个 namespace，再用 `pivot_root` 或 `chroot` 把临时目录作为新根，仅 bind-mount 必要的只读路径（`/bin`、`/usr`、Python 运行时）。这样即使 LLM 学会任何新型间接执行手段，subprocess 在 fs 层面也无法触及 workspace 之外的文件。落地需要：

- 在容器/Linux 主机检测 mount namespace 支持，缺失时拒绝启动 sandbox（与现行 `unshare --net` 检测保持一致语义）。
- 设计 bind-mount 白名单（解释器、库、用户数据），并通过 CLI 参数允许扩展。
- 处理 fork 子进程在 PID namespace 内的 reap 行为，避免 zombie。

macOS 没有 mount namespace 等价物，sandbox 模式将继续受 OS 平台限制（与 `unshare --net` 同样的局限）。host 模式不受方案 C 影响——它本来就承诺 workspace 边界、不承诺命令安全，由 policy + approval 负责守住边界。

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

`MCPToolProvider` 是 v2 provider，直接使用 MCP SDK 的 stdio client 和 `ClientSession`，同时支持 streamable-http transport：

- `connect()` 按 server config 的 `transport` 字段分支：stdio 走 `StdioServerParameters` + `stdio_client`；streamable-http 走 `streamable_http_client` + 可选的 `httpx.AsyncClient`（携带 `headers` 注入 auth）。HTTP 连接前先做 pre-flight initialize，确保 401/连接拒绝等错误直接在 connect 阶段以清晰的 `RuntimeError` 暴露，不会被 MCP SDK 内部背景任务的 `ExceptionGroup` 淹没。
- `schemas()` 输出 OpenAI function-calling schema。
- `invoke()` 通过 MCP session 调用工具并返回 `ToolResult`。
- `close()` 关闭所有 session 和 httpx client 资源。

`MCPServerConfig` 是 frozen dataclass，支持两种 transport 的统一配置：`name`、`command`/`args`/`env`/`cwd`（stdio）、`transport`、`url`、`headers`（streamable-http）、`auth` 解析后的 headers、`default_risk`、`risk_overrides`。`create_default_mcp_server_configs()` 生成 stdio 本地 server 配置；`load_mcp_server_configs()` 从 JSON 配置文件加载多个 stdio/streamable-http server，每个 server 可独立设置 bearer `token_env`、headers 和默认风险。`from_mapping()` 兼容 JSON/dict 配置反序列化，支持两种 transport 混合使用。

默认配置通过字符串 module path 启动 `core_v2.mcp.servers.safe_server`、`filesystem_server`、`bash_server`，并转发 `TAVILY_API_KEY`。v2 不导入 v1 `MCPToolManager`，approval 也不由 provider 携带。

`core_v2.mcp.servers.*` 是 v2 默认 MCP server entrypoints；v1 的 `core/mcp/servers/` 继续服务 v1 MCP 路径和现有学习代码。

## 8. Agent Thin Shell

`core_v2/agents/*.py` 只负责装配 compiled graph：

```text
react:            gate -> [llm|compact], llm -> [tools|END], tools/compact -> gate
plan_solve:       planner -> executor <-> tools -> summarizer
reflection:       generator <-> tools -> critic -> improver <-> tools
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
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider openrouter
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider local --model Qwen3.6-27B
```

playground 使用 `MemoryStore + GraphEngine + build_react_graph`，不是 v1 austere agent。

## 10. 后续阶段路线图

| 阶段 | 内容 |
|---|---|
| M0 | runtime + graph engine + LLMNode / ToolNode + ReAct 跑通 |
| M1 | PlanSolve / Reflection 改写成 Graph，验证组合性 |
| M2 | PolicySet 规则、MCP provider、ArtifactStore、approval/denial 语义 |
| M3 | ContextBuilder 策略：AdaptiveHistoryBuilder / ContextGateNode / SummarizeNode / compact route（最小闭环已完成） |
| M4 | typed Event 接到 TUI，最小接入 v2 ReAct（已完成） |
| M5 | Run 可持久化、可断点恢复（M5a-M5c 已完成；M5d 危险工具 journal 待做） |
| M6 | SubGraphNode / 把 agent 当工具用 |

M0/M1/M2 的重点是让 runtime/tool/artifact 抽象可运行并保持分层干净。M3 已完成最小 compact 闭环，M4 已完成 v2 ReAct 的最小 TUI 接入及 `austere` CLI 入口，M5 已完成本地 run snapshot、autosave 和 node-boundary resume。后续应继续规划 rolling summary、context budget 精度、更多 graph 的 compact 支持，以及危险工具恢复策略。

### M1: PlanSolve / Reflection Graph 化（已完成）

已完成：

- 新增 `core_v2/agents/plan_solve.py`，用 graph 装配 planner、executor、summarizer。
- 新增 `core_v2/agents/reflection.py`，用 graph 装配 generator、critic、improver。
- 通过 `CompiledGraph + GraphContextBuilder` 允许不同 node 使用不同 prompt/context/tools。
- 用 `ConditionalRoute` 表达多分支路由，例如 done/tools/loop/rounds/direct/plan。
- 为 PlanSolve / Reflection 增加 v2 测试。

### M2: Policy / MCP Provider / Artifact（已完成最小闭环）

已完成：

- `PolicySet` 支持 allow、deny、require approval、risk level 和基础 scope metadata。
- `ToolApprovalResult` 表达 approved、feedback、reason、continue_batch、continue_graph。
- `ToolExecutionOutcome` 成为 executor 的正式返回类型。
- `ToolAuditKind` / `ToolAuditEvent` 补齐 policy decision、approval required、invocation started/completed/failed、tool completed 等事件。
- `MCPToolProvider` 作为 v2 provider 接入 MCP SDK，不包装 v1 `MCPToolManager`。
- `MCPServerConfig` 和 default factory 能连接 `core_v2.mcp.servers.*` server modules。
- `ArtifactStore`、`InMemoryArtifactStore`、`Artifact`、`ArtifactRef` 支持大型结果引用。
- `GraphEngine` 将 full artifact 放进 `Run.artifacts`，memory/context 只保留 refs。

保留问题：

- approval 当前是 inline callback；完整暂停/恢复模型应由未来 `HumanApprovalNode` 或 runtime pause 机制承载。
- artifact store 当前是内存实现，未提供文件或远程对象存储。
- audit event 当前会随 `Run.events` 持久化，但未做独立索引或查询接口。

### M3: ContextBuilder 策略（最小闭环已完成）

目标：把”Memory 不是 Context”真正用起来，避免 FullHistory 成为事实标准。

已实现：

- `AdaptiveHistoryBuilder`：system messages + latest `ItemKind.SUMMARY`（如果存在）+ latest summary 之后的完整 message/tool-observation groups。纯投影，不调用 LLM，不隐式写 memory。compact 模式下通过 `_flatten_items()` 将 history 转为纯文本。
- `ContextGateNode`：作为 ReAct graph 入口，先检查 `llm` 将要看到的 `ContextWindow`，在普通 LLM 调用前触发 compact。
- `SummarizeNode`：显式 graph 节点，调用 LLM 生成 summary，返回 `NodeResult.summary`。`GraphEngine._persist_result()` 调用 `MemoryStore.append_summary()` 写入。
- `MemoryStore.append_summary()` / `latest_summary()` / `items_after()`：summary 写入和查询。
- `TokenCounter` / `TiktokenCounter`：token 计数，`TruncationReport` 真实填充；计数输入包含 messages 和 exposed tool schemas。
- ReAct compact route：两种触发方式 — token threshold (`TruncationReport.overflow_tokens > 0`) 和 `force_compact` flag，均由入口 `ContextGateNode` 在普通 LLM 调用前判断。
- `DispatchContextBuilder` + `PolicyContextBuilder` + `NullContextBuilder` 替代 `GraphContextBuilder` + `NodeContextPolicy`：每个 node 持有独立 `ContextBuilder` 实例；未注册节点 raise `KeyError`，工具节点显式 `NullContextBuilder()`。
- `COMPACT_SYSTEM_PROMPT` + `COMPACT_TASK_MESSAGE`：compact 节点的专用 prompt。
- M3 回归测试覆盖 adaptive projection、summary node、force_compact、auto threshold 触发、tools schema token 计数，以及 oversized context 不会先打到普通 LLM 分支。

仍待规划：

- rolling multi-summary（嵌套 compaction）。
- PlanSolve、Reflection 的 compact 支持。
- tool observation 压缩（保留 status/summary/artifact ref/exit_code/duration）。
- 更完善的 token estimation 和 compact 触发策略，尤其是 tool schema 自身超限时的按需工具暴露或降级策略。

### M4: Typed Event 接到 TUI（已完成）

目标：为 v2 增加正式的 typed event → TUI 渲染路径，并把 v2 ReAct 以最小方式接入 app 层。v1 legacy `on_event(phase, event_type, detail)` 保持兼容，不在 M4 删除或替换。

v2 TUI 是基于 **Rich** 的独立栈，完整模块树在 `tui/v2/`，**不 import 任何 v1
`tui/*` 模块**。v1 自家的 `tui/markdown.py / events.py / activity.py / style.py /
renderer.py / prompt.py` 全部保留供 v1 REPL 使用。

已实现：

- `tui/v2/theme.py`：Atelier 调色板（terracotta accent + slate-blue tool + 暖灰 body/muted）+ Rich `Theme` + 单字符 GLYPHS（`▎ · › ─ ⠋`）。主内容（banner、markdown、工具盒子）用 hex 保持一致设计感；approval/menu/bottom toolbar 复用 prompt accent，toolbar value/hint 保持白色。没有任何 style 设显式背景，跟随终端 bg。
- `tui/v2/console.py`：单例 Rich `Console`，`set_console()` 是测试 hook。
- `tui/v2/state.py`：`UI_STATUS_V2` + `toggle_approval_auto_v2 / is_approval_auto_v2`，v2 own，不依赖 v1 `tui/style.py`。
- `tui/v2/prompt.py`：v2 own `PromptSession`（独立 `PROMPT_STYLE`、独立 completer），`read_prompt_v2()` 在输入区前后各 print 一条 `section_rule` 形成「输入框」边界；`select_prompt_v2()` 为 approval 三选一菜单；`PROMPT_STYLE` 显式覆盖 prompt_toolkit 自带的 `bottom-toolbar: reverse` / `completion-menu: bg:lightgray` 默认值（用 `bg:default noreverse noinherit`），避免反色白底。
- `tui/v2/layout.py`：布局原语 `left_ruled / microlabel / section_rule / labeled_block / key_value_lines / status_line`。工具/状态块用 `▎` 左竖条 + 缩进做视觉分组，`left_ruled()` 会对 Rich wrapped 后的每一行补左竖条，**不画方框**（approval Panel 是唯一例外，提示用户「这是一个阻塞决策点」）。
- `tui/v2/display.py`：`DisplayManager` 单例，持有唯一一个 Rich `Live`，三态 `idle / thinking / streaming` 切换。`show_thinking()` 用 `Spinner` + 异步 timer 显示「thinking · 1.2s」elapsed time；`feed_markdown()` 采用**增量段落 commit**避免长 markdown 流的 scrollback 重复 bug（详见下方专节）。
- `tui/v2/tool_renderers.py`：工具渲染的**核心扩展点** — `ToolRenderer` 基类 + `register()` / `get_renderer()` 注册表 + `ToolRenderContext.from_payload()`。内置 renderer 覆盖 filesystem、bash alias、run_bash、calculator、calculate、get_current_time 等，并用 Generic 兜底。`quiet_result_on_ok = True` 让只读工具成功时不渲染 result。
- `tui/v2/events.py`：`on_event_v2(event)` 按 `EventKind` 分发；流类事件进 `DisplayManager`，工具事件经注册表，其它先 `display.hide()` 再 Rich `console.print()`。
- `tui/v2/approval.py`：`on_tool_approval_v2(invocation)` 是 `ToolExecutor.approval_callback` 兼容签名。先 `display.hide()` 提交任何 Live，用 Rich `Panel` 渲染 approval detail（`render_approval_detail`），panel title 可追加 renderer 提供的 path/summary，调 `select_prompt_v2()` 取用户决策。
- `tui/v2/renderer.py`：静态屏 `print_banner / print_help / print_messages / print_stats / print_tools / print_summary / print_error / print_info / print_blank`。
- `app/runtime_v2.py`：`AgentRuntimeV2` 装配 LLM、`LocalToolProvider | MCPToolProvider`、`ToolExecutor`、默认 `PolicySet`（risky tools require_approval）、`AdaptiveHistoryBuilder` × 2、session-scoped `Run` / `MemoryStore`、`FileRunStore`；`ROLE_PROMPT` 由普通 LLM context builder 注入，不作为 memory item 存储；approval callback 在 `start()` 时一次性注入 `ToolExecutor`；提供 save/load/list/latest/autosave helpers。
- `app/runners_v2.py`：`run_react_v2()` 每轮重建 `CompiledGraph`，跑 `GraphEngine.run(checkpoint=...)`，finally 中 `display.reset()`。`resume_react_v2()` 在恢复后从 `current_node` 继续，已完成 run 只重放不重跑。runner **不再做 cursor 包装** — `on_tool_approval_v2` 内部自己 `display.hide()`，比 v1 ActivityCursor 的 pause/resume 路径更直接。
- `app/repl_v2.py`：独立 REPL，slash commands：`/help /exit /quit /messages /clear /stats /compact /summary /approval /tools /runs /save /resume [id|latest]`。所有 TUI 调用走 `tui/v2/*`，退出时显示当前 run id 和 `You can resume this run with: austere --resume <run_id>`。
- `app/cli.py`：`austere` CLI 入口（推荐），默认 MCP host 模式 + cwd workspace + deepseek-v4-pro。`--resume [RUN_ID]` 恢复最近或指定 run；`--no-mcp` 切回本地工具，`--mcp-mode sandbox` 切回 sandbox。
- `main.py`：legacy 入口，`--v2` 走 `app.repl_v2.repl_v2()`，并支持 `--resume [RUN_ID]`；否则走原 `app.repl.repl()`。

事件渲染策略：

- `TEXT_DELTA` 进 `DisplayManager.feed_markdown()`（streaming Live + 增量 commit）；`node_id == "compact"` 时改走 `print_compact_text()` 普通 print，避免和 LLM 主输出粘连。
- `THINKING_DELTA` 不渲染原始 thinking 内容；`DisplayManager.show_thinking()` 启动 Rich `Spinner` + 异步 timer 显示带 elapsed 的状态行。
- `TOOL_CALL_STARTED` / `TOOL_CALL_COMPLETED` / `TOOL_DENIED` 经注册表渲染：`tool · name` 微标签 + `▎` 左竖条 body，全部用灰边规则不画框。
- 文件工具调用阶段只在 microlabel 中展示路径（例如 `tool · read_file · src/main.rs`），不展开 path/offset/limit/expected 等参数；`grep` 保留 pattern/path，因为它是查询动作本身。
- `read_file` / `list_directory` / `grep` / `file_info` 成功结果静默；`run_bash` / `bash` 用 Rich `Syntax` 高亮输出；`write_file` / `update_file` 成功后只展示 `status_line`。
- `write_file` 的完整待写内容只在 `on_tool_approval_v2()` 审批面板渲染，并按 path 推断 lexer 走 Rich `Syntax`；执行成功后不重复展示内容。
- `update_file` 的 unified diff 只在 `on_tool_approval_v2()` 审批面板渲染，并基于 `old_text` / `new_text` 整段生成（不省略）；approval 同时展示 syntax-highlighted before/after，方便 review；执行成功后不重复展示 diff。
- `bash`/`run_bash` 审批面板只展示完整命令（`Syntax(..., "bash")`），不显示 chars/timeout 这类实现参数。
- `POLICY_DECIDED` 在 allow 时静默；deny / require_approval 用 `labeled_block` + danger/warning 样式。
- `APPROVAL_REQUIRED` / `TOOL_INVOCATION_*` 静默（与 policy/tool call 展示重叠）。
- `gate` 等节点的 `NODE_STARTED` / `NODE_COMPLETED` 静默；`compact` 节点用 `section_rule("compact · summarizing")` / `section_rule("compact · done")` 围起。
- `NODE_FAILED` 用 `labeled_block` + danger 样式。
- `RUN_COMPLETED` 调 `display.hide()`：commit 任何剩余 markdown 尾段并追加 1 空行作与下一个 read_prompt 输入框的视觉间隔。
- `CONTENT` 故意不渲染：v2 `LLMNode` 在 `TEXT_DELTA` 之后还会 emit `CONTENT` 携带完整文本作为汇总事件，再渲染一次会重复打印。`tests/tui/v2/test_events.py::test_content_event_is_silent` 守住该约定。

#### Streaming markdown 增量 commit（关键 bug 修复）

把整段累积 buffer 持续灌进单个 `Live.update(Markdown(buffer))` 时，当内容超过
终端高度，Rich Live 的每次重渲染快照会被 scroll out 推入终端 scrollback，
**用户向上滚就看到一堆重复的中间快照**。

`DisplayManager.feed_markdown(delta)` 采用「段落级增量提交」策略：

1. delta 累积到 `_md_buffer`。
2. `_find_last_safe_commit_pos(buffer)` 找出最靠后的「安全段落边界」——
   空行边界且**不在 ` ``` ` 围栏内**。
3. 已完成的前段通过 `get_console().print(Markdown(...))` 提交到正常
   scrollback；Rich 自动让这种 print 出现在 Live 之上。
4. 只把剩余「正在写的尾段」放进 `Live.update(Markdown(tail))`，Live 区域
   始终很小。
5. `hide()` 时如果 buffer 还有尾段，先 `live.update(Text(""))` 清掉 Live，
   再 `console.print(Markdown(tail))` 提交，最后 teardown Live、`line(1)`
   作与下一块（输入框/工具/approval）的视觉间隔。
6. Live 创建用 `vertical_overflow="crop"` 作防御性 backstop。

代码块和未闭合 fence 都受保护（不会被切两半），有单测守住：
`tests/tui/v2/test_display.py::test_commit_pos_skips_blank_lines_inside_code_block`
+ `::test_commit_pos_handles_unclosed_code_fence`。

保留问题：

- `HumanApprovalNode` / graph-level pause-resume 仍未实现（M5d / 后续范围）。
- PlanSolve / Reflection 不接入当前 REPL；现阶段交互入口只保留 ReAct。
- v2 REPL 没接 `--stream` flag（v2 LLMNode 总是流式）。
- 没拆 `app/state_v2.py`：v2 REPL 自己维护少量状态在 `AgentRuntimeV2`（`force_compact` / `token_budget` / `compact_threshold`）。后续如果接 PlanSolve / Reflection 再考虑独立 state 类。
- v2 REPL 仍是「prompt → run → prompt」的同步模型：agent 跑的时候输入框和底部 toolbar 都会消失。要做到「agent 跑时输入框 + status bar 常驻」需要整个 REPL 升级为 prompt_toolkit `Application` 全屏 layout（或迁移到 Textual），是独立的架构级工作。

### M5: Run 持久化和恢复（M5a-M5c 已完成）

目标：让 `Run` 真正成为可存档、可恢复的运行对象。

已实现：

- 为 `RunState`、`Step`、`Event`、`MemoryItem`、`ToolObservation`、`Artifact` / `ArtifactRef` 定义 schema-versioned JSON snapshot。
- `RunSnapshot` 保存当前 node、pending tool calls、memory、artifacts、steps、events 和 graph identity。
- `RunStore` / `FileRunStore` 默认使用 `~/.austere/<run_id>/snapshot.json`，写入使用 atomic replace。
- `GraphEngine.run(checkpoint=...)` 支持节点边界 checkpoint，并把 `current_node` 语义收敛为“下一次要执行的 node”。
- 失败节点恢复策略：默认从失败时保留的 `current_node` 重试；危险工具 mid-node 崩溃仍需要 M5d 的 invocation journal / 人工确认。
- app/REPL 接入：`/runs`、`/save`、`/resume [id|latest]`、`austere --resume [RUN_ID]`、`main.py --v2 --resume [RUN_ID]`。
- resume replay 优先用 `Run.events` 走 typed event renderer，并从 memory 中按时间插入 user prompt block；旧 snapshot 缺少 run-level events 时先回退到 per-step events，再缺失时回退到 memory transcript。

仍待做：

- tool invocation journal，尤其是 `WRITES_FS` / `RUNS_CODE` 工具崩溃后的 exactly-once 或人工确认语义。
- `HumanApprovalNode` / graph-level pause-resume。
- artifact 文件/对象后端。
