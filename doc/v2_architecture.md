# Austere 分层架构

本文说明 Austere 当前 runtime-first 架构的分层边界和关键数据流。

## 分层

```text
austere/app        CLI、REPL、runtime 装配、Frontend Protocol、view-model 构造
austere/tui        TerminalFrontend：typed event + view model -> terminal UI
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
- 除 `austere/app/cli.py` 负责构造 `TerminalFrontend` 外，app 层不 import `tui`：只依赖 `austere.app.frontend.Frontend` Protocol。`tui/frontend.py::TerminalFrontend` 是终端实现，`NullFrontend` 是 headless/SDK 默认实现。
- slash-command 屏跨 app↔tui 的数据形状是 `austere.app.views` 中的 view-model dataclass；`tui/renderer.py` 不允许读 `runtime.*` / `memory.items()` / `executor.provider` / `list_saved_runs`（meta-test 守契约）。
- `tui` 只渲染 typed runtime event 和 view model，不实现 provider 策略。
- `persistence/` 不序列化 graph/LLM/provider/executor。

## Run 数据流

```text
user input
  -> MemoryStore.append_message()
  -> GraphEngine
  -> ContextBuilder.build()
  -> Node.run()
  -> NodeResult
  -> GraphEngine persist result (+ message_metadata -> MemoryStore metadata)
  -> Step / Event / checkpoint
```

`RunState.current_node` 是恢复协议的一部分：

- node 开始前指向即将执行的 node
- node 成功后指向路由得到的下一个 node
- graph pause 时指向暂停的 node
- graph 完成时为 `None`
- node 失败时保持失败 node

`RunState.pending_tool_calls` 是 LLM 和 ToolNode 之间的显式协议。`LLMNode` 生成 tool calls 后，GraphEngine 写入 pending；`ToolNode` 产出 `ToolObservation` 后清空 pending。若运行在 pending tool calls 尚未得到 tool result 时被中断，runner 会把原因写入 `RunState.data[InterruptStateKey.CANCEL_REASON]`，下一次普通用户输入会先补 synthetic denied observations，再追加新用户消息；`/resume` 则继续执行当前可执行的 `current_node`。

ReAct 的普通最终回复会进入 `human` pause，而不是 graph completion。`HumanNode` 在没有新用户输入时写入 `awaiting_human` 并返回 `NodeResult(pause=True)`；GraphEngine 记录 `RUN_PAUSED`，snapshot 中保持 `done=false`、`current_node="human"`。下一条普通用户消息由 `AgentRuntimeV2.begin_turn()` 写入 memory，并把 `human_input_ready` 标记为 true，使 graph 从 `human -> gate` 继续。

用户主动停止当前轮的信号从 `Frontend.wait_for_stop_signal()` 进入 app 层。`repl.py` race stop signal 和 graph runner；收到 stop 后写入 `InterruptStateKey.USER_STOP_REQUESTED` / `InterruptStateKey.CANCEL_REASON` 并取消 graph task。`LLMNode` 在流式生成阶段被取消时保存 partial assistant message 和 interrupted metadata；`ToolNode` 在工具阶段被取消时保留已完成 observation，并把当前/剩余工具调用记录为 denied/canceled observation。core 只依赖 `austere.core.runtime.interrupts` 中的 `StrEnum`，不认识 Esc、prompt_toolkit 或任何 TUI 细节。

## ReAct graph

```text
gate -> [llm | compact]
llm -> [tools | human]
tools -> gate
compact -> gate
human -> gate
```

`gate` 使用和 `llm` 相同的 context policy 预估上下文。超过阈值或设置 `force_compact` 时进入 `compact`，由 `SummarizeNode` 调用 LLM 生成 summary。summary 写入 memory 后再回到 `gate`。

`llm` 没有产生 tool call 时路由到 `human`。这会让交互式 ReAct 在每次最终回复后停下来等待下一条用户消息；此状态在 `/runs` 中显示为 `waiting`，加载后不自动继续执行。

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
3. require approval 时，先看 `PolicySet.auto_approve`：为 True 直接视为已批准，跳过 callback；为 False 才调用 approval callback。
4. approval allow 后调用 provider。
5. 发出 invocation started/completed/failed audit event。

默认 app policy 对以下风险工具要求审批：

- `WRITES_FS`
- `RUNS_CODE`
- `DANGEROUS`

`PolicySet.auto_approve` 是 session-level override，由 frontend（如 Terminal Shift+Tab、`/approval` 命令）翻转。executor 和 frontend 共享同一 `PolicySet` 实例，因此切换即时生效，不需要 UI 全局变量。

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
austere.core.mcp.servers.shell_server
```

