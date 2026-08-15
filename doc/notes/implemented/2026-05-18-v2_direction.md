# Austere 设计方向

> 创建 2026-05-18 · 最后修改 2026-08-15

本文记录 Austere 作为独立 runtime-first agent 框架的设计方向。当前仓库的主要代码路径为：

```text
austere/api/    # public Python SDK：ask / Client / structured results
austere/core/   # runtime-first 核心框架
austere/app/    # CLI、REPL、runtime 装配、headless factory
austere/tui/    # Rich/prompt_toolkit 终端交互
```

## 为什么需要 runtime-first

早期学习型 agent 代码已经能展示 tool calling loop、流式输出、MCP 工具接入、REPL/TUI，以及多阶段 graph 等模式。但继续扩展复杂 agent 编排时，大型 Agent 类会暴露几个问题：

- phase 固化在类方法中，不易组合、恢复或观测。
- loop、tool policy、history、event callback 混在一起。
- tool result 被拍平成字符串，结构化信息丢失。
- approval 只有布尔开关，缺少风险、scope、audit 的统一模型。
- 一次运行没有稳定的 run id、step trace、typed event 和恢复点。

Austere 的方向是把 Agent 做成 graph/runtime 的薄封装。真正的底层抽象是 `Run`、`Graph`、`Node`、`ContextBuilder`、`ToolExecutor`、`ArtifactStore` 和 `RunStore`。

## 已经落地的阶段

- M0：跑通最小 ReAct graph。
- M1：把多节点条件路由、工具 loop 和 per-node context 落到 `CompiledGraph + GraphEngine + LLMNode + ToolNode + ConditionalRoute`。
- M2：补齐 `PolicySet`、approval/denial、artifact refs、tool audit event、MCP provider。
- M3：实现 `AdaptiveHistoryBuilder`、`ContextGateNode`、`SummarizeNode` 和 compact route。
- M4：typed runtime event 接入 Rich TUI，并通过 `austere` CLI 提供 ReAct REPL。
- M5：实现 schema-versioned run snapshot、`FileRunStore`（后续已移除）、node-boundary checkpoint/resume、`/runs`、`/save`、`/resume` 和 CLI `--resume`。
- M5 后续硬化：pending tool calls 中断后记录 `InterruptStateKey.CANCEL_REASON`，下一次 redirect prompt 前合成 denied tool observations；snapshot 顶层事件去重，只保留 graph-level events；TUI 支持 `Esc` 停止当前轮；ReAct 引入 `HumanNode` 和 graph pause，让普通最终回复后等待下一条用户输入；saved-run 列表、删除、done pruning、workspace-aware latest resume 和坏快照 reporting 已落地。
- M5 持久化演进：`SQLiteRunStore` 成为默认后端，根 `~/.austere/runs.sqlite3` 只保存索引，真实数据写入 `~/.austere/runs/<run_id>/run.sqlite3` 和 per-run object store；autosave checkpoint 走增量写入，`/runs` 与无参数 `/resume` 的 saved-run 选择从 SQLite 索引记录读取。`FileRunStore` 曾作为 `--run-store file` 的显式 JSON snapshot 后端，后续已移除；`InMemoryRunStore` 可通过 `--run-store memory` 用于纯内存场景。
- Tool invocation journal 第一版：`ToolNode` / `ToolExecutor` 记录 planned、policy/approval、started 和 terminal 状态；SQLite 后端把 journal 写入 per-run 数据库，根索引只保留 invocation 到 run 的路由；恢复可补 missing terminal observations、标记 `unknown_after_crash`，并保留拒绝路径的 batch/graph 控制语义。
- Rollback 第一版：新增 `/checkpoints` 和 `/rollback [checkpoint_id|--last-turn] [--force]`，checkpoint snapshot 可恢复 conversation/runtime state；内建 filesystem `write_file` / `update_file` 记录 workspace mutation，支持预览冲突、反向恢复文件内容，并对非可逆外部副作用给出 warning。
- M6：产品化 planner 子图（`@planner <task>` / `/plan <task>`）；planner 只使用 safe/read-only/user-input tools，必要用户决策通过 `ask_user_question` 完成，前端提供独立 plan review，approve 后把批准计划交给 ReAct 执行，用户问题回答/reject/chat 回到 planner 修订。（后续已迁移：planner 子图折叠为持久 plan mode 状态标志，plan review 改走 `exit_plan_mode` 工具审批，独立 review 端口与 handoff 协议移除。）
- SDK 第一版：新增 `austere/api/` 公共边界，提供 `austere.ask`、`austere.Client`、结构化 result types 和 SDK 错误类型；`austere.app.factory` 负责复用 app 层配置装配 headless runtime。
- Memory 第一版：跨 run 的 Markdown memory 存储（默认 `~/.austere/memory/`，分 `global/` 与 `projects/<workspace_id>/`），通过 `austere://memory/` 资源（`MemoryResourceHandler`）和 filesystem 工具读写，并由 `memory_instruction_source` 注入根/索引/使用规则；默认开启，`--no-memory` / SDK `memory_enabled=False` 可关。
- Skills 第一版：按需加载的 skill 指令手册子系统。三层 registry（built-in < global < project）发现 skill，name + description 注入 prompt manifest（progressive disclosure），完整 `SKILL.md` 正文由 `skill` 工具（SAFE）或 `/skill` 命令按需加载；`/skill reload` 刷新发现缓存和 instruction bundle。随包发布 `skill-creator` 和 `skill-installer` 两个 built-in skill。
- Filesystem toolset 重构：`toolset.py` 从巨型实现收敛为 facade / per-provider state binder，具体逻辑拆到 `state.py`、`paths.py`、`reads.py`、`search.py`、`replace.py`、`mutations.py`、`writes.py` 和 `common.py`；filesystem path 统一支持 absolute path、workspace-relative path（两种工具模式都以 workspace 为作用域）和受支持的 `austere://` resource URI，provider schema 同步保留路径能力与 file/directory 目标语义。

