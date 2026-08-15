# Austere 当前结构

本文是代码目录索引，回答"代码在哪里"。分层、数据流和机制细节见 `v2_architecture.md`，设计背景见 `v2_direction.md`。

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
│   ├── agents/                 # ReAct / manual-compact graph builder（plan mode 是状态标志，不是子图）
│   ├── artifacts/              # Artifact、ArtifactRef、ArtifactStore
│   ├── context/                # HistoryStore、ContextWindow、ContextBuilder
│   │   └── builders/           # ContextBuilder Protocol (base.py)、AdaptiveHistoryBuilder、FullHistoryBuilder、PlanModeSwitchBuilder (switch.py)
│   ├── instructions/           # instruction source、bundle、resolver
│   ├── llm/                    # BaseLLM、provider-neutral message model、Chat Completions / Responses / Anthropic adapters
│   │   ├── router.py           # ModelRouter / SingleModelRouter
│   │   └── attachment_*.py     # attachment limits、resolution、materialization
│   ├── orchestration/          # Graph、CompiledGraph、GraphEngine、Node
│   │   └── nodes/              # LLMNode、ToolNode、HumanNode、SummarizeNode、LLMStruct
│   ├── persistence/            # RunSnapshot、rollback checkpoint/mutation、RunStore、SQLite index/per-run stores、codec、PlanFileStore、ToolOutputStore、SubagentOutputStore
│   ├── prompts/                # prompt catalog、profile、assembler
│   ├── resources/              # AustereResourceResolver、austere:// URI resolver、ToolOutput/Memory/Plan/Subagent resource handlers
│   ├── runtime/                # Run、RunState、Step、Event、plan state、rollback、interrupts（user stop / cancel reason）、human、tool_recovery
│   ├── skills/                 # SkillRegistry、SKILL.md 解析、skill tool provider、manifest instruction
│   │   ├── builtin/            # 随包发布的内置 skill（code-review、skill-creator、skill-installer）
│   │   ├── model.py            # SkillDescriptor（name/description/path/source）
│   │   ├── registry.py         # 三层 registry（builtin < global < project）、缓存发现、reload
│   │   ├── parse.py            # YAML-style frontmatter 分割（name/description）
│   │   ├── loader.py           # load_skill_body / render_skill_body、bundled file 枚举
│   │   ├── instruction.py      # skill_manifest_instruction（priority 57，注入 Available Skills 列表）
│   │   └── tool.py             # build_skill_provider（SAFE skill 工具，progressive disclosure）
│   └── tools/                  # tool contracts、flow、providers、first-party implementations
│       ├── contracts/          # ToolCall/Invocation/Result/Preview、RiskLevel、ToolDefinition、ToolProvider、metadata keys
│       ├── flow/               # ToolExecutor、policy (flow/policy/)、approval、journal、audit、result preparation、ToolExecutionContext
│       ├── providers/          # LocalToolProvider、CompositeToolProvider、FilteredToolProvider (tool_selection)、MCP provider/config
│       ├── implementations/    # first-party concrete toolsets
│       │   ├── builtins/       # datetime、calculator、text count、regex、JSON parse、hash、date math
│       │   ├── filesystem/     # toolset facade + provider；paths/reads/search/writes/replace/mutations/state/common split（支持 workspace-relative path 与 austere:// URI）
│       │   ├── git/            # git_status、git_log、git_diff、git_show、git_refs（READS_FS）
│       │   ├── shell/          # bash（POSIX）/ shell（Windows）+ background execution
│       │   ├── web/            # web_search、web_fetch provider
│       │   ├── user_question/  # ask_user_question 工具
│       │   ├── tasks/          # task_create / task_list / task_get / task_update
│       │   ├── plan_mode/      # enter/write/update/exit plan tools、计划指令与 provider
│       │   ├── subagent/       # explore 派生只读探索子 agent（契约/工具体/子 agent prompt/指令；executor 由 app 层注入）
│       │   └── shared/         # 跨工具共享纯实现：calculator、regex、text utils
│       └── assembly/           # first-party provider composition（first_party.py + instructions.py），含 skill/tasks/plan provider
├── app/
│   ├── cli.py                  # austere CLI；唯一装配 TerminalAdapter 的 app 文件
│   ├── config.py               # provider/model/参数解析 + runtime 解析(resolve_runtime_settings)；参数类 env 已废除
│   ├── settings_file.py        # ~/.austere/setting.json 解析（别名 type=API形状3种 / params / capabilities / runtime 覆盖 / enabled / api_key 来源）
│   ├── provider_presets.py     # 内置 provider preset 名（deepseek / openrouter）与对应 type 映射
│   ├── attachments.py          # 图片附件 ingestion（AttachmentSpec 路径/bytes 双分支 → LLMMessage；PromptSubmission、大小与非空校验）
│   ├── factory.py              # headless runtime factory，供 SDK / 嵌入复用
│   ├── subagent.py             # explore 派生执行器闭包（子 runtime 装配、只读表面、超时与预算提醒）
│   ├── runtime/                # AgentRuntimeV2 包：facade + 职责子模块（薄 __init__ re-export 公共名）
│   │   ├── core.py             # facade：dataclass 字段、__post_init__、回合生命周期、load_run/rollback 编排器与薄委托
│   │   ├── assembly.py         # start/close 第二段装配（LLM、provider、executor；call-time provider 闭包）
│   │   ├── reminders.py        # 内建 runtime reminder provider/builder 与注入、展示事件发射
│   │   ├── recovery.py         # tool journal 崩溃恢复：load 后核对与 batch/graph 控制重放
│   │   ├── persistence.py      # 快照/检查点写路径 + 存档列表/加载辅助
│   │   ├── rollback.py         # 回滚辅助（prune/unknown side effects）+ subagent 丢失核销
│   │   ├── instructions.py     # InstructionBundle 解析、memory/skills root、workspace 身份、context builders
│   │   ├── compaction.py       # 手动 /compact 分级（ManualCompactTier + 第一级淘汰）
│   │   └── shared.py           # 包内共享常量（RESUME_GRAPH_KEY 等）与小 helper
│   ├── runners.py              # run_react_v2 / run_plan_v2 / resume_react_v2；接受 on_event 回调 + interactions（sink 生命周期归 AgentSession）
│   ├── repl.py                 # REPL loop 和 slash commands；围绕 AgentSession 调用
│   ├── events.py               # RunEventSink + NullRunEventSink
│   ├── interactions.py         # UserInteractionPort + DenyUserInteractionPort
│   ├── session.py              # AgentSession command/query protocol
│   └── views.py                # slash-command 屏的 view-model dataclass + build_*_view 构造器
├── tui/
│   ├── adapter.py              # TerminalAdapter：协议实现、turn 生命周期与 ticker、后台面板与 kill 派发
│   ├── approval.py             # 审批面板、bash / exit_plan 选单分支、scrollback 里的决策记录
│   ├── clipboard.py            # OS 剪贴板读取（macOS osascript / Linux wl-paste·xclip / Windows PowerShell PNG·Bitmap）
│   ├── console.py              # Rich Console singleton（markup 关闭：裸 str 一律按字面输出）
│   ├── display.py              # streaming/thinking DisplayManager
│   ├── keys.py                 # token：键位名的写法（KEY_NAMES）与对应的 pt 绑定（KEY_BINDINGS）唯一来源
│   ├── blocks/                 # 块语法原语：clamp / diff / lang / result（result 持唯一的块装配构造点）
│   ├── controls/               # prompt_toolkit 控件：style / completion / history / select / wizard / inline_editor / input_app / input_keys
│   ├── layout/                 # left-rule layout primitives：rules / counting / naming / text（counting 持唯一的计数短语与时长格式化器）
│   ├── live/                   # live region 渲染：view（帧结构体）/ region / animation / head / tool_tail / overlays / panels / status
│   ├── markdown/               # markdown 渲染族：document / wrap / stream
│   ├── messages/               # 文案目录（与 theme 平级）：`__init__` 是 locale 解析与访问器（text / hint / plural_forms / tense_forms），每个 locale 是一个包（`en/` 词形数据 wordforms.py + 整句条目 catalog.py；`zh_CN/` 只有 catalog.py，是一份部分翻译）
│   ├── screens/                # static screens + 回放条目块：banner / listings / replay / notices
│   ├── stream/                 # 事件 → 块的编排：state / commit / call_blocks / tool_events / read_batch / tool_output / paths / notifications / turn / dispatch / replay
│   ├── theme.py                # token：PALETTE（颜色）与 GLYPHS（字形/分隔符/省略号）的唯一定义点 + Rich 主题
│   └── tools/                  # tool renderer registry：base / registry / renderers/<域>
└── logging.py

