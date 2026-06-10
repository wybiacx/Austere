# Austere 架构速览

Austere 是一个独立的 runtime-first agent 框架和 CLI/TUI 项目。当前仓库聚焦可恢复的 graph runtime、工具/MCP 策略、终端交互、持久化和相关测试。

## 顶层结构

```text
austere/
├── api/    # public Python SDK: ask / Client / result types / errors
├── core/   # runtime、graph、context、LLM、tools、MCP、persistence
├── app/    # CLI、REPL loop、runtime 装配、graph runner、Frontend Protocol、SDK factory
└── tui/    # TerminalFrontend (Rich/prompt_toolkit) + display + renderers
```

`austere.api` 是稳定公共 SDK 边界，提供 `austere.ask`、`austere.Client`、结构化 result types 和 SDK 错误类型；它通过 `austere.app.factory` 装配 headless runtime，外部用户不需要直接理解 `AgentRuntimeV2`、runner、frontend 或 policy。

除 `austere/app/cli.py` 负责构造 `TerminalFrontend` 外，app 层不 import `tui`：app 只依赖 `austere.app.frontend.Frontend` 这个 Protocol。`tui` 提供终端实现 `TerminalFrontend`，由 `cli.py` 装配传入。headless / SDK 嵌入使用 `NullFrontend`（`run_react_v2` / `run_plan_v2` / `resume_react_v2` 的默认值或默认事件前端）。

## Core

`austere.core` 是可复用运行时层：

- `runtime/`：`Run`、`RunState`、`Step`、`StepOutput`、`Usage`、`Event`、`EventKind`、plan clarification/review/state helper
- `orchestration/`：`Graph`、`Edge`、`ConditionalRoute`、`CompiledGraph`、`GraphEngine`、`Node`
- `orchestration/nodes/`：`ContextGateNode`、`LLMNode`、`LLMStructNode`、`ToolNode`、`SummarizeNode`、`HumanNode`、`PlanDraftNode`、`PlanToolNode`、`PlanClarifyNode`、`PlanReviewNode`
- `context/`：`MemoryStore`、`ContextWindow`、`AdaptiveHistoryBuilder`、`FullHistoryBuilder`、token counter
- `instructions/`：environment / project instruction source、`InstructionBundle`、resolver
- `prompts/`：prompt catalog、profile、assembler
- `artifacts/`：`Artifact`、`ArtifactRef`、`ArtifactStore`、`InMemoryArtifactStore`
- `llm/`：`BaseLLM`、OpenAI-compatible adapter、raw record/replay、DeepSeek/OpenRouter/local provider、`LLMFactory`
- `tools/`：tool schema、call、result、observation、policy、executor、local/MCP provider
- `mcp/servers/`：safe、filesystem、bash、shell 本地 stdio MCP adapter
- `persistence/`：run snapshot codec、`RunStore`、`SQLiteRunStore`、`FileRunStore`

## App

`austere.app` 是交互应用层：

- `cli.py`：`austere` 命令入口；唯一允许 `from austere.tui` 的 app 文件，负责装配 `TerminalFrontend`
- `config.py`：provider/model/env 解析；同时把 DeepSeek/OpenRouter reasoning 环境变量归一化为 OpenAI-compatible 请求参数
- `factory.py`：headless runtime factory；供 `austere.api` 和其他嵌入场景复用 CLI 同源的 provider/workspace/tool/policy/run store 装配逻辑
- `runtime.py`：`AgentRuntimeV2`，装配 LLM、provider、executor、run store、context builder 和 `PolicySet`
- `runners.py`：普通 ReAct、plan turn 和 resume 执行；`run_plan_v2` 从 `plan_draft` 入口启动 planner 子图
- `repl.py`：slash command REPL；接受 `frontend: Frontend`，所有用户可见输出/输入都走 frontend 方法
- `frontend.py`：`Frontend` Protocol（拆成 `EventSink` / `PromptIO` / `ApprovalUI` / `PlanClarificationUI` / `PlanReviewUI` / `Screens` / `StatusBar` 子 Protocol）+ `StopSignal` + `NullFrontend` 默认实现
- `views.py`：slash command 屏的 view-model dataclass（`MessagesView` / `StatsView` / `ToolsView` / `RunsView` / `SummaryView` / `ReplayView`）和对应的 `build_*_view(runtime|memory)` 构造函数；`repl.py` 在调用 `frontend.print_*` 前先转换，使 tui renderer 不必读 runtime/memory 内部

