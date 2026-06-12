# Austere 分层架构

本文说明 Austere 当前 runtime-first 架构的分层边界和关键数据流。

## 分层

```text
austere/api        Public Python SDK：ask / Client / result types / errors
austere/app        CLI、REPL、runtime 装配、Frontend Protocol、view-model 构造
austere/tui        TerminalFrontend：typed event + view model -> terminal UI
────────────────────────────────────────────
austere/core/agents          预置 graph builder
austere/core/orchestration   Graph / Node / GraphEngine
austere/core/runtime         Run / RunState / Step / Event / rollback
austere/core/persistence     Snapshot / checkpoint / RunStore / SQLiteRunStore / FileRunStore / codec
austere/core/instructions    Instruction sources / bundles / resolver
austere/core/prompts         Prompt catalog / profiles / assembler
austere/core/context         MemoryStore / ContextBuilder / ContextWindow
austere/core/artifacts       Artifact / ArtifactRef / ArtifactStore
austere/core/tools           Provider / Policy / Executor / Result
austere/core/llm             LLM abstraction and providers
```

核心约束：

- `agents/` 只装配 graph，不运行主循环。
- `orchestration/` 推进 node，记录 step，更新 run state。
- `instructions/` 负责把运行期环境、项目、用户指令归一化为 prompt layers。
- `prompts/` 负责 prompt 文本 catalog、分层 profile 和 message 渲染。
- `context/` 只负责 memory 到 context 的投影。
- `tools/` 负责 tool schema、policy、approval、provider invoke 和结果规范化。
- `api/` 是公共 SDK 边界；外部嵌入优先使用 `austere.ask` / `austere.Client`，而不是直接装配 `AgentRuntimeV2`。
- provider/model/env 解析集中在 `austere.app.config`；DeepSeek/OpenRouter reasoning env vars 在 app 层归一化为 OpenAI-compatible 请求参数，core LLM adapter 只透传已解析的调用参数。
- headless runtime 装配集中在 `austere.app.factory`，供 SDK 和其他无 UI 嵌入复用。
- 除 `austere/app/cli.py` 负责构造 `TerminalFrontend` 外，app 层不 import `tui`：只依赖 `austere.app.frontend.Frontend` Protocol。`tui/frontend.py::TerminalFrontend` 是终端实现，`NullFrontend` 是 headless/SDK 默认实现。
- slash-command 屏跨 app↔tui 的数据形状是 `austere.app.views` 中的 view-model dataclass；`tui/renderer.py` 不允许读 `runtime.*` / `memory.items()` / `executor.provider` / `list_saved_runs`（meta-test 守契约）。
- plan clarification/review 跨 app↔tui 的数据形状是 `PlanClarificationRequest` / `PlanClarificationResult` 和 `PlanReviewRequest` / `PlanReviewResult`，由 `Frontend.request_plan_clarification()` / `Frontend.request_plan_review()` 承载；它们和工具 approval 是不同协议。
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

plan clarification/review 也使用 graph pause。`@planner <task>` 和 `/plan <task>` 先写入 `plan_request`，把 `current_node` 设为 `plan_draft`；planner 可先停在 `plan_clarify` 等待必要澄清，再生成计划并停在 `plan_review` 等待 frontend。普通新输入会取消 active plan，并在必要时先为 pending plan tool calls 补 synthetic denied observations。

用户主动停止当前轮的信号从 `Frontend.wait_for_stop_signal()` 进入 app 层。`repl.py` race stop signal 和 graph runner；收到 stop 后写入 `InterruptStateKey.USER_STOP_REQUESTED` / `InterruptStateKey.CANCEL_REASON` 并取消 graph task。`LLMNode` 在流式生成阶段被取消时保存 partial assistant message 和 interrupted metadata；`ToolNode` 在工具阶段被取消时保留已完成 observation，并把当前/剩余工具调用记录为 denied/canceled observation。core 只依赖 `austere.core.runtime.interrupts` 中的 `StrEnum`，不认识 Esc、prompt_toolkit 或任何 TUI 细节。