## 当前核心原则

- History 不等于 provider messages；`HistoryStore` 存 run history，`ContextBuilder` 负责投影。
- Graph 是纯拓扑；`CompiledGraph` 承载 context builder、initial state 和 metadata。
- node 间 tool call 主协议是 `RunState.pending_tool_calls`。
- 普通新输入可以 redirect 一个未完成运行，但必须先补齐 pending tool calls 的 synthetic denied observations；`/resume` 表示继续可执行的原任务。ReAct waiting-human pause 是例外：下一条普通用户消息才是继续入口。
- `LLMNode` 只调用模型，不持有工具 executor。
- `ToolNode` 只适配 graph/runtime 语义，工具策略统一交给 `ToolExecutor.execute()`。
- tools 层发 `ToolAuditEvent`，由 `ToolNode` 适配成 runtime `EventKind`。
- 大型工具结果进入 `Run.artifacts`，history/context 只保留 `ArtifactRef` 和 summary。
- compact 是显式 graph 路径，不是 context builder 的隐式副作用。
- resume 粒度固定为 node boundary，`RunState.current_node` 表示下一次要执行的 node，或 graph pause 时的暂停 node。
- rollback checkpoint 是用户撤销时间线，独立于 `current_node` resume 指针；成功 rollback 会恢复 snapshot 并清理被回滚时间线之后的 checkpoint/mutation。
- 应用层 (`app/`) 不依赖具体 UI：通过 `AgentSession`、`RunEventSink`、`UserInteractionPort` 和 shared view models 与具体平台解耦。`TerminalAdapter` 是终端实现；headless/SDK 的 `AgentSession` 默认使用 `NULL_RUN_EVENT_SINK` 和 `DENY_USER_INTERACTION_PORT`，而 `run_react_v2` 等 runner 只接收 `on_event` 回调（默认 `None`），天然可在无 UI 环境下执行。
- 公共 SDK 边界在 `austere/api/`；外部嵌入优先使用 `austere.ask` / `austere.Client`，避免直接依赖 `AgentRuntimeV2`、runner、session、policy 等内部装配细节。
- 用户停止当前轮是 terminal `ReplUI.wait_for_stop_signal()` 返回的 UI-neutral `StopSignal`；`AgentSession.request_stop()` 负责取消 active run task 并写入 `RunState.data`，core 节点只读取 `austere.core.runtime.interrupts` 中的状态枚举。
- slash-command 屏跨 app↔tui 的数据形状是 `austere.app.views` 的 view-model dataclass；tui renderer 不直接读 runtime/history/provider/persistence 对象，第二种前端（Web/SDK）可以复用同一组 view model。
- approval 模式是 `PolicySet.approval_mode` 字段，由 `ToolExecutor` 读取；前端只负责在 `manual` / `auto_edits` / `auto` 间切换，不再持有自己的审批模式全局状态。
- user-input questions 是独立交互端口，不复用普通工具 approval；`RiskLevel.USER_INPUT` 不会被 auto approval 跳过，`DenyUserInteractionPort` 对用户问题默认 denied，TUI 用户问题菜单不绑定 Shift+Tab auto-approve。plan review 不是独立端口：计划审阅就是 `exit_plan_mode` 的普通工具审批（deny 携 feedback 打回修订）；`auto` 审批模式在回调之前自动放行。
- plan mode 是持久 run-state 标志：规划消息是普通历史，不再使用 `plan_internal` 过滤或 `react_context=True` 的 handoff 投影（这两个 metadata 字段仅为读取旧持久化运行而保留）。

