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
│   ├── agents/                 # ReAct / plannable ReAct / manual-compact graph builder
│   ├── artifacts/              # Artifact、ArtifactRef、ArtifactStore
│   ├── context/                # HistoryStore、ContextWindow、ContextBuilder
│   │   └── builders/           # ContextBuilder Protocol (base.py)、AdaptiveHistoryBuilder、FullHistoryBuilder
│   ├── instructions/           # instruction source、bundle、resolver
│   ├── llm/                    # BaseLLM、provider-neutral message model、Chat Completions / Responses / Anthropic adapters、raw record/replay
│   │   ├── router.py           # ModelRouter / SingleModelRouter
│   │   └── attachment_*.py     # attachment limits、resolution、materialization
│   ├── orchestration/          # Graph、CompiledGraph、GraphEngine、Node
│   │   └── nodes/              # LLMNode、ToolNode、HumanNode、SummarizeNode、PlanDraft/Tool/Review、LLMStruct
│   ├── persistence/            # RunSnapshot、rollback checkpoint/mutation、RunStore、SQLite index/per-run stores、codec
│   ├── prompts/                # prompt catalog、profile、assembler
│   ├── resources/              # AustereResourceResolver、austere:// URI resolver、ToolOutputResourceHandler、MemoryResourceHandler
│   ├── runtime/                # Run、RunState、Step、Event、plan state、rollback
│   ├── skills/                 # SkillRegistry、SKILL.md 解析、skill tool provider、manifest instruction
│   │   ├── builtin/            # 随包发布的内置 skill（skill-creator、skill-installer）
│   │   ├── model.py            # SkillDescriptor（name/description/path/source）
│   │   ├── registry.py         # 三层 registry（builtin < global < project）、缓存发现、reload
│   │   ├── parse.py            # YAML-style frontmatter 分割（name/description）
│   │   ├── loader.py           # load_skill_body / render_skill_body、bundled file 枚举
│   │   ├── instruction.py      # skill_manifest_instruction（priority 57，注入 Available Skills 列表）
│   │   └── tool.py             # build_skill_provider（SAFE skill 工具，progressive disclosure）
│   └── tools/                  # tool contracts、flow、providers、first-party implementations
│       ├── contracts/          # ToolCall/Invocation/Result/Preview、RiskLevel、ToolDefinition、ToolProvider、metadata keys
│       ├── flow/               # ToolExecutor、policy (flow/policy/)、approval、journal、audit、result preparation、ToolExecutionContext
│       ├── providers/          # LocalToolProvider、CompositeToolProvider、MCP provider/config
│       ├── implementations/    # first-party concrete toolsets
│       │   ├── builtins/       # datetime、calculator、text count、regex、JSON parse、hash、date math
│       │   ├── filesystem/     # read_file、write_file、update_file、preview_update_file、...（也接受 austere://memory URI）
│       │   ├── git/            # git_status、git_log、git_diff、git_show、git_refs（READS_FS）
│       │   ├── shell/          # bash（POSIX）/ shell（Windows）+ background execution
│       │   ├── web/            # web_search、web_fetch provider
│       │   ├── user_question/  # ask_user_question 工具
│       │   ├── tasks/           # task_create / task_list / task_get / task_update
│       │   └── shared/         # 跨工具共享纯实现：calculator、regex、text utils
│       └── assembly/           # first-party provider composition（first_party.py + instructions.py），含 skill/tasks provider
├── app/
│   ├── cli.py                  # austere CLI；唯一装配 TerminalFrontend 的 app 文件
│   ├── config.py               # provider/model/参数解析 + runtime 解析(resolve_runtime_settings)；参数类 env 已废除
│   ├── settings_file.py        # ~/.austere/setting.json 解析（别名 type=API形状3种 / params / capabilities / runtime 覆盖 / enabled / api_key 来源）
│   ├── provider_presets.py     # 内置 provider preset 名（deepseek / openrouter）与对应 type 映射
│   ├── attachments.py          # /attach 图片附件 ingestion（AttachmentSpec → LLMMessage，大小限制、materialization）
│   ├── factory.py              # headless runtime factory，供 SDK / 嵌入复用
│   ├── runtime.py              # AgentRuntimeV2 装配（含 PolicySet / InstructionBundle / SkillRegistry 字段）
│   ├── runners.py              # run_react_v2 / run_plan_v2 / resume_react_v2
│   ├── repl.py                 # REPL loop 和 slash commands；接受 Frontend，调用 build_*_view
│   ├── frontend.py             # Frontend Protocol（含子 Protocol）+ NullFrontend
│   └── views.py                # slash-command 屏的 view-model dataclass + build_*_view 构造器
├── tui/
│   ├── frontend.py             # TerminalFrontend（Frontend Protocol 的终端实现）
│   ├── console.py              # Rich Console singleton
│   ├── display.py              # streaming/thinking DisplayManager
│   ├── events.py               # EventKind dispatch handlers
│   ├── layout.py               # left-rule layout primitives
│   ├── markdown.py              # markdown renderers tuned for terminal transcript
│   ├── markdown_stream.py      # streaming markdown paragraph commit
│   ├── prompt.py               # PROMPT_STYLE / V2CommandCompleter / _build_select_app
│   ├── renderer.py             # static screens / run replay（只消费 views.py 的 view model）
│   ├── theme.py                # Rich theme and palette
│   └── tool_renderers.py       # tool renderer registry
└── logging.py