## Prompt 层

`austere.core.prompts` 将 prompt 文本和分层渲染从 app config、context builder、agent graph 和 node 中收敛出来：

- `catalog.py` 保存 ROLE、compact、planner、approved-plan、repair 等 prompt 文本。
- `profiles.py` 定义 `react`、`compact`、`planner` 三类 profile，每个 profile 由有序 `PromptLayer` 组成。
- `PromptAssembler` 按 `priority` 和定义顺序把 profile 渲染成 OpenAI-compatible messages。

`ContextWindow` 仍然是 provider 调用边界，最终只包含 `messages` 和 `tools`。`AdaptiveHistoryBuilder` 负责把 prompt profile 输出、latest summary、memory message/tool observations 投影为 `ContextWindow`；它不拥有 prompt 文本。`LLMNode` 和 `LLMStructNode` 不理解 prompt 层，只消费 `ContextWindow.messages`。

`austere.core.instructions` 是运行期指令入口：`InstructionSource` / `InstructionBundle` 把 environment、project、user preference 等外部指令归一化为 `PromptLayer`，再由 context builder 注入当前 prompt profile。默认 runtime source 会生成当前工作目录、workspace、OS/Python、当前日期和时区、内建工具模式、外部 MCP 状态等稳定环境摘要，并读取工作目录/workspace 根目录中的 `AGENTS.md`。只有实际启用 bash/shell 工具时才会注入 shell env 策略，环境变量值和 API key 值不会注入 prompt。`prompts/` 不负责读取 workspace 文件，只保存静态 prompt 文本和 profile。

ReAct 的 `gate` / `llm` context 使用 `AdaptiveHistoryBuilder(instruction_layers=...)` 注入这批 layers；planner 的 `PlanDraftContextBuilder` 也单独接收同一批 layers，因为它会从 prior ReAct context 中剔除 system messages；compact context 不注入项目指令。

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

## Plannable ReAct graph

`build_plannable_react_graph()` 在 ReAct 图外接一个 planner 子图。普通对话仍从 `gate` 进入；`@planner <task>` 和 `/plan <task>` 从 `plan_draft` 进入。

```text
plan_draft -> [plan_tools | plan_clarify | plan_review]
plan_tools -> plan_draft
plan_clarify -> plan_draft
plan_review -> [gate | plan_draft | stop]
gate -> [llm | compact]
llm -> [tools | human]
tools/compact/human -> gate
```

`PlanDraftNode` 使用 `LLMStructNode`、planner system prompt、runtime instruction layers 和专用 context builder；`LLMStructNode` 调用 LLM 时传入 `response_format={"type":"json_object"}`。planner 无 tool call 时必须输出 JSON decision：`clarify` 会进入 `PlanClarifyNode` 向用户一次性提出最多 3 个苏格拉底式必要问题，`draft` 会把 JSON 中的 Markdown plan 送到 review。planner context 会先把最近一次 `plan_request` 之前的可见 memory 交给普通 ReAct `llm` context builder 投影（默认是 `AdaptiveHistoryBuilder`，因此已有 summary 时使用 latest summary + 之后的消息/工具结果），去掉其中的 ReAct system message 后，再投影当前 plan loop 的 planner request、draft/clarification answer/review feedback 以及 `plan_tools` observation。带 `plan_internal=True` 且没有 `react_context=True` 的旧 planner 记录不会进入这个前置上下文。

`PlanToolNode` 复用 `ToolNode`，executor 包装 runtime provider 为 read-only planning provider：只允许 `RiskLevel.SAFE` 和 `RiskLevel.READS_FS` 工具出现在 schema 中，也只允许这些工具被 invoke。允许的只读工具仍继续经过原始 `PolicySet`，因此原策略可以继续 deny 或 require approval。

`PlanClarifyNode` 调用 `Frontend.request_plan_clarification()`：