CLI 的普通输入路径仍是 ReAct；`@planner <task>` 和 `/plan <task>` 都接入 plannable ReAct 的 planner 子图。`austere.core.agents` 同时暴露 `build_react_graph` 和 `build_plannable_react_graph`。

Provider 配置在 `austere.app.config.resolve_config()` 中集中解析：DeepSeek 默认写入 `extra_body.thinking.type=enabled` 并设置 `reasoning_effort=high`，也可用 `DEEPSEEK_THINKING_TYPE=enabled|disabled` 和 `DEEPSEEK_REASONING_EFFORT=high|max` 覆盖（`low` / `medium` 映射到 `high`，`xhigh` 映射到 `max`）；thinking 为 `disabled` 时不传 `reasoning_effort`。OpenRouter 默认写入 `extra_body.reasoning.effort=medium`，也可用 `OPENROUTER_REASONING_EFFORT=none|minimal|low|medium|high|xhigh` 覆盖，未设置或无效时回到默认 `medium`。

CLI 默认启用内建 first-party host tools，workspace 是当前目录。host mode 在 POSIX 上默认暴露 `safe`、`filesystem`、`bash`，在 Windows 上默认暴露 `safe`、`filesystem`、`shell`。`--tool-mode sandbox` 切换内建工具模式；`--mcp-config` 追加用户 JSON MCP server 配置；`--trust` 把内建 bash/shell blocklist 放宽到仅 hard red line（详见工具策略一节）。

## Prompt 和 Instructions

`austere.core.prompts` 保存静态 prompt catalog、profile 和 assembler。`austere.core.instructions` 负责把运行期环境和项目指令归一化为 `PromptLayer`：默认包含当前工作目录、workspace、OS/Python、当前年月、内建工具模式、外部 MCP 状态等稳定环境说明，以及工作目录/workspace 根目录中的 `CLAUDE.md`、`AGENTS.md`。只有实际启用 bash/shell 工具时才会注入 shell env 策略，环境变量值和 API key 值不会写入 prompt。

`AgentRuntimeV2` 在装配 context builder 前解析 `InstructionBundle`。普通 ReAct 的 `gate` / `llm` 通过 `AdaptiveHistoryBuilder(instruction_layers=...)` 注入；planner 的 `PlanDraftContextBuilder` 单独接收同一批 layers，因为 planner 会剔除 prior ReAct context 中的 system messages。compact context 不注入项目指令，摘要完成后下一轮会重新注入当前静态 instructions。

## TUI

`austere.tui` 是 `Frontend` Protocol 的终端实现：

- `frontend.py`：`TerminalFrontend`，持有 `PromptSession`、status dict 和共享的 `PolicySet` 引用；Shift+Tab 循环切换 `policy.approval_mode`
- `events.py`：按 `EventKind` 分发到 handler；由 `TerminalFrontend.on_event` 调用
- `display.py`：Rich `Live` 管理 thinking spinner 和 streaming markdown（仍是 TUI 内部单例，受 Rich 单 Live 约束）
- `tool_renderers.py`：工具调用和结果渲染注册表
- `prompt.py`：保留 `PROMPT_STYLE` / `V2CommandCompleter` / `_build_select_app` 等无状态数据与辅助；session 生命周期已收进 `TerminalFrontend`
- `renderer.py`：banner、help、stats、messages、run replay 等静态屏函数（被 TerminalFrontend 的 `print_*` 方法包装）；只消费 `austere.app.views` 的 view-model dataclass，不读 `runtime.*` / `memory.items()` / `executor.provider` / `list_saved_runs`。`tests/test_app_views.py` 用 grep 守这条契约

approval 面板是 `TerminalFrontend.request_tool_approval` 的一部分，不再是独立模块（旧 `tui/approval.py` 和 `tui/state.py` 已删除）。auto-approve 短路在 `ToolExecutor._approve` 中根据 `PolicySet.approval_mode` 完成，支持 `manual` / `fs_auto` / `auto`，UI 只负责切换这个模式。需要审批时，`ToolExecutor` 会先经 provider 的可选 `preview(name, args)` 钩子取得只读 `ToolPreview`（`austere.core.tools.preview`）并附加到 `ToolInvocation.preview`——best-effort、仅审批期存在、不进 snapshot；`update_file` / `write_file` 的 preview 复用工具自身的校验与 diff 逻辑（保证审批所见即执行所做），TUI 据此渲染基于真实文件、带行号的 GitHub 风格 review diff。`update_file` 没有 preview 时按 `edits` 逐块渲染参数级 fallback diff；普通 READS_FS 工具 `preview_update_file` 在 result 阶段渲染它返回的 diff。plan clarification/review 面板分别是独立的 `TerminalFrontend.request_plan_clarification` / `TerminalFrontend.request_plan_review`，返回 answer/defer/cancel 或 approve/reject/chat/defer/cancel，不绑定 Shift+Tab auto-approve。