`load_mcp_server_configs()` 可从 `config/mcp.servers.json` 加载混合 stdio / streamable-http 配置。

默认 server 组合：

- `host`：POSIX 为 `safe`、`filesystem`、`bash`；Windows 为 `safe`、`filesystem`、`shell`
- `sandbox`：`safe`

用户 JSON 配置支持 server name 去重、`${ENV}` 标量/映射占位、`${AUSTERE_PYTHON}` 当前解释器占位、headers、bearer auth、server default risk 和 per-tool risk override。HTTP 连接错误、401 和 timeout 会被转成面向用户的 `RuntimeError`。

## Local Provider

`--no-mcp` 使用 `LocalToolProvider`，当前注册的 bounded safe tools 是：

```text
calculator
get_current_time
text_count
regex_match
json_parse
date_math
hash_text
```

这些工具主要用于算术、时间、文本统计、正则、JSON 检查、日期计算和哈希，不读写文件、不执行 shell。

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

- `TEXT_DELTA`：进入 streaming markdown display；compact 节点输出绕过 markdown stream，直接打印。
- `THINKING_DELTA`：显示 spinner；如果已经开始 streaming，不打断可见 markdown buffer。
- `TOOL_CALL_STARTED` / `TOOL_CALL_COMPLETED` / `TOOL_DENIED`：走 tool renderer registry。
- `POLICY_DECIDED(allow)`：静默。
- `POLICY_DECIDED(require_approval|deny)`：渲染 policy 提示。
- `APPROVAL_REQUIRED` / `TOOL_INVOCATION_*`：默认静默，避免和 policy/tool call 展示重复。
- `CONTENT`：不渲染，避免重复打印。
- `RUN_PAUSED` / `RUN_COMPLETED`：收尾 streaming display。

Tool renderer registry 是 TUI 的扩展点。read-only filesystem 成功结果默认静默；`write_file`、`update_file`、`bash`、兼容名 `run_bash`、以及 Windows `shell` 在 approval/result 阶段有专门渲染。

## Bash sandbox

`austere.core.mcp.servers.bash_server` 有两种模式：

- `sandbox`：临时工作目录、受限 env、资源限制、路径 guardrail、关闭子进程 stdin、进程组清理、bounded timeout cleanup，并要求 `unshare --net` 做网络 namespace 隔离。
- `host`：以第一个 workspace 为 cwd，限制绝对路径必须在 workspace 内，过滤敏感 env，使用命令 blocklist、rm 目标检查、资源限制、关闭子进程 stdin、bounded timeout cleanup 和输出截断。

如果 sandbox 模式找不到 `unshare`，server 会打印错误并退出。这是故意的：sandbox 模式不能静默降级成普通 shell。

## Windows shell server

`austere.core.mcp.servers.shell_server` 是 Windows 专用的执行 server，工具名为 `shell`。它只支持 `host` 模式，以第一个 workspace 为 cwd，过滤敏感 env，使用命令 blocklist、删除目标检查、workspace 绝对路径 guardrail、关闭子进程 stdin、进程树超时清理、bounded timeout cleanup 和输出截断。后端自动选择 `pwsh` / `powershell.exe` / `cmd.exe`，也可通过 `--backend` 指定。

`shell_server` 不支持 sandbox 模式：Windows 当前实现没有提供等价于 Linux `unshare --net` 的 OS-level 隔离，因此会显式退出而不是静默降级。

Windows 测试中，符号链接覆盖可能因为未开启 Developer Mode 或缺少管理员权限而跳过；这属于平台能力限制，不代表 filesystem guardrail 行为失败。

## 已知限制

- CLI 当前只接 ReAct。
- PlanSolve / Reflection 还没有 REPL mode。
- resume 是 node-boundary，不保证 mid-stream 或 mid-tool exactly-once。
- bash sandbox 依赖 `unshare --net`，并且不是完整文件系统隔离。
- Windows `shell_server` 只支持 host 模式；真实 Windows 环境需要额外 smoke test 覆盖 PowerShell/cmd 启动和超时清理。