- answer：把回答写成 `plan_internal=True` 的 user message，路由回 `plan_draft`。
- defer：pause 在 `plan_clarify`，保留当前问题供 `/resume` 继续。
- cancel：标记计划 canceled 并结束当前图。

`PlanReviewNode` 调用 `Frontend.request_plan_review()`：

- approve：`state.data["plan"]` 标为 approved，并追加一条 `react_context=True` / `plan_approved=True` 的 user message，随后路由到 `gate` 执行。
- reject/chat：把反馈写成 `plan_internal=True` 的 user message，路由回 `plan_draft` 修订。
- defer：pause 在 `plan_review`，保留当前计划供 `/resume` 继续审阅。
- cancel：标记计划 canceled 并结束当前图。
- 未知 action：fail-closed 为 cancel，避免继续执行未确认计划。

ReAct 的 `gate` / `llm` / `compact` context builder 被 `ReactPlanFilterContextBuilder` 包装，会过滤 `plan_internal=True` 的 memory item。只有批准计划这条显式 `react_context=True` 消息进入执行上下文。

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

`LLMNode` 不持有 `ToolExecutor`；它只接收 `ContextWindow.messages` 和 `ContextWindow.tools`，调用 `BaseLLM.generate_stream()` 并组装文本、reasoning 和 tool calls。`LLMStructNode` 是它的结构化输出变体，会对该次调用附加 JSON object `response_format`。

`ToolNode` 不实现 policy；它只解析 tool call 参数、构造 `ToolInvocation`、调用 executor，并把 tools 层 audit event 适配为 runtime `EventKind`。

## Tool policy

`ToolExecutor.execute()` 是唯一策略入口：

1. 根据 `PolicySet` 做 allow / deny / require approval。
2. deny 时返回 synthetic denied result，不调用 provider。
3. require approval 时，先看 `PolicySet.approval_mode`：`auto` 直接视为已批准；`fs_auto` 只对 `READS_FS` / `WRITES_FS` 短路批准；否则才调用 approval callback。
4. approval allow 后调用 provider。
5. 发出 invocation started/completed/failed audit event。

默认 app policy 对以下风险工具要求审批：

- `WRITES_FS`
- `RUNS_CODE`
- `NETWORK`
- `DANGEROUS`

`PolicySet.approval_mode` 是 session-level override，由 frontend（如 Terminal Shift+Tab、`/approval` 命令）在 `manual` / `fs_auto` / `auto` 间切换。executor 和 frontend 共享同一 `PolicySet` 实例，因此切换即时生效，不需要 UI 全局变量。

plan clarification/review 不等于工具 auto-approve。TUI clarification/review 菜单不绑定 Shift+Tab，`NullFrontend.request_plan_clarification()` 默认返回 defer，`NullFrontend.request_plan_review()` 默认返回 cancel，避免无 UI 场景自动执行未审阅计划。

## MCP Provider

`MCPToolProvider` 直接使用 MCP SDK，支持：

- stdio transport
- streamable-http transport
- per-server headers/auth/default risk
- per-tool risk overrides
- duplicate tool name 检测

兼容用本地 stdio MCP adapter module path：

```text
austere.core.mcp.servers.safe_server
austere.core.mcp.servers.filesystem_server
austere.core.mcp.servers.bash_server
austere.core.mcp.servers.shell_server
```

`load_mcp_server_configs()` 可从 `config/mcp.servers.json` 加载混合 stdio / streamable-http 配置；默认文件是空 skeleton，只有用户加入 server 条目时才追加外部 MCP 工具。

默认 first-party 工具组合：

- `host`：POSIX 为内建 `safe`、`filesystem`、`bash`；Windows 为内建 `safe`、`filesystem`、`shell`
- `sandbox`：内建 first-party provider 按 tool mode 配置 filesystem / execution

用户 JSON 配置支持 server name 去重、`${ENV}` 标量/映射占位、`${AUSTERE_PYTHON}` 当前解释器占位、headers、bearer auth、server default risk 和 per-tool risk override。外部 MCP 工具名和第一方工具名共享 namespace，重复名称会启动失败。HTTP 连接错误、401 和 timeout 会被转成面向用户的 `RuntimeError`。