运行中的轮次可以按 `Esc` 请求停止。终端实现只把按键转成 `StopSignal`，app 层 `repl.py` 负责取消 graph task 并把 `InterruptStateKey.USER_STOP_REQUESTED` / `InterruptStateKey.CANCEL_REASON` 写入 `RunState.data`。TUI 的 stop listener 会在普通 prompt 或审批菜单持有终端输入时让出，避免两个 prompt_toolkit reader 同时消费 stdin；审批菜单中的 `Esc` / `Ctrl-C` 仍只表示取消当前审批。

`EventKind.CONTENT` 不渲染，因为主输出已经通过 `TEXT_DELTA` 流式展示；再渲染会重复打印。`POLICY_DECIDED(allow)` 静默，`POLICY_DECIDED(require_approval|deny)` 会渲染策略提示；`APPROVAL_REQUIRED` 和 provider invocation 细节保持静默，避免和 tool call/result UI 重复。

## Plannable ReAct

默认 runner 现在装配 `build_plannable_react_graph()`。普通用户输入从 `gate` 进入，行为等同 ReAct；`@planner <task>` / `/plan <task>` 由 `AgentRuntimeV2.begin_plan_turn()` 追加带 `plan_internal=True` 的 `plan_request` 消息，并把 `current_node` 设为 `plan_draft`。

planner 子图拓扑：

```text
plan_draft -> [plan_tools | plan_clarify | plan_review]
plan_tools -> plan_draft
plan_clarify -> plan_draft
plan_review -> [gate | plan_draft | stop]
```

`PlanDraftNode` 使用 planner system prompt、runtime instruction layers 和 `LLMStructNode` 输出结构化 JSON decision；`LLMStructNode` 调用 LLM 时传入 `response_format={"type":"json_object"}`。需要用户澄清时路由到 `PlanClarifyNode`，可以计划时把 JSON 中的 Markdown plan 送到 review。它的 context 先用普通 ReAct `llm` context builder（通常是 `AdaptiveHistoryBuilder`）投影进入 planner 前的可见对话上下文并去掉其中 system messages，再包含当前 plan loop 的 request、draft、clarification answer、review feedback 和 `plan_tools` observation。如果模型请求工具，则进入 `PlanToolNode`。planner 的工具 provider 是 runtime provider 的只读视图，只列出 `SAFE` / `READS_FS` 工具，并继续走同一份 `PolicySet`。`PlanClarifyNode` 调用 `Frontend.request_plan_clarification()`：answer 会作为 plan-internal user message 写回并回到 `plan_draft`；defer 会暂停在 `plan_clarify`；cancel 会标记计划 canceled 并结束当前图。`PlanReviewNode` 调用 `Frontend.request_plan_review()`：approve 时把 approved plan 写入 `state.data["plan"]`，并追加一条 `react_context=True` / `plan_approved=True` 的 user message；reject/chat 会把反馈作为 plan-internal user message 写回并回到 `plan_draft`；defer 会暂停在 `plan_review`；cancel 或未知 action 标记计划 canceled 并结束当前图。

ReAct context builder 会过滤 `plan_internal=True` 的 memory item，只保留显式带 `react_context=True` 的批准计划。因此执行 agent 看到的是“用户批准了以下计划”，不会看到 planner 草稿、审阅反馈或只读工具观察。

## 持久化和恢复

默认持久化后端是 `SQLiteRunStore`，写入：

```text
~/.austere/runs.sqlite3
```

SQLite schema 将 run metadata、state、memory item、artifact、step、event 和 tool invocation journal 分表保存，并为 `/runs`、状态和时间查询保留索引。autosave checkpoint 走 `IncrementalRunStore.save_checkpoint()`：每个 node boundary 更新 run state 和 metadata，并只追加新 memory/step/event/artifact 行。`FileRunStore` 仍可通过 `--run-store file` 显式使用，写入 JSON snapshot：

