# Austere 当前结构

本文记录当前独立 Austere 项目的代码结构。更宏观的设计背景见 `v2_direction.md`，分层和机制细节见 `v2_architecture.md`。

## 目录图

```text
austere/
├── api/
│   ├── __init__.py             # public SDK exports
│   ├── client.py               # ask / Client
│   ├── errors.py               # SDK exception hierarchy
│   ├── results.py              # Run -> AskResult extraction
│   └── types.py                # AskResult / SDKMessage / SDKToolCall / SDKArtifact / SDKUsage
├── core/
│   ├── agents/                 # ReAct / plannable ReAct graph builder
│   ├── artifacts/              # Artifact、ArtifactRef、ArtifactStore
│   ├── context/                # MemoryStore、ContextWindow、ContextBuilder
│   ├── instructions/           # instruction source、bundle、resolver
│   ├── llm/                    # BaseLLM、OpenAI-compatible adapter/provider、raw record/replay
│   ├── mcp/servers/            # safe/filesystem/bash/shell stdio MCP adapters
│   ├── orchestration/          # Graph、CompiledGraph、GraphEngine、Node
│   ├── persistence/            # RunSnapshot、RunStore、SQLiteRunStore、FileRunStore、codec
│   ├── prompts/                # prompt catalog、profile、assembler
│   ├── runtime/                # Run、RunState、Step、Event、plan state
│   └── tools/                  # ToolProvider、ToolExecutor、PolicySet、first-party tools、MCP provider
├── app/
│   ├── cli.py                  # austere CLI；唯一装配 TerminalFrontend 的 app 文件
│   ├── config.py               # provider/model/env config，含 DeepSeek/OpenRouter reasoning env 解析
│   ├── factory.py              # headless runtime factory，供 SDK / 嵌入复用
│   ├── runtime.py              # AgentRuntimeV2 装配（含 PolicySet / InstructionBundle 字段）
│   ├── runners.py              # run_react_v2 / run_plan_v2 / resume_react_v2，frontend 参数默认 NULL_FRONTEND/EventSink
│   ├── repl.py                 # REPL loop 和 slash commands；接受 Frontend，调用 build_*_view 后传 view model
│   ├── frontend.py             # Frontend Protocol（含 PlanClarificationUI / PlanReviewUI）+ NullFrontend
│   └── views.py                # slash-command 屏的 view-model dataclass + build_*_view 构造器
├── tui/
│   ├── frontend.py             # TerminalFrontend（Frontend Protocol 的终端实现）
│   ├── console.py              # Rich Console singleton（TUI 内部）
│   ├── display.py              # streaming/thinking DisplayManager（TUI 内部）
│   ├── events.py               # EventKind dispatch handlers
│   ├── layout.py               # left-rule layout primitives
│   ├── markdown_stream.py      # streaming markdown paragraph commit
│   ├── prompt.py               # PROMPT_STYLE / V2CommandCompleter / _build_select_app（无状态）
│   ├── renderer.py             # static screens / run replay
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
- `plan.py`：`PlanClarificationRequest` / `PlanClarificationResult` / `PlanClarificationAction`、`PlanReviewRequest` / `PlanReviewResult` / `PlanReviewAction` 和 `state.data["plan"]` helper。

`pending_tool_calls` 是 `LLMNode` 和 `ToolNode` 之间的显式协议。LLM 产生 `ToolCall`，GraphEngine 写入 state；ToolNode 消费它们并产出 `ToolObservation`。

当上一轮在 pending tool calls 尚未写入 tool result 时停止，`AgentRuntimeV2.begin_turn()` 会在下一次普通用户输入前把这些 pending calls 记录为 synthetic denied `ToolObservation`。这样既保留中断原因，也避免 OpenAI-compatible chat history 出现 assistant tool_calls 后没有 tool message 的非法序列。

`NodeResult.pause` 是 graph-level pause 语义。GraphEngine 遇到 pause 时记录 `RUN_PAUSED`，保持 `done=false`，并让 `current_node` 指向暂停 node。ReAct 用 `HumanNode` 实现普通最终回复后的等待状态：`current_node="human"`、`data.awaiting_human=true`；下一条普通用户消息会设置 `human_input_ready`，再从 `human -> gate` 继续。

Plan mode 也使用 `RunState.data`：`begin_plan_turn()` 初始化 `data["plan"]`，追加 `node_id="plan_request"` / `plan_internal=True` 的用户消息，并把 `current_node` 设置为 `plan_draft`。普通新输入会取消 active plan；如果 pending tool calls 属于 `plan_tools`，synthetic denied observation 会保留 `node_id="plan_tools"` 和 `plan_internal=True` metadata。

## Persistence 层

`austere/core/persistence/` 定义 M5 的 snapshot 边界：

- `RunSnapshot` 是 schema-versioned 的持久化对象。
- `snapshot_run()` 把 live `Run` 投影成 JSON-safe snapshot。
- `restore_run()` 从 snapshot 重建 `Run`。
- `SavedRunRecord` 是轻量列表投影，包含状态、节点、summary、workspace 和坏快照错误。
- `SQLiteRunStore` 是默认后端，写入 `~/.austere/runs.sqlite3`；它把 run metadata、state、memory item、artifact、step、event 和 tool invocation journal 分表保存，autosave checkpoint 通过 `IncrementalRunStore.save_checkpoint()` 增量追加新 runtime 行。
- `FileRunStore` 是显式选择的 JSON snapshot 后端，写入 `~/.austere/<run_id>/snapshot.json`；它的 tool invocation journal 写入同目录 `tool_invocations.jsonl` sidecar；SQLite 与 file 后端互不自动迁移。
- `list_records()` 返回 `SavedRunRecord` 轻量投影；`list_resumable_records()` 返回当前 workspace 中可由无参数 `/resume` 选择的 waiting / executable incomplete 记录。SQLite 后端从索引表读取，File 后端从 JSON snapshot 扫描。坏 snapshot / schema 不兼容记录会标记为 `corrupted`，直接 `load()` 会抛 `SnapshotDecodeError` / `SnapshotVersionError`。

snapshot 不保存 graph、node、route callable、LLM/provider/executor 实例或 approval callback。恢复时由 app 层重新装配 graph。snapshot 的 graph metadata 会保存当前 `cwd`、完整 workspace 列表和工具模式，供 `/resume latest` 优先选择当前 workspace 的最近 run；没有匹配时才回退到全局最近 run。

新 snapshot 只在顶层 `events` 中保存 graph-level events；step-scoped events 保存在各自 `Step.events`。restore 逻辑仍兼容旧 snapshot 中顶层保存完整事件列表的格式。

`austere/core/tools/journal.py` 定义 tool invocation journal 的公共记录和状态；SQLite 和 File 后端分别实现持久化。恢复时，started 但无结果的调用标为 `unknown_after_crash`，terminal journal 结果可补回缺失的 `ToolObservation`，未 started 的 pending call 保持可 `/resume`。

## Context 层

`MemoryStore` 保存真实记忆项，当前包括 message、tool result、artifact ref 和 summary。

`austere/core/prompts/` 保存 prompt catalog、profile 和 assembler。ReAct、compact、planner 的 prompt 文本分别由 `react_profile()`、`compact_profile()`、`planner_profile()` 组装；最终仍渲染为 OpenAI-compatible messages 进入 `ContextWindow`。

`austere/core/instructions/` 保存运行期指令的轻量模型、source 和 resolver。默认 source 会把当前工作目录、workspace、OS/Python、当前年月、内建工具模式、外部 MCP 状态等稳定环境摘要，以及工作目录/workspace 根目录中的 `CLAUDE.md`、`AGENTS.md` 归一化为 `PromptLayer`；只有实际启用 bash/shell 工具时才会注入 shell env 策略，环境变量值和 API key 值不会进入 prompt。

`AdaptiveHistoryBuilder` 是 ReAct 默认 context builder：

1. prompt profile 渲染出的 system/user prompt layers
2. runtime instruction layers（ReAct 下合并进 system prompt）
3. latest summary
4. latest summary 之后的 message/tool-observation group
5. tool schemas

当估算 token 超过 `token_budget * compact_threshold` 时，它只填充 `TruncationReport`，不自行截断、不调用 LLM、不写 memory。compact 由 `ContextGateNode -> SummarizeNode` 显式完成。

plannable ReAct 在 `gate` / `llm` / `compact` 外包一层 `ReactPlanFilterContextBuilder`，过滤 `plan_internal=True` 的 memory item。planner 自己的 context builder 会先渲染 planner profile 和 runtime instruction layers，再把最近一次 `plan_request` 之前的可见 memory 交给普通 ReAct `llm` context builder 投影（默认是 `AdaptiveHistoryBuilder`），去掉其中的 system message 后，再投影当前 planner request、draft/clarification answer/review feedback 和 `plan_tools` observation。

## LLM 层

`austere/core/llm/` 定义 `BaseLLM`、`LLMCallResult`、`StreamChunk`、provider factory 和 OpenAI-compatible provider adapter。DeepSeek、OpenRouter 和 local provider 当前都继承 `OpenAICompatibleLLM`。

`openai_compatible.py` 把 SDK response/chunk 先转换成 raw dict，再通过纯函数解析：

- `parse_chat_completion_response()`
- `parse_chat_completion_stream_chunk()`
- `finish_chat_completion_stream()`

`recording.py` 在这个 raw 边界实现 LLM record/replay。record 模式保存 raw `chat.completion` response 或 streaming chunk；replay 模式不访问真实 API，也不实例化真实 OpenAI client，但仍把 raw dict 交给同一套 parser。它是测试基础设施：录制文件本身只是固定 API cassette，价值来自 pytest 用这些 raw fixture 回归 DeepSeek `reasoning_content`、OpenAI-style `reasoning`、tool call 分片、usage-only chunk、planner JSON mode 和 runtime 状态机等行为。

CLI 通过 `--llm-record` / `--llm-replay` / `--llm-fixture-dir` 暴露这套能力。fixture 只保存请求摘要和 raw provider 输出，不保存 API key、base URL、环境变量值、用户消息、system prompt、tool results、tool schema 或完整 provider 请求正文。详细格式见 `doc/llm_record_replay.md`。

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

内置节点包括 `ContextGateNode`、`LLMNode`、`LLMStructNode`、`ToolNode`、`SummarizeNode`、`HumanNode`、`PlanDraftNode`、`PlanToolNode`、`PlanClarifyNode`、`PlanReviewNode`。

`austere/core/agents/plannable_react.py` 复用 ReAct 图，并新增 planner 子图：

```text
plan_draft -> [plan_tools | plan_clarify | plan_review]
plan_tools -> plan_draft
plan_clarify -> plan_draft
plan_review -> [gate | plan_draft | stop]
```

`PlanDraftNode` 通过 `LLMStructNode` 调用 planner LLM，并为该次调用传入 `response_format={"type":"json_object"}`。`PlanToolNode` 使用 `PlanningToolExecutor`，它只允许 planner 看到和调用 `SAFE` / `READS_FS` 工具，并继续委托原 `PolicySet` 做 allow/deny/approval。`PlanClarifyNode` 通过 frontend 协议在第一版 draft 前收集必要用户澄清，回答仍标记为 plan-internal。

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

第一方工具按能力域拆分：

```text
austere.core.tools.safe_tools    # safe/web_search provider
austere.core.tools.filesystem    # filesystem toolset + provider
austere.core.tools.execution     # POSIX bash / Windows shell toolset + provider
```

第一方工具默认由内建 provider 暴露；这些 MCP stdio server module path 保留为外部兼容 adapter：

```text
austere.core.mcp.servers.safe_server
austere.core.mcp.servers.filesystem_server
austere.core.mcp.servers.bash_server
austere.core.mcp.servers.shell_server
```

默认 policy 会对 `WRITES_FS`、`RUNS_CODE`、`NETWORK`、`DANGEROUS` 风险工具请求审批。

内建 safe provider 注册以下 bounded safe 工具，并额外暴露 `web_search`（`NETWORK` 风险）：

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

`MCPToolProvider` 仅在用户显式提供 `--mcp-config` 时追加外部工具，支持 stdio 和 streamable-http；配置加载器支持 `${ENV}`、`${AUSTERE_PYTHON}`、headers、bearer auth、server default risk 和 per-tool risk override。

内建 filesystem provider 提供 `read_file`、`find_files`、`list_directory`、`grep`、`file_info`、`preview_update_file`、`write_file`、`update_file`。前六个标为 `READS_FS`，`write_file` / `update_file` 标为 `WRITES_FS`。host 模式下相对路径以第一个 workspace 为根；sandbox 模式只接受相对路径，并限制在私有临时目录中。`preview_update_file` / `update_file` 的 schema 都只接受 `path` 和 `edits` 列表；每个 edit 包含 `old_text`、`new_text` 和可选 `expected_replacements`，所有 edit 基于原始文件统一校验，匹配数不符或区间重叠时整体拒绝且不写文件。`preview_update_file` 返回 diff 后停止，`update_file` 校验通过后原子写入。

POSIX 执行工具的 schema 名称是 `bash`。Windows 执行工具的 schema 名称是 `shell`。TUI renderer registry 同时包含 `bash`、`shell` 和历史兼容名 `run_bash`。执行工具还支持 `run_in_background`（后台启动并返回 task id），配套 `bash_output` / `shell_output`（`READS_FS`）读增量日志、`bash_kill` / `shell_kill`（`RUNS_CODE`）停止任务。

## App 层 ↔ TUI 层的契约

`austere/app/frontend.py` 定义 `Frontend` Protocol，由多个子 Protocol 组合：

- `EventSink`：`on_event` / `reset_event_stream` / `flush_display`，由 `runners.py` 使用
- `PromptIO`：`read_prompt` / `wait_for_stop_signal`
- `ApprovalUI`：`request_tool_approval`，由 `ToolExecutor` 通过 approval_callback 调用
- `PlanClarificationUI`：`request_plan_clarification`，由 `PlanClarifyNode` 调用，返回 answer/defer/cancel
- `PlanReviewUI`：`request_plan_review`，由 `PlanReviewNode` 调用，返回 approve/reject/chat/defer/cancel
- `Screens`：`print_banner` / `print_help` / `print_messages` 等静态屏；除 banner 外都接受 `austere.app.views` 的 view-model dataclass
- `StatusBar`：`set_status` / `approval_mode_label` / `cycle_approval_mode`

`StopSignal` 是 app↔frontend 的 UI-neutral 停止信号。`NullFrontend` 是所有方法 no-op 的 fail-safe 默认实现（`request_tool_approval` 返回 denied 而非 auto-approve，`request_plan_clarification` 返回 defer，`request_plan_review` 返回 cancel，`wait_for_stop_signal` 永不返回）。`run_react_v2`、`run_plan_v2` 和 `resume_react_v2` 都支持无 UI 的 headless / SDK 调用。

`austere/app/views.py` 定义 slash-command 屏的 view-model dataclass（`MessagesView` / `StatsView` / `ToolsView` / `RunsView` / `SummaryView` / `ReplayView`）和对应 `build_*_view(runtime|memory)` 构造函数。`repl.py` 在调用 `frontend.print_*` 前先转换，把 `runtime.executor.provider.list()` / `runtime.list_saved_runs()` / `memory.items()` 这些"读 app/core 内部"的动作全部收敛到 app 层。

`austere.app` 下只允许 `cli.py` 一处 `from austere.tui import …`，用来装配 `TerminalFrontend`；`tests/test_runners_headless.py` 通过子进程 import 验证 `runners.py` 不会传递性拉入任何 `austere.tui.*`。`tests/test_app_views.py::test_tui_renderer_does_not_reach_into_runtime_or_memory_objects` 用 grep 守 renderer 不出现 `runtime.` / `memory.items` / `executor.provider` / `list_saved_runs` / `ItemKind` / `MemoryStore` 等 token。

## TUI 层

`austere/tui/frontend.py::TerminalFrontend` 是 `Frontend` 的终端实现，持有：

- `PromptSession`（lazy，per-instance；不再是模块全局）
- 状态 dict（model / reasoning / mcp / trust 等 toolbar 字段；不再是模块全局 `UI_STATUS_V2`）
- 一份 `PolicySet` 引用，用于 Shift+Tab 循环切换 `policy.approval_mode`（与 `ToolExecutor` 共享同一实例）
- 终端输入所有权计数，用来让 Esc stop listener 在普通 prompt 或审批菜单读 stdin 时暂停，避免多个 reader 互相吞键

其余 TUI 模块仍保留 TUI 内部职责：

- streaming `TEXT_DELTA` 进入 `DisplayManager.feed_markdown()`
- `plan_draft` 的 `TEXT_DELTA` 只显示 thinking spinner；澄清问题由 plan clarification 面板展示，完整草稿由 plan review 面板展示
- `THINKING_DELTA` 显示 spinner，不打印原始 reasoning
- tool call/result 通过 `tool_renderers.py` 注册表渲染
- read-only filesystem 成功结果默认静默
- `write_file` / `update_file` 在 approval 阶段展示基于真实文件计算的 `ToolPreview`（带行号、GitHub 风格的彩色 review diff：删除行暗红底、新增行暗绿底，字体保持原色），preview 由 `ToolExecutor` 在审批前通过 provider 的 `preview()` 钩子附加、仅审批期存在、不写入快照；`update_file` 没有 preview 时按 `edits` 逐块生成参数级 fallback diff；`preview_update_file` / `update_file` result 阶段也会展示 diff，使 auto-approve 或只读预览的修改计划在 timeline 留痕
- `bash` / `run_bash` / `shell` 在 approval 阶段展示完整命令，result 阶段解析尾部 `[exit code: N]`
- `POLICY_DECIDED(allow)` 静默，`POLICY_DECIDED(require_approval|deny)` 渲染提示
- `CONTENT` 不渲染，避免和 `TEXT_DELTA` 重复

approval 面板曾位于独立的 `tui/approval.py`，现已并入 `TerminalFrontend.request_tool_approval`。auto-approve 短路也已从 UI 层迁到 `ToolExecutor._approve`（基于 `PolicySet.approval_mode`，支持 `manual` / `fs_auto` / `auto`）。

plan clarification 面板位于 `TerminalFrontend.request_plan_clarification`，用 Rich Markdown 展示问题并读取一次性回答；空回答或 Ctrl-C 返回 defer。plan review 面板位于 `TerminalFrontend.request_plan_review`，用 Rich Markdown 展示当前计划版本，并通过 prompt_toolkit 菜单返回 approve、reject with feedback 或 chat with planner；Esc/Ctrl-C 返回 defer。这个菜单不绑定 Shift+Tab，避免把批准计划和工具 auto-approve 混为一类操作。

运行中的轮次由 `TerminalFrontend.wait_for_stop_signal()` 监听 `Esc`。该方法只返回 `StopSignal`；真正的取消和状态写入在 `austere/app/repl.py`，状态键统一来自 `austere.core.runtime.interrupts.InterruptStateKey`。LLM 停止产生 partial assistant message + interrupted metadata；工具停止产生 denied/canceled `ToolObservation`。

## 当前测试

```bash
uv run pytest
uv run pytest tests
uv run pytest tests/tui
```