filesystem MCP server 的工具集合：

```text
read_file
find_files
list_directory
grep
file_info
preview_update_file
write_file
update_file
```

默认风险分级中，`read_file` / `find_files` / `list_directory` / `grep` / `file_info` / `preview_update_file` 是 `READS_FS`，`write_file` / `update_file` 是 `WRITES_FS`。host 模式把相对路径解析到第一个 workspace，并通过 realpath 限制路径不能逃出允许 workspace；sandbox 模式只接受相对路径，并限制在私有临时目录中。

`preview_update_file` 和 `update_file` 的契约都是 `path` 加 `edits` 列表。每个 edit 包含精确匹配的 `old_text`、替换用的 `new_text` 和可选 `expected_replacements`（默认 1）；所有 edit 都先基于原始文件内容统一校验，任一匹配数不符或不同 edit 的匹配区间重叠都会拒绝整个调用，文件保持不变。`preview_update_file` 只返回 diff；`update_file` 校验通过后再一次性重建内容并原子写入，因此不会出现部分 edit 已落盘或前一个 edit 的 `new_text` 被后一个 edit 级联替换。

## First-party Providers

Austere 默认使用内建 first-party provider，不启动本地 MCP server。safe provider 注册的 bounded safe tools 是：

```text
calculator
get_current_time
text_count
regex_match
json_parse
date_math
hash_text
web_search
```

这些工具主要用于算术、时间、文本统计、正则、JSON 检查、日期计算、哈希和显式联网搜索；`web_search` 标为 `NETWORK` 风险。filesystem 和 bash/shell 也作为 first-party provider 直接接入 `ToolExecutor`，MCP server module path 只保留为 adapter。

执行工具除前台同步执行外，还支持 `run_in_background`：立即返回 task id 而不阻塞，由 `bash_output` / `shell_output`（`READS_FS`，读增量日志和状态）和 `bash_kill` / `shell_kill`（`RUNS_CODE`，停止任务）管理。后台任务登记在模块级 registry，日志目录在进程退出（`atexit`）或确认 kill 后回收；确认 kill 指进程 `poll()` 已返回退出码，still-terminating 的任务会保留以便重试/查看/兜底回收。后台进程去掉 CPU 时间 rlimit（否则会误杀 CPU 密集的长任务）并强制 `PYTHONUNBUFFERED=1`。`LocalToolProvider.invoke` 通过 `asyncio.to_thread` 把同步工具放到事件循环外执行，长命令不会阻塞 loop（用户停止信号保持可响应），async 工具仍在 loop 上运行；前台命令超时会返回已捕获的部分输出。

## Artifacts

工具结果可能包含大型内容。GraphEngine 会把完整 `Artifact` 放入 `Run.artifacts`，memory 和 context 中只保留 `ArtifactRef` 与 summary。这样可以保留可追踪性，同时避免把大对象直接塞进 LLM context。

## Persistence

`RunSnapshot` 保存：

- schema version
- run id
- graph identity 和 metadata（当前 `cwd`、完整 workspace 列表、工具模式）
- state
- memory
- artifacts
- steps
- events

codec 会保留 JSON-safe 值；bytes 用 base64；不可序列化对象降级为 metadata + `None`。恢复上下文主要依赖 tool result text、status、metadata 和 artifact refs，因此这种降级不会破坏常规恢复。