```text
~/.austere/<run_id>/snapshot.json
```

File 后端的工具调用 journal 写在同目录 sidecar：

```text
~/.austere/<run_id>/tool_invocations.jsonl
```

SQLite 与 file 后端互不自动迁移；选择哪个后端，就只读取该后端保存的 runs。

snapshot / record 的 graph metadata 会记录当前 `cwd`、完整 workspace 列表和工具模式。`/resume latest` / `--resume` 先在保存 metadata 的 workspace 中查找与当前 workspace 有交集的最近 run；没有命中时才回退到全局最近 run，并在 REPL 中提示用户。交互式无参数 `/resume` 会先继续当前已加载的可执行 run；当前 run 不能直接继续时，才展示当前 workspace 的可恢复 saved-run 选择器。

恢复粒度是 node boundary：

- node 执行前，`RunState.current_node` 指向即将执行的 node
- node 成功并完成路由后，`current_node` 指向下一个 node
- graph pause 后，`current_node` 指向暂停的 node
- graph 完成后，`current_node = None`
- node 失败后，`current_node` 保持失败 node，供恢复时重试

snapshot 不序列化 `CompiledGraph`、node callable、LLM/provider/executor 实例或 approval callback。恢复时由 app 层重新装配 graph，再把恢复出来的 `Run` 交给 `GraphEngine`。

`RunStore.list_records()` 提供轻量 `SavedRunRecord` 投影，供 `/runs`、`/prune-runs --done` 和 workspace-aware latest 选择使用；`RunStore.list_resumable_records(workspace_keys, limit=...)` 专供无参数 `/resume` 的 saved-run 选择。SQLite 后端从索引表读取 record，File 后端从 JSON snapshot 扫描 record。record 包含 run id、graph、状态、当前节点、更新时间、summary、主 workspace、完整 workspaces，以及坏快照/坏记录的错误文本。无法解码或 schema 不兼容的 snapshot / record 在 record 中标为 `corrupted`；直接 `load()` 同一 run 会抛 `SnapshotDecodeError` 或 `SnapshotVersionError`。

如果运行在 LLM 已经写出 tool calls、但 tool result 尚未写入时中断，`RunState.data[InterruptStateKey.CANCEL_REASON]` 会保存中断原因。下一次普通用户输入会由 `AgentRuntimeV2.begin_turn()` 为所有 pending tool calls 补 synthetic denied `ToolObservation`，让 OpenAI-shaped chat history 重新合法；`/resume` 则继续同一个可执行的未完成运行。

工具执行本身由 invocation journal 记录生命周期：`planned`、policy decision、approval required/approved/denied、`started`、completed/failed/denied/canceled，以及 `unknown_after_crash`。`ToolNode` 在执行前写 planned，`ToolExecutor.execute()` 是后续 policy、approval、provider invoke 和 terminal 状态的唯一入口。恢复时，如果调用已经 `started` 但没有 terminal result，会标记为 `unknown_after_crash` 并补入 warning observation；如果 terminal result 已进 journal 但还没进入 memory，会恢复缺失的 `ToolObservation`；尚未开始的 pending call 保留给 `/resume`。被拒绝工具的 `continue_batch` / `continue_graph` 语义会随 journal 恢复。

ReAct 的普通最终回复会路由到 `HumanNode`，暂停在 `current_node="human"` 并设置 `awaiting_human`。这是等待用户输入的 pause，不是完成状态：snapshot 中 `done=false`，`/runs` 显示 `waiting`。加载 waiting run 后，用户输入下一条普通消息时会设置 `human_input_ready`，再从 `human -> gate` 继续。

plan clarification/review 依赖当前 frontend 的回调：snapshot 可能在 node boundary 停在 `current_node="plan_clarify"` 或 `current_node="plan_review"`。恢复时不会序列化 callback；app 层重新装配 graph，并通过当前 frontend 再次请求澄清或审阅。TUI clarification 空回答或 Ctrl-C、review Esc/Ctrl-C 都会返回 defer 并保持 pause；headless `NullFrontend` 对 clarification 返回 defer、对 review 返回 cancel，避免无 UI 场景自动执行未审阅计划。普通新输入会按普通 ReAct 输入继续。

LLM stream 阶段收到用户 stop 时，`LLMNode` 保存已生成的可见文本并附加停止 marker，同时通过 `NodeResult.message_metadata` 写入 `interrupted` / `partial` / `reason` / `canceled_by` 等 memory metadata。工具阶段收到用户 stop 时，`ToolNode` 保留已完成 observation，并把当前和剩余 tool calls 记录为 denied/canceled observation。