tests/                          # 按源码主要边界组织，顶层不放测试
├── api/                        # 公共 SDK：Client/ask、headless runtime、结果抽取
├── app/                        # CLI、REPL 命令、runtime 装配、session、views、settings
├── core/
│   ├── artifacts/ context/ instructions/ llm/ orchestration/
│   └── persistence/ prompts/ resources/ skills/ tools/
├── integration/                # 跨包契约：分层边界、工具与图的端到端
├── tui/                        # TUI 渲染器、事件、审批、输入框（自带 conftest.py）
├── helpers/                    # 多消费者共享的无状态测试基建（含 llm_messages.py）
├── playground/                 # 交互式脚本，非测试；pytest 不收集
└── conftest.py                 # 全局 HOME 隔离入口
```

测试归属规则、目录决策与迁移台账见 `doc/test_suite_migration.md`。

## App Session 契约

`austere/app/session.py` 定义 `AgentSession`，作为平台无关的 command/query 边界；`austere/app/events.py` 定义 `RunEventSink`，负责 runtime event lifecycle；`austere/app/interactions.py` 定义 `UserInteractionPort`，负责 tool approval、ask_user_question 和 plan review。

`NullRunEventSink` 是无输出默认实现；`DenyUserInteractionPort` 是 headless fail-safe 默认实现，会拒绝走到回调的工具审批（含 `exit_plan_mode`）并拒绝用户问题；注意 `approval="auto"` 在回调之前就自动放行，全自动运行不经审阅执行计划。

TUI 侧的 `TerminalAdapter` 实现事件渲染、用户交互菜单和 REPL 输入/静态屏渲染。`austere/app` 下只允许 `cli.py` 实例化 TUI adapter；其他 app 模块只依赖 session/events/interactions 协议。`austere/tui/` 包内自己的分层与依赖方向、token 层、i18n 契约与不变量守卫见 `doc/tui_contract.md`。

`austere/app/views.py` 定义 view-model dataclass（`MessagesView` / `StatsView` / `ToolsView` / `RunsView` / `SummaryView` / `CheckpointsView` / `ReplayView` / `ResumeHintView` 等）和对应 `build_*` 构造器。构造器名跟着返回形状走，不都叫 `_view`：返回单个 view model 的是 `build_stats_view` / `build_resume_hint` 这类，直接返回行元组的是 `build_task_panel_rows` / `build_shell_task_rows` / `build_subagent_panel_rows` —— 只被当作行集合消费的投影不套一层单字段容器。`ReplayToolResult` 把持久化工具结果的 `display_diff` 与 `display_metadata` 带到 replay；live completed event 与 replay 都经 `ToolRenderContext` 进入同一 renderer，保证 UI-only 载荷在实时与恢复展示中一致。

`austere/app` 下只允许 `cli.py` 一处 `from austere.tui import …`；两个方向都由 `tests/integration/test_layer_boundaries.py` 守住：子进程 import 验证 runner 与 session/events/interactions/views 四件套都不会拉入 TUI，源码扫描验证消费 app 层数据的每个 TUI 模块（`adapter.py` / `approval.py` 两个固定条目，加 `screens/`、`blocks/`、`tools/`、`stream/`、`live/`、`controls/` 六个包按目录收集的实现文件）不读 runtime/history/provider 内部。

## First-party 工具模块

```text
austere.core.tools.implementations.web           # web_search、web_fetch provider
austere.core.tools.implementations.filesystem    # filesystem facade + provider + split implementation modules
austere.core.tools.implementations.git           # git_status、git_log、git_diff、git_show、git_refs（READS_FS）
austere.core.tools.implementations.shell         # POSIX bash / Windows shell toolset + provider
austere.core.tools.implementations.user_question # ask_user_question 工具
austere.core.tools.implementations.tasks          # task_create / task_list / task_get / task_update
austere.core.tools.implementations.plan_mode      # enter_plan_mode / write_plan / update_plan / exit_plan_mode
austere.core.tools.implementations.subagent       # explore 派生只读探索子 agent（READS_FS，executor 由 app 注入）
austere.core.skills.tool                         # skill 工具（SAFE，progressive disclosure）
```

`austere.core.tools.implementations.filesystem` 内部按职责拆分：`toolset.py` 保持 public facade 和 `FilesystemToolset` per-provider state binder，`provider.py` 注册 schema/risk/preview/preflight，`state.py` 管理 mode/workspace/resource resolver，`paths.py` 统一处理 path validation、workspace-relative resolution、resource URI 和 read-only roots，`reads.py` / `search.py` / `writes.py` 承载具体工具，`replace.py` 准备 exact string replacement 与 diff，`mutations.py` 记录 rollback mutation 与 atomic write，`common.py` 放共享 JSON/glob/path helper。

First-party provider 装配位于 `austere.core.tools.assembly.first_party`。`build_first_party_provider` 组合 user_question / web / filesystem / execution / git / tasks provider，在传入 `skill_registry` 时追加 skill provider，在传入 `subagent_executor`（app 层 `austere/app/subagent.py` 构造的派生执行器闭包）时注册 `explore` 工具，并在提供 plan-state 依赖时注册 plan-mode 工具；此时装配还要求 `PlanFileStore` 与当前 run id。计划文件由 `austere.core.persistence.plan_file` 按 run 存储，`austere.core.resources.plan` 以只读 `austere://plans/` 资源暴露，唯一写入口是 `write_plan` / `update_plan`。外部 MCP 接入位于 `austere.core.tools.providers.mcp` / `mcp_config`；Austere 不再提供 first-party 工具的本地 MCP stdio adapter。

## 测试

```bash
uv run pytest                                           # 全套
uv run pytest tests/core/tools                          # 单个模块目录
uv run pytest tests/app tests/api                       # 多个目录
uv run pytest tests/tui/test_renderer_replay_events.py  # 单文件
```