默认 `SQLiteRunStore` 以 `~/.austere/runs.sqlite3` 保存 run。它把 run metadata、state、memory item、artifact、step、event、rollback checkpoint、workspace mutation 和 tool invocation journal 分表存储，并为更新时间、状态、position 建索引；autosave checkpoint 通过 `IncrementalRunStore.save_checkpoint()` 增量追加新 runtime 行，同时更新 state 和 record metadata。SQLite 的 node-boundary autosave 只更新 resume projection，不写 rollback checkpoint row；SQLite step input 只保存 token/truncation metadata，不保存历史 input messages 和 tool schemas。删除或 prune 后 SQLite 文件大小不一定立刻收缩，需要调用 `SQLiteRunStore.compact()` / `vacuum()` 执行 SQLite VACUUM 才归还磁盘空间。`FileRunStore` 仍可通过 `--run-store file` 显式使用，并以 `~/.austere/<run_id>/snapshot.json` 保存完整 JSON snapshot；对应 tool invocation journal 以 append-only JSONL sidecar 写入 `~/.austere/<run_id>/tool_invocations.jsonl`，rollback checkpoint 写入 `~/.austere/<run_id>/checkpoints/`，workspace mutation 写入 `~/.austere/<run_id>/workspace_mutations.jsonl`。SQLite 与 file 后端互不自动迁移。

列表类操作走 `SavedRunRecord` 轻量投影：`list()` 跳过无法解码或 schema 不兼容的 snapshot/record，`list_records()` 则把它们标为 `corrupted` 并保留错误文本，供 `/runs` 展示和用户清理。`list_resumable_records(workspace_keys, limit=...)` 专供无参数 `/resume` 的 saved-run 选择，筛出当前 workspace 中的 waiting / executable incomplete 记录；SQLite 后端从索引表查询，避免恢复完整 run。直接 `load()` 坏 snapshot 会抛 `SnapshotDecodeError`；schema 版本不支持会抛 `SnapshotVersionError`。

`/resume latest` 和 CLI `--resume` 使用 snapshot / record graph metadata 做 workspace-aware 选择：优先加载与当前 workspace 集合有交集的最近 run，找不到匹配才回退到全局最近 run 并提示 fallback。交互式无参数 `/resume` 先继续当前已加载的可执行 run；当前 run 不可直接继续时，才展示当前 workspace 的可恢复 saved-run 选择器。`/runs` 默认展示最近 5 条 record，包含状态、节点、summary 和主 workspace；`/delete-run <run_id>` 删除指定 saved run，`/prune-runs --done` 只删除已完成 run，保留 waiting、incomplete 和 corrupted。

Tool invocation journal 是 node-boundary resume 的补充，而不是替代。它记录每个 tool call 的 planned、policy/approval、started 和 terminal 状态。恢复时，`STARTED` 但无 terminal result 的调用会变成 `unknown_after_crash`，不会自动重试；terminal result 已落 journal 但未落 memory 的调用会补 `ToolObservation`；还未 started 的 pending call 仍由 `/resume` 继续。拒绝路径的 `continue_batch` / `continue_graph` 会在恢复时重放，避免 batch 或 graph 控制语义丢失。

Rollback checkpoint 是面向用户撤销的独立时间线，不是 graph resume 指针。`AgentRuntimeV2` 在普通用户输入和 planner 输入前创建 `turn_start` checkpoint，在手动 save、rollback 成功后创建对应 checkpoint。SQLite autosave node boundary 只更新 resume projection，不进入 rollback 时间线；file 后端仍可写完整 JSON node-boundary checkpoint。`/checkpoints` 默认只展示用户可见的 `turn_start` 对话回滚点。`ToolExecutor.execute()` 在 provider invoke 期间设置 `ToolExecutionContext`，内建 filesystem 的 `write_file` / `update_file` 借此记录 workspace mutation。`/rollback` 先预览 mutation，再让用户选择只恢复 conversation snapshot 或同时回放可逆 workspace mutation；选择文件回滚时，若当前文件内容不等于记录的 post-change hash，则标记冲突，无冲突或用户传 `--force` 后按反向顺序恢复 previous bytes 或删除新建文件。checkpoint 之后的非第一方 filesystem 写入、`RUNS_CODE`、`NETWORK`、`DANGEROUS` journal 记录会作为 unknown external side effects 展示。成功 rollback 会恢复 checkpoint snapshot，并 prune 目标 sequence 之后的 checkpoint/mutation，避免旧时间线继续参与 `/rollback --last-turn`。