## 工具安全

工具策略统一在 `ToolExecutor.execute()` 中执行。默认 app policy 对 `WRITES_FS`、`RUNS_CODE`、`NETWORK`、`DANGEROUS` 风险工具请求人工审批。默认 first-party provider 暴露 safe、filesystem 和平台执行工具；planner 模式额外包一层只读 provider：即使基础 provider 有写文件、执行代码、网络或危险工具，planner 也不能列出或调用它们。

MCP provider 支持 stdio 和 streamable-http transport，用户 JSON 配置支持 bearer auth、headers、环境变量占位、server default risk 和 per-tool risk override。

filesystem MCP server 暴露 `read_file`、`find_files`、`list_directory`、`grep`、`file_info`、`preview_update_file`、`write_file`、`update_file`。默认配置把前六个标为 `READS_FS`，把 `write_file` / `update_file` 标为 `WRITES_FS`。host 模式把相对路径解析到第一个 workspace，并限制所有真实路径位于允许 workspace 内；sandbox 模式只接受相对路径，并限制在私有临时目录中。`preview_update_file` / `update_file` 接收相同的 `path` 和 `edits` 列表，所有 edit 基于原始文件统一校验，匹配数不符或区间重叠时整体拒绝；前者只返回 diff，后者通过后一次性原子写入。

bash MCP server 提供多层防护：workspace path guard、命令 blocklist、rm 目标检查、资源限制、敏感环境过滤、关闭子进程 stdin、stdout/stderr runtime 临时文件捕获、进程组清理、bounded timeout cleanup 和输出截断。sandbox 模式要求 Linux `unshare --net`，缺失时会启动失败；host 模式不承诺网络隔离。Windows 使用 `shell_server`/`shell`，通过 PowerShell/cmd 后端执行命令，具备敏感 env 过滤、workspace path guard、命令 blocklist、删除目标检查、关闭子进程 stdin、stdout/stderr runtime 临时文件捕获、进程树超时清理、bounded timeout cleanup 和输出截断，但只支持 host 模式。它们都不是完整文件系统沙箱；更强隔离需要 mount/pid namespace 或 OS-specific sandbox。

bash/shell 输出不会直接依赖 subprocess PIPE+`communicate()` 等待 EOF，而是由 shell wrapper 写入 runtime 临时文件，退出后读取并截断。因此 `cmd &` / `command &` 正常启动的后台任务即使继承 stdout/stderr 句柄，也不会阻塞工具结果；wrapper 正常退出后后台任务可继续运行。需要持续查看后台输出时，应把日志显式重定向到 workspace 内文件，例如 `> server.log 2>&1`。timeout 仍针对 shell wrapper 生效，超时清理继续覆盖 POSIX 进程组或 Windows 进程树。

bash/shell 的 workspace path guard 是 role-aware 的静态辅助防线：命令位允许 workspace 内启动器（如 `.venv/bin/python` / `node_modules/.bin/*`）即使 symlink 到系统解释器，host 模式也允许字面绝对 executable 作为命令位；普通文件参数、重定向目标、删除目标和字面越界绝对路径仍按 workspace 边界校验。HTTP(S) URL、fd 重定向和平台安全设备不会被当作文件路径；`file://` URL 按本地文件访问处理。

命令 blocklist 分两级。`_HARD_RED_LINE`（不可逆磁盘/引导/备份破坏、提权、fork bomb、mount/chroot、覆盖系统配置）无条件拒绝；当 `.exe`/`.com`/全路径/引号变形可能绕过模式时，按归一化命令名匹配（如 `format.com`、`cipher.exe`）。`_GUARDED`（联网、下载、权限/服务改动、间接执行通道）默认拒绝，由 `--trust` 放开 first-party execution。`--trust` **不是安全边界**：放开内联解释器后 workspace 路径守卫退化为 best-effort（运行时构造的越界路径会漏过），host 模式也没有 OS 级隔离，所以 trust 下真正的防线是逐条人工审批；sandbox 模式仍能限制爆炸半径。外部 MCP execution server 的 trust 由用户在 config args 中配置，TUI 的 `trust` / `non-trust` 标记由实际生效的 first-party execution config 和外部 MCP execution server 参数（`AgentRuntimeV2.execution_trust_active()`）推导。