tests/
├── test_*.py                   # core/app tests
├── test_sdk_api.py             # SDK Client/ask tests
├── test_llm_recording.py       # LLM record/replay tests
├── test_llm_router.py          # ModelRouter tests
├── test_sqlite_run_store.py    # SQLite persistence tests
├── test_git_tools.py           # Git read-only tools tests
├── test_skills.py              # Skill registry / tool / manifest tests
└── tui/test_*.py               # TUI tests
```

## App ↔ TUI 契约

`austere/app/frontend.py` 定义 `Frontend` Protocol，由多个子 Protocol 组合：

- `EventSink` — `on_event` / `reset_event_stream` / `flush_display`
- `PromptIO` — `read_prompt` / `wait_for_stop_signal`
- `RunSelectionUI` — `request_run_selection`
- `RollbackUI` — `request_checkpoint_selection` / `request_rollback_scope`（`/rollback` 选择与范围）
- `ApprovalUI` — `request_tool_approval`
- `UserQuestionUI` — `request_user_questions`，返回 ask_user_question 的结构化选择题答案
- `PlanReviewUI` — `request_plan_review`，返回 approve/reject/chat/defer/cancel
- `Screens` — `print_banner` / `print_help` / `print_messages` 等静态屏；除 banner 外都接受 `austere.app.views` 的 view-model dataclass
- `StatusBar` — `set_status` / `approval_mode_label` / `cycle_approval_mode`

`StopSignal` 是 UI-neutral 停止信号。`NullFrontend` 是所有方法 no-op 的 fail-safe 默认实现。

`austere/app/views.py` 定义 view-model dataclass（`MessagesView` / `StatsView` / `ToolsView` / `RunsView` / `SummaryView` / `CheckpointsView` / `ReplayView` / `TaskPanelView` 等）和对应 `build_*_view()` 构造器。

`austere/app` 下只允许 `cli.py` 一处 `from austere.tui import …`；`tests/test_runners_headless.py` 用子进程 import 验证 runner 不会拉入 TUI；`tests/test_app_views.py` 用 grep 守 renderer 不读 runtime/history/provider 内部。

## First-party 工具模块

```text
austere.core.tools.implementations.web           # web_search、web_fetch provider
austere.core.tools.implementations.filesystem    # filesystem toolset + provider
austere.core.tools.implementations.git           # git_status、git_log、git_diff、git_show、git_refs（READS_FS）
austere.core.tools.implementations.shell         # POSIX bash / Windows shell toolset + provider
austere.core.tools.implementations.user_question # ask_user_question 工具
austere.core.tools.implementations.tasks          # task_create / task_list / task_get / task_update
austere.core.skills.tool                         # skill 工具（SAFE，progressive disclosure）
```

First-party provider 装配位于 `austere.core.tools.assembly.first_party`。`build_first_party_provider` 组合 user_question / web / filesystem / execution / git provider，并在传入 `skill_registry` 时追加 skill provider。外部 MCP 接入位于 `austere.core.tools.providers.mcp` / `mcp_config`；Austere 不再提供 first-party 工具的本地 MCP stdio adapter。

## 测试

```bash
uv run pytest
uv run pytest tests
uv run pytest tests/tui
```