## TUI event 策略

- `TEXT_DELTA`：进入 streaming markdown display；compact 节点输出绕过 markdown stream，直接打印。
- `plan_draft` 的 `TEXT_DELTA`：只显示 thinking spinner，不流式打印草稿；完整计划由 review 面板展示。
- `THINKING_DELTA`：显示 spinner；如果已经开始 streaming，不打断可见 markdown buffer。
- `TOOL_CALL_STARTED` / `TOOL_CALL_COMPLETED` / `TOOL_DENIED`：走 tool renderer registry。
- `POLICY_DECIDED(allow)`：静默。
- `POLICY_DECIDED(require_approval|deny)`：渲染 policy 提示。
- `APPROVAL_REQUIRED` / `TOOL_INVOCATION_*`：默认静默，避免和 policy/tool call 展示重复。
- `CONTENT`：不渲染，避免重复打印。
- `RUN_PAUSED` / `RUN_COMPLETED`：收尾 streaming display。

Tool renderer registry 是 TUI 的扩展点。read-only filesystem 成功结果默认静默；`preview_update_file`、`write_file`、`update_file`、`bash`、兼容名 `run_bash`、以及 Windows `shell` 在 approval/result 阶段有专门渲染。`write_file` / `update_file` 的审批渲染优先消费 `ToolInvocation.preview`（`ToolExecutor` 审批前经 provider `preview()` 钩子附加的只读 `ToolPreview`，仅审批期存在、不进快照），把基于真实文件的 diff 渲染成带行号的 GitHub 风格 review（删除暗红底、新增暗绿底、字体原色）；没有 preview 时回退到参数级 diff（标注 “no file context”，`update_file` 会按 `edits` 逐块生成 fallback diff）。`preview_update_file` 是普通 READS_FS 工具，result 阶段展示它返回的 diff。预览与执行复用同一套校验/diff 逻辑，保证审批所见即执行所做。

## Bash sandbox

`austere.core.mcp.servers.bash_server` 有两种模式：

- `sandbox`：临时工作目录、受限 env、资源限制、路径 guardrail、关闭子进程 stdin、stdout/stderr runtime 临时文件捕获、进程组清理、bounded timeout cleanup，并要求 `unshare --net` 做网络 namespace 隔离。
- `host`：以第一个 workspace 为 cwd，限制绝对路径必须在 workspace 内，过滤敏感 env，使用命令 blocklist、rm 目标检查、资源限制、关闭子进程 stdin、stdout/stderr runtime 临时文件捕获、bounded timeout cleanup 和输出截断。

如果 sandbox 模式找不到 `unshare`，server 会打印错误并退出。这是故意的：sandbox 模式不能静默降级成普通 shell。

路径 guardrail 是 role-aware 的静态辅助防线，而不是完整 shell parser。它区分命令位、普通参数、重定向目标、fd 重定向和非路径 token：命令位允许 workspace 内启动器（例如 `.venv/bin/python` / `node_modules/.bin/*`）即使 symlink 到系统解释器，host 模式也允许字面绝对 executable 作为命令位；普通文件参数、重定向目标、删除目标和字面越界绝对路径仍按 workspace 边界校验。HTTP(S) URL、fd 重定向和平台安全设备不会被当作文件路径；`file://` URL 按本地文件访问处理。

stdout/stderr 不直接挂在 subprocess PIPE 上等待 EOF，而是写入 runtime 临时文件，shell wrapper 退出后由 server 读取并截断。这样 `cmd &` / `command &` 启动的后台任务如果继承了输出句柄，也不会让工具一直等待 EOF；后台任务可在 wrapper 正常退出后继续运行。需要稳定查看输出时，应显式重定向到 workspace 内日志文件，例如 `> server.log 2>&1`。timeout 仍作用于 shell wrapper，超时路径继续负责清理 POSIX 进程组或 Windows 进程树。