## 当前默认体验

`Austere` CLI 默认：

- provider: `deepseek`
- model: provider-specific 默认；内置 preset 只有 DeepSeek (`deepseek-v4-pro`) 和 OpenRouter (`openai/gpt-5.4-mini`)；local / Anthropic / OpenAI 通过 `setting.json` alias 配置
- external MCP: 默认不启用；内建 first-party safe / filesystem / git（只读）/ execution / skill 工具默认启用
- tool mode: CLI 隐式默认在 Linux / macOS 优先 `sandbox`，无 OS 沙箱后端时降级 `host` 并打印一条 info；Windows 落 `host`。显式 `--tool-mode sandbox` 在无后端主机仍 fail-closed 报错而不降级。SDK / headless（`AgentRuntimeV2`）默认仍是 `host`
- workspace: 当前目录
- run store: 默认 `sqlite`，根索引为 `~/.austere/runs.sqlite3`，真实 run 数据在 `~/.austere/runs/<run_id>/`；可用 `--run-store memory` 切到纯内存后端（不写磁盘）
- memory: 默认开启，存储在 `~/.austere/memory/`，模型经 `austere://memory/` 资源读写；可用 `--no-memory` 关闭
- skills: 默认开启，三层 registry（built-in / global `~/.austere/skills/` / project `.austere/skills/`）发现 skill，name + description 注入 prompt，`skill` 工具和 `/skill` 命令按需加载完整指令

LLM 参数统一在 `~/.austere/setting.json` 配置（见 `doc/setting_json/README.md`），**参数类环境变量已废除**，改用 model 的 `params`（raw 透传）。无文件时的内置默认：DeepSeek thinking `enabled` + reasoning effort `high`（thinking `disabled` 时不传 effort）；OpenRouter reasoning effort `medium` 并按 run 注入 `session_id`。Anthropic/OpenAI/local 通过标准 adapter alias 配置。runtime 三参 `token_budget`/`compact_threshold`（默认 `0.9`）/`max_steps` 由 `resolve_runtime_settings` 解析（CLI > 文件 per-model > provider `defaults` > 内置）；per-model `capabilities` 覆盖各 LLM 类默认（只覆盖显式字段）。

常用命令：

```bash
uv run python -m austere
uv run python -m austere --resume
uv run python -m austere --resume <RUN_ID>
uv run python -m austere --tool-mode sandbox
uv run python -m austere --mcp-config config/mcp.local.json
uv run python -m austere --provider openrouter
uv run python -m austere --minimal-env --env-allow PATH,VIRTUAL_ENV
```

REPL 中普通输入走 ReAct；`@planner <task>` 和 `/plan <task>` 会进入持久 plan mode，必要时通过 `ask_user_question` 请求用户决策，计划在本次规划会话的命名计划文件（`austere://plans/<name>.md`）中用 `write_plan`/`update_plan` 起草修订，再以无参 `exit_plan_mode` 提交审批；批准后在同一 ReAct 图中执行，裸 `/plan` 显式退出。

默认工具组合：host mode 在 POSIX 上启用内建 `safe`、`filesystem`、`git`（只读）、`bash`、`skill`，在 Windows 上启用内建 `safe`、`filesystem`、`git`（只读）、`shell`、`skill`；sandbox mode 仍走内建第一方 provider。外部 MCP 只在显式传入 `--mcp-config` 且配置中包含 server 时追加。bash sandbox 依赖 OS 沙箱后端（macOS Seatbelt / Linux bubblewrap），不可用时会失败而不是降级；Windows `shell` 当前只支持 host 模式。

## 后续问题

- 是否继续为更多特定多阶段 graph 增加产品化 CLI mode，或为其他多阶段 graph 增加通用 subgraph entrypoint（plan mode 已折叠为状态标志，不再基于子图）。
- 是否引入 `HumanApprovalNode`，以及是否把当前 ReAct `human` pause 扩展成更通用的多类人工输入节点。
- 是否继续扩展 tool invocation journal 的人工 resolve、审计视图和外部副作用 exactly-once / at-least-once 用户确认语义。
- artifact store 是否增加文件系统或对象存储后端。
- compact 是否支持 rolling multi-summary 和更精细的 tool schema 预算策略。
- bash sandbox 是否升级到真正的文件系统隔离；Windows shell 是否引入 OS-specific sandbox。