### 命令 blocklist 分级与 `--trust`

bash/shell 的命令 blocklist 分两级：

- `_HARD_RED_LINE`：无条件拒绝，`--trust` 也不放开。涵盖不可逆磁盘/引导/备份破坏、提权、fork bomb、mount/chroot、覆盖系统配置。当 `.exe` / `.com` / 全路径 / 引号变形可能绕过纯模式匹配时，红线按**归一化命令名**匹配（`_normalize_command_name` 会剥 `.com/.exe/.cmd/.bat/.ps1` 并取 basename），所以 `format.com C:`、`C:\Windows\System32\cipher.exe /w` 等都会命中。
- `_GUARDED`：默认拒绝，`--trust` 放开。涵盖联网、下载、权限/服务/注册表/ACL 改动，以及间接执行通道（`bash -c`、`python -c`、`base64 -d`、`iex`、`powershell -Command` 等）。

`--trust` 的传递链是 CLI `--trust` → `AgentRuntimeV2.tool_trust` → first-party execution provider。它**不是安全边界**：一旦放开间接执行，静态的 `_check_paths` 看不穿运行时构造的路径，workspace 路径守卫退化为 best-effort。为与此一致，host+trust 下路径守卫也不再因 shell 展开报错（POSIX 的 `$(...)`/`$VAR`、Windows 的 `%VAR%`/`$env:` 放行，让 `wc $(find ...)`、`echo $HOME` 这类日常命令可用），但**字面**（无 `$`）的越界路径仍然拒绝；sandbox 模式（`roots is None`）对展开保持严格。host 模式又没有 OS 级隔离，因此 trust 下真正的防线是逐条人工审批——务必保持审批为 manual，不可信任务用 sandbox 模式（trust 下仍保留 `unshare --net` 和隔离临时目录，限制爆炸半径）。

外部 MCP execution server 的 trust 仍由用户在 config args 中显式配置。TUI 底部的 `trust` / `non-trust` 标记由 `AgentRuntimeV2.execution_trust_active()` 从 first-party execution config 和外部 MCP execution server args 推导，而不是只读 CLI flag。

## Windows shell server

`austere.core.mcp.servers.shell_server` 是 Windows 专用的执行 server，工具名为 `shell`。它只支持 `host` 模式，以第一个 workspace 为 cwd，过滤敏感 env，使用命令 blocklist、删除目标检查、workspace 绝对路径 guardrail、关闭子进程 stdin、stdout/stderr runtime 临时文件捕获、进程树超时清理、bounded timeout cleanup 和输出截断。后端自动选择 `pwsh` / `powershell.exe` / `cmd.exe`，也可通过 `--backend` 指定。

`shell_server` 不支持 sandbox 模式：Windows 当前实现没有提供等价于 Linux `unshare --net` 的 OS-level 隔离，因此会显式退出而不是静默降级。

Windows 测试中，符号链接覆盖可能因为未开启 Developer Mode 或缺少管理员权限而跳过；这属于平台能力限制，不代表 filesystem guardrail 行为失败。

## 已知限制

- CLI 目前产品化了普通 ReAct 输入和 planner 子图（`@planner` / `/plan`）；其他 graph 范式还没有产品化入口。
- resume 是 node-boundary；tool invocation journal 能恢复或标记 mid-tool crash 状态，但外部副作用仍不保证 exactly-once。
- rollback 只精确回滚 first-party filesystem `write_file` / `update_file` 的 workspace mutation；命令、网络、危险工具和第三方写入只能作为 unknown side effects 提醒用户。
- bash sandbox 依赖 `unshare --net`，并且不是完整文件系统隔离。
- `--trust` 放宽 blocklist 后路径守卫只剩 best-effort（运行时构造的路径会漏），host 模式无 OS 隔离，trust 下安全依赖人工审批而非静态防护。
- Windows `shell_server` 只支持 host 模式；真实 Windows 环境需要额外 smoke test 覆盖 PowerShell/cmd 启动和超时清理。
