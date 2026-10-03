# Austere 分层架构

本文说明 Austere 当前 runtime-first 架构的分层边界和关键数据流。

## 分层

```text
austere/api        Public Python SDK：ask / Client / result types / errors
austere/app        CLI、REPL、runtime 装配、AgentSession、event/interaction ports、view-model 构造
austere/tui        TerminalAdapter：typed event + view model -> terminal UI
────────────────────────────────────────────
austere/core/agents          预置 graph builder
austere/core/orchestration   Graph / Node / GraphEngine
austere/core/runtime         Run / RunState / Step / Event / rollback
austere/core/persistence     Snapshot / checkpoint / RunStore / SQLiteRunStore / codec
austere/core/resources       AustereResourceResolver / austere:// URI / ToolOutput / Memory / Plan / Subagent handler
austere/core/instructions    Instruction sources / bundles / resolver
austere/core/prompts         Prompt catalog / profiles / assembler
austere/core/context         HistoryStore / ContextBuilder / ContextWindow
austere/core/artifacts       Artifact / ArtifactRef / ArtifactStore
austere/core/tools           Provider / Policy / Executor / Result
austere/core/llm             LLM abstraction and providers
austere/core/skills          SkillRegistry / SKILL.md 解析 / skill tool / manifest instruction
```

核心约束：

- `agents/` 只装配 graph，不运行主循环。
- `orchestration/` 推进 node，记录 step，更新 run state。
- `instructions/` 负责把运行期环境、项目、用户指令归一化为 prompt layers。
- `prompts/` 负责 prompt 文本 catalog、分层 profile 和 message 渲染。
- `context/` 只负责 history 到 context 的投影。
- `tools/` 负责 tool schema、policy、approval、provider invoke 和结果规范化；`PolicySet` / `ApprovalMode` 在 `tools/flow/policy/`，跨工具共享的纯实现（calculator / regex / text utils）在 `tools/implementations/shared/`。
- `resources/` 负责 `austere://` 资源 URI 解析与四个 namespace handler：`tool-output`、`memory`、`plans`、`subagent`；每个 handler 只在对应 store/上下文可用时才由 `AustereResourceResolver.for_runtime` 注册。capability 模型、URI 校验与各 namespace 的 scope 规则完整表见 `doc/notes/implemented/2026-06-20-austere_resource_architecture.md`。
- `api/` 是公共 SDK 边界；外部嵌入优先使用 `austere.ask` / `austere.Client`，而不是直接装配 `AgentRuntimeV2`。
- provider/model/参数解析集中在 `austere.app.config`；LLM 配置统一来自 `~/.austere/setting.json`（`austere.app.settings_file`），core LLM adapter 只透传已解析的调用参数。setting.json 提供命名 provider 别名：`type`(API 形状:`chat_completions`/`anthropic_messages`/`openai_responses`,`chat_completions` 必填 `base_url`)/`base_url`/`api_key_env`、provider `defaults`、per-model `params`(raw 透传)/`capabilities`(per-field merge over LLM 类默认)/runtime 覆盖(`token_budget`/`compact_threshold`/`max_steps`)。`LLMFactory` 同时分发内置预设名(CLI 路径)与这 3 个 adapter kind(文件路径)。选择优先级 `--provider`/`--model` > `active` > 内置默认；参数优先级 **CLI flag > 文件 > 内置默认**。**参数类环境变量已废除**(仅保留 `*_API_KEY` 鉴权与 `*_BASE_URL` 传输回退)；runtime 三参由 `resolve_runtime_settings` 解析，文件缺失时退回内置默认。
- headless runtime 装配集中在 `austere.app.factory`，供 SDK 和其他无 UI 嵌入复用。
- 除 `austere/app/cli.py` 负责构造 `TerminalAdapter` 外，app 层不 import `tui`：运行输出通过 `RunEventSink`，用户决策通过 `UserInteractionPort`，会话 command/query 通过 `AgentSession`。`NullRunEventSink` 和 `DenyUserInteractionPort` 是 headless/SDK 默认实现。
- slash-command 屏跨 app↔tui 的数据形状是 `austere.app.views` 中的 view-model dataclass；消费 app 层数据的 TUI 模块（`adapter.py` / `approval.py` / `rollback.py` 加 `screens/`、`blocks/`、`tools/`、`stream/`、`live/`、`controls/` 六个包）都不允许读 `runtime.*` / `history.items()` / `executor.provider` / `list_saved_runs`（meta-test 守契约）。
- 用户问题跨 app↔tui 的数据形状通过 `ask_user_question` 的工具回调结果承载，和普通工具 approval 是不同协议。plan review 没有独立协议：计划审阅就是 `exit_plan_mode` 工具调用的 approval（`ToolApprovalResult`，deny 可携 `feedback`）；planner 需要用户决策时统一调用 `ask_user_question`。
- `tui` 只渲染 typed runtime event 和 view model，不实现 provider 策略。
- `persistence/` 不序列化 graph/LLM/provider/executor。

## Run 数据流

```text
user input
  -> HistoryStore.append_message()
  -> GraphEngine
  -> ContextBuilder.build()
  -> Node.run()
  -> NodeResult
  -> GraphEngine persist result (+ message_metadata -> HistoryStore metadata)
  -> Step / Event / checkpoint
```

`RunState.current_node` 是恢复协议的一部分：

- node 开始前指向即将执行的 node
- node 成功后指向路由得到的下一个 node
- graph pause 时指向暂停的 node
- graph 完成时为 `None`
- node 失败时保持失败 node

`RunState.pending_tool_calls` 是 LLM 和 ToolNode 之间的显式协议。`LLMNode` 生成 tool calls 后，GraphEngine 写入 pending；`ToolNode` 产出 `ToolObservation` 后清空 pending。若运行在 pending tool calls 尚未得到 tool result 时被中断，runner 会把原因写入 `RunState.data[InterruptStateKey.CANCEL_REASON]`，下一次普通用户输入会先补 synthetic denied observations，再追加新用户消息；`/resume` 则继续执行当前可执行的 `current_node`。

ReAct 的普通最终回复会进入 `human` pause，而不是 graph completion。`HumanNode` 在没有新用户输入时写入 `awaiting_human` 并返回 `NodeResult(pause=True)`；GraphEngine 记录 `RUN_PAUSED`，snapshot 中保持 `done=false`、`current_node="human"`。下一条普通用户消息由 `AgentRuntimeV2.begin_turn()` 写入 history，并把 `human_input_ready` 标记为 true，使 graph 从 `human -> gate` 继续。

plan mode 是持久 run-state 标志（`run.state.data["plan"]`），不是子图。`@planner <task>` / `/plan <task>` 由 `begin_plan_turn` 置位标志后走普通回合；agent 也可经 SAFE 的 `enter_plan_mode(task)` 工具自主置位（受每回合一次 + `--no-auto-plan` 限制）。计划阶段保留主 ReAct/custom system 与完整已配置工具 schema，以持久化的短运行时提醒改变当前交付目标；工具沿用普通策略、审批与沙箱。普通用户输入**不**取消 plan mode（规划期澄清对话保持在模式内）；退出路径只有三条：无参 `exit_plan_mode` 获批（同一 run 内继续执行）、裸 `/plan`、`AgentSession.exit_plan_mode()`。计划正文不走工具参数：每个规划会话用 `write_plan`/`update_plan` 起草与增量修订**本会话经首次成功 write_plan 选定的命名计划文件**（`austere://plans/<name>.md`，磁盘 `runs/<run_id>/plan/`，一个 run 可保留多份；显式传入已有名字会重写该文件）。会话的文件指针（`plan["file"]`，每次激活重置、仅本会话一次成功 write_plan 置位）是提交门的机械保证：exit/update/preview 只认指针文件，新会话在成功 write_plan 之前无法提交或预览任何既存内容（显式重写旧名后提交是受支持的流程）。计划审阅就是 `exit_plan_mode` 的工具审批：approve 放行并清标志；deny 携用户反馈写进 denied ToolResult 文本，模型修订计划文件后再次提交（每轮修订是增量编辑而非全文重传）；cancel-to-human（哨兵 reason）令 ToolNode 产出 `approval_canceled` outcome 路由回 `human`，模式仍激活。规划轮次是普通历史，不再有 `plan_internal` 过滤、合成 handoff 消息或 `[plan mode exited]` 标记；批准后的计划留在计划文件里，compact 之后执行期可按其 URI `read_file` 回读。

用户主动停止当前轮的信号由具体 adapter 转成 `StopSignal`，REPL 调用 `AgentSession.request_stop()`。`AgentSession` 写入 `InterruptStateKey.USER_STOP_REQUESTED` / `InterruptStateKey.CANCEL_REASON` 并取消当前 active task。其中 `USER_STOP_REQUESTED` 是进程内 transient 信号，在 `RunState` 序列化边界（`_encode_run_state` 经 `TRANSIENT_STATE_KEYS`）被剥离、绝不持久化，避免 resume 触发一个从未发生的 stop；`CANCEL_REASON` 则持久化，供下次 `begin_turn()` 解释未匹配的 pending tool calls。`LLMNode` 在流式生成阶段被取消时保存 partial assistant message 和 interrupted metadata；`ToolNode` 在工具阶段被取消时保留已完成 observation，并把当前/剩余工具调用记录为 denied/canceled observation。core 只依赖 `austere.core.runtime.interrupts` 中的 `StrEnum`，不认识 Esc、prompt_toolkit 或任何 TUI 细节。

## Prompt 层

`austere.core.prompts` 将 prompt 文本和分层渲染从 app config、context builder、agent graph 和 node 中收敛出来：

- `catalog.py` 保存 ROLE、compact、短计划行为提醒、repair 等 prompt 文本。
- `profiles.py` 定义 `react`、`explorer` 两类内置 profile，每个 profile 由有序 `PromptLayer` 组成；compact 复用当前主 profile，不另建 system 提示词。`explorer` 是探索子 agent runtime 的常驻 profile（由 `prompt_profile` 一次选定、会话内不切换），不是主会话的模式。另有用户自定义 custom profile：`custom_profile(content, name=..., source=...)` 用用户 persona 文本替换 react 的角色与 safety 层，但保留固定的 `AUSTERE_IDENTITY_PROMPT` 与 runtime reminder / tool use / tool denial / turn ending 四个框架契约层（名单即 `CUSTOM_PROFILE_CONTRACT_LAYERS`）。选择通道与 fail-closed 规则见 `doc/agent_reference.md` § Prompt And Instructions。
- `PromptAssembler` 按 `priority` 和定义顺序把 profile 渲染成 `list[LLMMessage]`（`render_profile_messages` / `render_messages` 都返回 list）。`PromptAssembly`（`prompts/model.py`）定义了 profile + messages + tools 的聚合结构，当前已定义和导出但 PromptAssembler 尚未消费，为预留数据结构。

`ContextWindow` 仍然是 provider 调用边界，包含 `llm_messages`、`llm_tools`、`estimated_tokens` 和 `truncation_report`。`AdaptiveHistoryBuilder` 负责把 prompt profile 输出、latest summary、history message/tool observations 投影为 `ContextWindow`；它不拥有 prompt 文本。`LLMNode` 和 `LLMStructNode` 不理解 prompt 层，只消费 `ContextWindow.llm_messages` / `ContextWindow.llm_tools`。Provider-specific wire shape 只在 adapter 层由 `LLMMessage` / `LLMToolSchema` 投影生成。

`austere.core.instructions` 是运行期指令入口：`InstructionSource` / `InstructionBundle` 把 environment、project、user preference 等外部指令归一化为 `PromptLayer`，再由 context builder 注入当前 prompt profile。默认 runtime source 会生成当前工作目录、workspace、OS/Python、当前日期和时区、内建工具模式、外部 MCP 状态等稳定环境摘要，并读取工作目录/workspace 根目录中的 `AGENTS.md`（截断上限 `DEFAULT_PROJECT_INSTRUCTION_CHAR_LIMIT`，16000 字符，避免大文件主导 prompt）。只有实际启用 bash/shell 工具时才会注入 shell env 策略，环境变量值和 API key 值不会注入 prompt。环境层只放短事实，`austere://` 的行为规则归 tool-use prompt 层独有，不在此重复。新 run 会在 runtime 创建时捕获 `runtime.instructions`，同一个 run 的普通 turn 内保持稳定（不逐轮重解析，保护 system prompt 前缀的 provider prompt cache）。`/resume`、`austere --resume` 和 `/rollback` 则按当前主机重新解析（`load_run`/`rollback` 调用 `runtime.refresh_runtime_instructions()`）：有效工具模式与沙箱/host 指引来自当前进程本身，恢复冻结的 bundle 可能失实描述执行环境（如 sandbox run 在无后端主机上降级 host，或跨会话 rollback 到不同模式下建的 checkpoint）；rollback 的重解析发生在 workspace 变更逆转之后，AGENTS.md 层因此反映回滚后的文件内容。快照仍持久化捕获的 bundle 供审计；caller 显式传入的 instruction bundle 永不被重解析覆盖。`prompts/` 不负责读取 workspace 文件，只保存静态 prompt 文本和 profile。

memory 启用时（默认；`--no-memory` 关闭），`runtime_instruction_sources` 还会加入 `memory_instruction_source`，注入 memory 根（`austere://memory/`、`austere://memory/global/`、当前 project memory `austere://memory/projects/<workspace_id>/`）、index 摘要片段和使用规则（memory 仅 Markdown，相关时才读、用户明确要求才写）。memory 仅在 `memory_root` 和 `current_project_memory_uri` 都存在时注入；初始化失败时改为注入错误类名。详见 `## Memory`。

skill 子系统（默认开启；`AgentRuntimeV2.skills_enabled=False` 时 manifest 与 `skill` 工具一并关闭，子 agent 运行时即如此）通过 `skill_manifest_instruction` 把已发现 skill 的 name + description 列表注入 prompt（priority 57，位于 memory 56 和 safety 70 之间）。这是 progressive disclosure 的发现层：只有轻量的 name/description 进入 prompt，skill 的完整 `SKILL.md` 正文由 LLM 按需通过 `skill` 工具加载。无 skill 时返回 `None`，不注入任何内容。详见 `## Skills`。

ReAct 的 `gate` / `llm` context 使用 `AdaptiveHistoryBuilder(instruction_layers=...)` 注入这批 layers。第一方工具指导层不进 bundle：`build_context_builders` 在 start 后按各 surface 实际列出的工具名推导（`first_party_tool_instruction_sources`）追加到常驻主表面——指导与工具 schema 均不随计划模式变化，被 `tool_selection` 裁掉的工具其指导随之消失；主表面 profile 由 `AgentRuntimeV2.prompt_profile` 选定（名字 `react` / 探索子 agent 的 `explorer`，或一个 custom `PromptProfile` 对象；后者在构造器上双重校验：名字不得占用保留名，且每个契约层必须与 `CUSTOM_PROFILE_CONTRACT_LAYERS` 逐层等值且只出现一次——文本、role、priority 全部一致，同名冒充层、同名重复层与缺层一样被拒；该保证只覆盖这几层本身，persona 层与其他附加层同属用户所有、不受约束）；compact 复用同一个主 context，保留项目指令、工具定义和历史前缀，仅由摘要节点在本次请求末尾追加压缩任务。

## ReAct graph

```text
gate -> [llm | compact]
llm -> [tools | human | gate]
tools -> [human | gate]
compact -> gate
human -> gate
```

`gate` / `llm` / `compact` 共用主 context policy。有效窗口 B 为受模型窗口限制后的 token_budget；预留 `max(40_000, B × (1 - compact_threshold))`，校准估算超过剩余触发水位或设置 `force_compact` 时进入 `compact`。`SummarizeNode` 保留原请求前缀并追加任务，使用同一模型单次生成 summary，不执行工具调用、不分批；失败不改变历史。summary 写入 history 后回到 `gate`。图片沿用封顶 context token 估算、独立字节预算与主请求物化策略。

`llm` 产生 tool call 时路由到 `tools`；`tools` 在同批审批被取消（`approval_canceled`）时路由到 `human`，否则回 `gate`。`llm` 没有 tool call 且有正文时路由到 `human`——这会让交互式 ReAct 在每次最终回复后停下来等待下一条用户消息；此状态在 `/runs` 中显示为 `waiting`，加载后不自动继续执行。若 `llm` 回复既非 stop 又无可见正文（如推理模型把答案全写进 thinking 通道的退化轮），则路由回 `gate` 重试而不是停在空白轮，重试有上限（`_MAX_EMPTY_REPLY_RETRIES=2`，`austere/core/agents/react.py`），持续空回复不会无限循环。

## Plan mode

plan mode 复用同一张 ReAct 图，没有额外节点。三层机制协同：

- **状态**：`run.state.data["plan"]` = `{"active", "task", "entered_by", "file"}`（`austere/core/runtime/plan.py`），随快照持久化、跨用户轮存活。`normalize_plan_state` 在 `load_run` 时把旧版 review-loop 形态（带 `status`/`version`/`current` 键）归一为 inactive；`can_resume()` 对停在已移除的 `plan_enter`/`plan_draft`/`plan_tools`/`plan_review` 节点的旧快照返回 False，`_resume_warnings` 给出明确降级提示。
- **上下文**：`gate` 和 `llm` 共用同一个 `AdaptiveHistoryBuilder` 和 usage 校准锚点闭包；主 profile、工具指导、工具 schema 内容和顺序均不随进入/退出变化。阶段变化以 `RuntimeReminder(name="plan_state", carry=False)` 追加到真实 user-role 历史，builder 只做投影。提醒从当前计划状态生成，含任务与计划文件 URI；按最近 summary 之后最后一条完整计划状态提醒去重。普通/wake 回合、工具整批结果落库后、resume/rollback 入图入口负责补齐；pending tools 未闭合时延迟到批次结束。摘要压缩后重新生成当前状态。显式退出追加 off 提醒，但不表示获批；批准后的执行交接继续由既有 approval reminder 承载。
- **工具策略**：计划阶段开放全部已配置工具用于调查、复现与验证，沿用普通 `PolicySet`、审批、路径策略、sandbox、审计和 rollback；不再存在规划专属风险分类或拦截。正式实施仍等待计划获批或用户明确转入执行。`ToolExecutor` 仅保留未激活时对 `PLAN_MODE_ONLY_TOOLS`（`write_plan`/`update_plan`/`exit_plan_mode`）的审批前拒绝（`plan_tools_require_plan_mode`），防止无意义的审批面板。explorer runtime 在装配时不注册计划工具，且拒绝显式进入规划。

计划正文的载体是每个规划会话自己的命名计划文件：`PlanFileStore`（`austere/core/persistence/plan_file.py`，SQLite run store 下位于 `runs/<run_id>/plan/<name>.md`，memory run store 下惰性落到系统临时目录；agent 提供的名字是不可信输入，经 `normalize_plan_file_name` 白名单校验——basename-only、`[A-Za-z0-9._-]`、自动补 `.md`、限长）+ 只读多名资源 handler `austere://plans/`（`austere/core/resources/plan.py`，文件 READ_TEXT/METADATA、root LIST/METADATA——`read_file` 在两种模式下都可回读任意计划、`list_directory("austere://plans/")` 可浏览当前的命名计划文件，`write_file`/`update_file` 无论走 URI 还是裸真实路径都被拒，后者由 `readonly_roots` 守卫兜住）。唯一写入口是 SAFE 的 `write_plan(content, name?)`（目标解析：显式名 > 会话指针 > 自动 `plan-<n>.md`；成功置位 `plan["file"]` 指针；结果带 `display_diff` 修订差异）与 `update_plan(old_string, new_string, replace_all)`（只作用于指针文件；镜像 `update_file` 语义：多匹配需 `replace_all`，0 匹配回 `Hint:`），两者非 stop-batch、零审批，模式外调用直接 error。

`enter_plan_mode(task)`（SAFE）注册后在普通和计划阶段始终列出。未进入时校验非空任务及每轮一次限制，初始化状态并返回 `data={"entered": True}`；已进入时优先返回 `data={"entered": False}`，忽略本次任务，保留全部计划状态和每轮标记。无参 `exit_plan_mode`（SAFE；遗留 `plan` 参数被容忍并忽略）校验激活状态、**会话指针已置位**、指针文件非空后清标志——指针为空（本会话从未 write_plan）时 error 且留在模式内，这就是"再次进入后直接提交旧计划"的机械拦截。enter/exit 所有返回路径都带 `ToolResult.stop_batch=True`：executor 映射为 `continue_batch=False`，`ToolNode` 取消同批剩余调用——模式翻转（或审阅否决）之后批着的调用绝不执行，这是机械保证而非提示词约定（唯一例外是 raw 参数 JSON 解析失败：`ToolNode` 在 provider 之前合成 error 观察且不停批，所以描述和指令层要求单独调用）。三个 plan-mode-only 工具**恒注册**（`plan_state_provider` 存在即注册——能进的模式必须能起草、能出；此时装配要求同时提供 `plan_file_store` + `current_run_id`，缺失即 `ValueError`），`enter_plan_mode` 才由 `plan_mode_tool` / `FirstPartyToolConfig.enter_plan_mode_enabled`（CLI `--no-auto-plan`）门控；headless 默认不注册 enter（`HeadlessRuntimeConfig.plan_mode_tool=False`）。

重复进入的 UI-only `display_metadata["plan_entry"]="already_active"` 经 completed event 与 replay 透传；TUI 只提示已经处于计划模式，不把重复调用的任务展示为新计划。

计划审阅 = `exit_plan_mode` 的审批。`build_default_tool_policy` 里按工具名的 `plan_exit_requires_review` 规则给它 REQUIRE_APPROVAL；SAFE 风险使 `manual`/`auto_edits` 都提示人工（auto_edits 只自动放行 READS_FS/WRITES_FS），`auto` 在回调之前就被 `should_auto_approve` 放行（包括 headless 显式配置 `approval="auto"` 的场景——全自动语义就是不审阅）；headless 无审批回调时其余两种模式下 `approval_flow` 返回 not-approved，未审阅的计划不会执行。TUI 的专用审批菜单（`_request_exit_plan_approval_choice`）：approve / approve + auto edits（顺手 `session.set_approval_mode(AUTO_EDITS)`，消除"批准了计划还要逐条批准编辑"的断层）/ revise（菜单内循环收集反馈，空输入/EOF 回菜单而非空反馈否决；deny + feedback 经 `_denied_by_approval` 进入 denied ToolResult 文本投影给模型）/ return to user（cancel-to-human 哨兵 → `approval_canceled` → `human`，模式仍激活）。计划正文经 exit 注册的 `preview` 钩子（读**指针文件** → `ToolPreview.content`；指针未置位时返回 error preview——审批先于工具执行，面板必须显示警示而不是把上一个会话的计划当作待批内容）渲染为审批面板的 Markdown（`ExitPlanModeRenderer.render_approval_detail`，标题携带具体文件的 URI、正文头行标注真实路径供用户外部编辑），批准后落 scrollback（`_APPROVAL_RECORD_DETAIL_TOOLS`）。起草期保持安静：`write_plan`/`update_plan` 的结果在 TUI 只渲染一行状态（修订 diff 仍随 `display_diff` 持久化，供审计与其他前端）；获批 exit 的 ok 结果在 `display_metadata["plan_document"]` 上携带**计划原文**（UI-only 展示通道：随观察持久化、completed 事件与 `ReplayToolResult` 透传、与 `display_diff` 一样被 LLM 投影刻意丢弃。不复用 `display_diff`——其契约是 unified diff；也不复用 `provider_metadata`——那是 provider 协议数据的保留通道，**会**进投影消息 metadata），人审路径经 events 抑制折叠为一行（面板已展示过），`auto` 审批路径（面板从不出现）由 `ExitPlanModeRenderer.render_result` 渲染——那是用户看到获批内容的唯一途径。

崩溃恢复对称覆盖两个方向：journal 落库 ok 的 `enter_plan_mode`/`exit_plan_mode` 后、节点边界 autosave 前崩溃时，`_apply_recovered_batch_controls` 从 journal 重放标志翻转（enter 的 `data.entered=True` 或旧记录缺字段 → activate + used 标志；`entered=False` 不改状态；exit → deactivate），并像正常路径一样为同批剩余 pending calls 写入 CANCELED 恢复观察。`write_plan`/`update_plan` 无需重放：其效果就是磁盘上的计划文件，崩溃自幸存。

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
  -> HistoryStore
  -> ContextBuilder projects tool_observation_to_llm_message()
```

`LLMNode` 不持有 `ToolExecutor`；它只接收 `ContextWindow.llm_messages` 和 `ContextWindow.llm_tools`，调用 `BaseLLM.generate_stream()` 并组装文本、reasoning 和 tool calls。`build_react_graph` 只用 `LLMNode`（`purpose="react"`）；plan mode 复用同一张图，不再有独立的 draft/review 节点。（`LLMStructNode` 仍定义并从 `nodes/__init__.py` 导出，但当前没有任何 graph builder 装配它——它是早期 plan draft→review 流程遗留的孤立代码。）

`ToolNode` 不实现 policy；它只解析 tool call 参数、构造 `ToolInvocation`、调用 executor，并把 tools 层 audit event 适配为 runtime `EventKind`。

## Tool policy

`ToolExecutor.execute()` 是唯一策略入口：

1. 根据 `PolicySet` 做 allow / deny / require approval。
2. deny 时返回 synthetic denied result，不调用 provider。
3. require approval 时，先看 `PolicySet.approval_mode`：`auto` 直接视为已批准；`auto_edits` 只对 `READS_FS` / `WRITES_FS` 短路批准，并对带 `command` 参数的 EXECUTION 工具做一次 LLM 安全审查（`CommandSafetyReviewer`；profile 按命令实际是否被沙盒围栏选 host/sandbox 档）——`safe` 一次性放行（journal 理由 `llm_safety_review:safe`），`uncertain` / `dangerous` / 审查不可用则把 verdict 瞬态挂到 invocation 上走 approval callback；`manual` 不审查，直接走 approval callback。唯一的例外是用户已记忆的 bash 前缀：它装成 ALLOW 规则并排在 REQUIRE_APPROVAL 规则之前，而 `PolicySet.decide()` 取第一条匹配的规则就返回，因此命中前缀的命令在上面第 1 步就被判成 allow，根本走不到本步——所有档位皆如此。
4. approval allow 后调用 provider。
5. 发出 invocation started/completed/failed audit event（安全审查另发 `SAFETY_REVIEWED`）。

默认 app policy 对以下风险工具要求审批：

- `WRITES_FS`
- `RUNS_CODE`
- `NETWORK`
- `DANGEROUS`

`PolicySet.approval_mode` 是 session-level override，由 `AgentSession`（响应 Terminal Shift+Tab、`/approval` 命令）在 `manual` / `auto_edits` / `auto` 间循环切换，adapter 只请求 session 切换。executor 和 session 共享同一 `PolicySet` 实例，因此切换即时生效，不需要 UI 全局变量。

用户问题不等于普通工具 auto-approve。`RiskLevel.USER_INPUT` 工具不绑定 Shift+Tab auto approve，必须走 user question callback；`DenyUserInteractionPort` 拒绝用户问题，也不批准任何走到回调的工具审批（包括 `exit_plan_mode`）；但 `auto` 审批模式在回调之前就自动放行，所以显式 `approval="auto"` 的无 UI 运行仍会按全自动语义执行计划。因此无人值守（headless）场景通常用 `tool_selection` 在 listing 层去掉 `ask_user_question`（见下），否则 agent 一旦提问就会因 `USER_INPUT` 永不被 auto approve 而卡住整个 run。

工具面裁剪走 listing 层，不走 policy 层。传入 `tool_selection`（`ToolSelection`：按工具名 + 按 `RiskLevel` 的 allow/deny，`deny` 优先）时，`AgentRuntimeV2.start()` 把组装好的 `CompositeToolProvider` 包一层 `FilteredToolProvider`（`providers/filtered.py`）：被过滤的工具不进 `list()`、不进 LLM schema，模型看不见就不会调用。它是 owning 包装（替换 `self.provider`），委托 `preview`/`preflight`/`close` 以保住 approval preview 通道和 MCP 子进程回收；计划模式不额外裁剪；`write_plan`/`update_plan`/`exit_plan_mode` 保留过滤豁免和审批前的激活状态检查。经 `ask` / `Client` / `HeadlessRuntimeConfig` 的可选 `tool_selection` 暴露。

Tools 包按职责分层：`contracts/` 放 `ToolInvocation`、`ToolResult`、
`ToolDefinition`、`ToolProvider`、`RiskLevel` 和 metadata key；`flow/` 放
`ToolExecutor`、policy（`flow/policy/`）、approval、journal、audit、provider invocation、result
preparation 和 `ToolExecutionContext`；`providers/` 放 Local/Composite/MCP
adapter 以及 `FilteredToolProvider` + `ToolSelection`（listing 层工具裁剪）；`implementations/` 放 first-party concrete tools；`assembly/` 只负责把
first-party providers 组合成 runtime provider。flow 层不应按具体工具名识别
filesystem/shell/web 行为；需要跨层协作时通过 `ToolDefinition.metadata` /
`ToolInvocation.metadata` 的 capability key 表达。

## MCP Provider

`MCPToolProvider` 直接使用 MCP SDK，支持：

- stdio transport
- streamable-http transport
- per-server headers/auth/default risk
- per-tool risk overrides
- duplicate tool name 检测

MCP 是外部扩展边界，不再承载 Austere first-party 工具的本地 stdio adapter。`load_mcp_server_configs()` 可从本地 JSON 配置（例如 ignored 的 `config/mcp.local.json`）加载混合 stdio / streamable-http / SSE 配置；`config/mcp.server.json.example` 提供可复制模板。只有用户加入 server 条目时才追加外部 MCP 工具。

默认 first-party 工具组合（`build_first_party_provider`，`core/tools/assembly/first_party.py`）：

- 无条件装配：`user_question`、web（`web_search` / `web_fetch`）、`filesystem`、执行（POSIX `bash` / Windows `shell`，按 `tool_mode` 决定 host 还是 OS 沙箱）、`git`（只读五件套）
- 条件装配，缺对应依赖即整族不出现在工具清单里：`skill`（有 `skill_registry`）、`explore` + `subagent_kill`（有 `subagent_executor`；后者还要有 `subagent_registry`）、task 系（有 `task_state_provider`）、plan 系（有 `plan_state_provider`，且必须同时给 `plan_file_store` 与 `current_run_id`，否则装配期报错）
- 子 agent runtime 就是靠**不注入** `subagent_executor` 把派生嵌套结构性封顶在一层

用户 JSON 配置支持 server name 去重、`${ENV}` 标量/映射占位、`${AUSTERE_PYTHON}` 当前解释器占位、headers、bearer auth、server default risk 和 per-tool risk override。外部 MCP 工具名和第一方工具名共享 namespace，重复名称会启动失败。HTTP 连接错误、401 和 timeout 会被转成面向用户的 `RuntimeError`。

外部 MCP 调用结果会被归一化为 `ToolResult` text，不获得 first-party-only 深集成能力，例如 filesystem approval preview、preflight validation、rollback mutation 记录、artifact/resource 解析或 execution 动态风险。

first-party filesystem 工具集合：

```text
read_file
find_files
list_directory
rg (ripgrep 在场) 或 grep
file_info
write_file
update_file
```

默认风险分级中，`read_file` / `find_files` / `list_directory` / 文本搜索工具 / `file_info` 是 `READS_FS`，`write_file` / `update_file` 是 `WRITES_FS`。文本搜索工具在 provider 组装时二选一：ripgrep 在 `PATH` 上时注册 `rg`（ripgrep 引擎，默认尊重 `.gitignore`，rg 原生参数 `glob`/`file_type`/`fixed_strings`/`no_ignore`/`hidden`），否则注册纯 Python 的 `grep`（`include`/`exclude`/`literal`），对应的 read-search instruction 也随之切换。filesystem path 参数接受绝对路径、相对第一个 workspace 解析的 workspace-relative path，以及受支持的 `austere://` resource URI。两种工具模式的 filesystem 语义已统一为 workspace 作用域（sandbox 不再用私有临时目录）：普通路径经 realpath 解析，并按 workspace、只读 resource root 与 out-of-scope 规则分类。out-of-workspace 目标并非在解析阶段一律拒绝，而是由绑定的 `resolve_out_of_scope_risk` 升为 `DANGEROUS`；获批的 out-of-scope 写入标记为 `UNTRACKED`，不保存旧内容或 rollback mutation。工具 schema 使用统一基础描述 `Absolute path, workspace-relative path, or supported austere:// resource URI.`，并追加 file/directory/file-or-directory 的目标类型语义，避免 LLM 丢失参数用途。

`write_file` / `update_file` 绑定更严格的 `resolve_write_risk`：先复用 out-of-scope 判定，再用 `is_git_metadata_path` 检测未解析路径中的 `.git` 段、realpath 中的 `.git` 段，以及目标是否落入 `discover_git_metadata_paths` 发现的 `.git` 指针文件、gitdir 或 common dir；任一命中都升为 `DANGEROUS`，而读取 Git 元数据仍保持 `READS_FS`。这层进程内风险判定与 Bash OS 沙箱配套：沙箱保持工作树可写，但将已发现的 Git 元数据设为只读；Seatbelt 还用任意深度 `.git` 路径规则覆盖 macOS 上的嵌套、新建仓库和 TOCTOU，bwrap 则只保护调用前发现的路径，因此 Linux 上新建仓库仍可行。现有仓库的 staging、commit、checkout、rebase 等状态变更需使用 `sandbox=false` 或 host 模式；不支持保护 workspace-root 符号链接 `.git` 的 backend 会在执行前 fail-closed。

filesystem implementation 保持 `toolset.py` 作为 public facade 和 per-provider state binder，具体职责拆分到 `state.py`（mode/workspace/resource state）、`paths.py`（路径解析、resource URI、scope/read-only/git-metadata 风险 helper）、`reads.py`（`read_file` / `list_directory` / `file_info`）、`search.py`（`find_files` / `grep` / `ripgrep`）、`replace.py`（exact replace 准备和 diff）、`mutations.py`（snapshot、atomic write、rollback mutation recording）、`writes.py`（write/update/preview/preflight）和 `common.py`（JSON/glob/path formatting helper）。共享路径语义应集中在 `paths._resolve()` 及绑定的风险 resolver，不要在单个工具入口增加 ad-hoc 预检。

`update_file` 的契约是 `file_path`、`old_string`、`new_string` 加可选 `replace_all`，在文件中查找 `old_string` 并替换为 `new_string`。`replace_all` 为 true 时替换所有出现；为 false 时，0 匹配会拒绝并用 `Hint:` 指导纠正，多次匹配也会拒绝并提示开启 `replace_all`。校验通过后执行替换并原子写入，保留文件权限。返回给 LLM 的是 diff-less 摘要（diff 对模型是冗余内容——模型自己写的 `old_string`/`new_string`，无需回显）；执行时的 unified diff 走 `ToolResult.display_diff`（不进 LLM 投影，但随 result / completed 事件持久化，供 live 与 replay 渲染）。

## First-party Providers

Austere 默认使用内建 first-party provider，不启动本地 MCP server。默认 web provider 注册：

```text
web_search
web_fetch
```

`web_search` 用于显式联网搜索；`web_fetch(query, url)` 先复用 run 内持久网页缓存，未命中时获取 HTML/JSON/文本，再由独立阅读模型回答问题。长文分段后汇总，返回答案和来源 URL，实际读取限制才追加说明。两者都标为 `NETWORK` 风险。calculator、get_current_time、text_count、regex_match、json_parse、date_math、hash_text 等 helper builtins 保留实现和 schema，但默认不注册到 first-party 工具集；需要时通过 `build_local_provider(enabled_tools=...)` 显式打开。filesystem 和 bash/shell 作为 first-party provider 直接接入 `ToolExecutor`。

网页原始响应与正文由 `WebPageStore` 保存，经只读 `austere://web/` 资源暴露；
缓存跨同一 run 的恢复和回滚复用，新 run 隔离。app 装配独立阅读客户端与 `web_fetch` 模型配置，
core 服务负责获取、缓存和有预算的阅读。新问答结果无论长短均走现有工具输出保存；
回滚清理答案时不删除网页材料。完整契约见 `doc/agent_reference.md` 的 Web Page Questions And Cache。

大型工具输出由 provider 在 `ToolDefinition.output_handling.persistence`
（`OutputPersistenceKind`，默认 `INLINE`）中声明：shell 前台输出与全部五个
只读 git 工具声明 `FOREGROUND`，`bash_output` /
`shell_output` 声明 `BACKGROUND`，`web_fetch` 声明 `WEB_FETCH`；`web_search` 只
声明 web category，不声明输出持久化策略。`ToolExecutor` enrich invocation 时把
该字段复制到 `ToolInvocation.output_handling`，`ToolResultPreparer` 再按该
capability 决定是否保存完整输出、截断 context 文本，并剥离
`web_fetch_full_content` / `web_fetch_content_truncated` 这类内部 metadata。

执行工具除前台同步执行外，还支持 `run_in_background`：立即返回 task id 与 OS pid 而不阻塞，由 `bash_output` / `shell_output`（`READS_FS`，读增量日志和状态）和 `bash_kill` / `shell_kill`（`MANAGES_PROCESS` 免审批，非只读：回滚审计计为未知副作用）管理。后台任务创建时从工具执行上下文记录 owner run id，output/kill 对归属其它 run 的任务一律拒绝（无上下文创建的任务不受限，兼容直连嵌入）。后台任务登记在模块级 registry，日志目录在进程退出（`atexit`）或确认 kill 后回收；确认 kill 指进程 `poll()` 已返回退出码，still-terminating 的任务会保留以便重试/查看/兜底回收。后台进程强制 `PYTHONUNBUFFERED=1`。`bash_output` / `shell_output` 另有可选 `wait`（秒，默认 0，上限 `background.MAX_WAIT_SECONDS` = 120）：阻塞到任务退出或等满预算，期间通过 `emit_tool_output_delta` 实时推增量（与前台 bash 同一通道，TUI 完成时仍落 companion 自己的块），等满未退出时状态标为 `running (wait timed out after Ns)`。任务存在性与归属在等待之前判定，未知/他 run 的任务立即报错。上限是硬约束而非装饰：工具体在 `asyncio.to_thread` 中不可取消，等待期间用户 stop 只能在返回后生效。由于工具体会活过它的 await 方，取消要在两侧都兜住：`ToolExecutionContext.cancel_event`（`ToolProviderInvoker` 在 `CancelledError` 分支置位，工具侧用 `tool_execution_canceled()` 读取）让进行中的等待在下一个轮询点结束；`commit_sink` / `defer_tool_commit()` 则把 `read_offset` 推进与 `exit_notified` 置位交给 invoker，在其最后一个取消点 `await asyncio.sleep(0)` 之后才应用——从该点到 tool node 追加 observation 全是同步代码，所以"已提交"等价于"结果已到达模型"。被取消的读取因此对任务状态是彻底的 no-op，否则一次 stop 会同时吞掉已消费的输出和该任务唯一的退出通知。无 invoker 时 `defer_tool_commit` 返回 False，调用方按原样就地提交。

后台任务退出采用**主动通知**，工具指导明确要求模型不要为等待完成而轮询 `bash_output`。通知的唯一 drain 源在 `shell/background.py`：`pending_exit_notifications(run_id)` 是无副作用 peek（跨 facade registry、按 owner 过滤），`mark_exit_notified` 置位任务的 `exit_notified` 标志；`bash_output` 读到 exited 状态时同样置位（模型已见即不再重复），`bash_kill` 两条分支都抑制通知——确认 kill pop 任务，未确认的 still-terminating 分支置位 `exit_notified`——主动索取的退出永不再报。共享 payload builder 是 `build_background_completion_reminder()`（`austere/app/runtime/reminders.py`）：begin_turn reminder 与工具批后通道（turn 中途）由 `background_completion_reminders()` 执行 peek/build/mark，计划模式下照常投递；空闲唤醒路径则由 `begin_wake_turn()` 围绕 checkpoint 直接调用同一 builder，创建以完成 reminder 开头、**没有用户消息**的 turn（无 pending 时返回 `None` 零副作用），三条路径都在计划模式下投递 bash 退出通知。低延迟来自每任务一个 daemon waiter 线程（`watch_task_exit`：`proc.wait()` → 进程级 listener）敲响 session 的通用唤醒门铃（`notify_wake` / `wait_for_background_wake`，先查后等防丢唤醒）；交互 REPL 仅在 UI 声明 `supports_background_wake` 时把空闲输入等待与门铃 race（type-ahead 排队优先于唤醒，半输入草稿保留在常驻输入框）。`--no-auto-wake` 只关唤醒，reminder 通道仍在下个注入点送达——这也是 headless / 非 tty 的行为。门铃是进程内 best-effort 信号，通知的正确性始终由 peek/mark drain 保证，与门铃无关。`LocalToolProvider.invoke` 通过 `asyncio.to_thread` 把同步工具放到事件循环外执行，长命令不会阻塞 loop（用户停止信号保持可响应），async 工具仍在 loop 上运行；前台命令超时会返回已捕获的部分输出。

## Artifacts

工具结果可能包含大型内容。GraphEngine 会把完整 `Artifact` 放入 `Run.artifacts`，history 和 context 中只保留 `ArtifactRef` 与 summary。这样可以保留可追踪性，同时避免把大对象直接塞进 LLM context。

## Memory

memory 是跨 run 持久的 Markdown 存储，模型可读可写，默认开启（`memory_enabled=True`），`--no-memory` / SDK `memory_enabled=False` 可按 run 关闭（同时关闭 `austere://memory` 资源和 memory instruction 注入）。

存储位于 `memory_root`，默认 `~/.austere/memory/`。`bootstrap_memory_store()`（`austere/app/runtime/instructions.py`）在启动时创建目录布局并补齐缺失的 `index.md`：

```text
austere://memory/                          memory 根目录
austere://memory/index.md                  根索引文件
austere://memory/global/                   跨项目用户偏好和长期上下文
austere://memory/projects/<workspace_id>/  按 workspace 区分的项目 memory
```

`<workspace_id>` 为 `sha256(project identity path)[:16]`；identity path 由 `project_identity_path()` 取第一个 workspace 向上最近的含 `.git` 的祖先（即 git 根），不在仓库内才退回 workspace 自身——所以同一 checkout 的任意子目录共用同一份项目 memory。

模型通过普通 filesystem 工具用 `austere://memory/...` URI 访问 memory（读走 `READS_FS`，写走 `write_file` / `update_file`）。`MemoryResourceHandler`（`austere.core.resources.memory`）把这些 URI 解析到 `memory_root` 下的真实文件，仅当 `memory_root` 和 `current_workspace_id` 都提供时才注册进 `AustereResourceResolver`。资源解析层是 memory 与 filesystem 工具的衔接点，工具本身不感知 memory 物理路径。

## Skills

skill 是按需加载的指令手册（on-demand instruction manuals）。每个 skill 是一个目录，内含 `SKILL.md`（YAML-style frontmatter 声明 `name` 和 `description`，正文是完整指令）和可选的 bundled files。skill 子系统采用 progressive disclosure：只有轻量的 name + description 进入 prompt manifest，完整 `SKILL.md` 正文由 LLM 按需通过 `skill` 工具加载，或由用户通过 `/skill` 命令加载。

`SkillRegistry`（`austere.core.skills.registry`）按三层优先级发现 skill：built-in（随包发布，`austere/core/skills/builtin/`）< global（`~/.austere/skills/<name>/`）< project（`<workspace>/.austere/skills/<name>/`）。同名 skill 按优先级覆盖，project 覆盖 global，global 覆盖 built-in。目录名是权威 skill 名；frontmatter 中不匹配的 `name` 被忽略。缺少 description 的 skill 被跳过（不报错），因为没有 description 就没有发现基础。

发现层（name/description）在 session 内缓存；`reload()` 清空缓存重新扫描。skill 正文（`SKILL.md` body）由 `load_skill_body()` 每次实时读取，所以编辑正文立即生效，而新增/删除 skill 或编辑 frontmatter 需要 `/skill reload` 刷新。`AgentRuntimeV2.reload_skills()` 同时刷新 registry 缓存和 instruction bundle，使新 skill 在下一轮对 `skill` 工具、`/skill` 命令和 prompt 中的 Available Skills 列表可见。

`skill` 工具（`austere.core.skills.tool`，`RiskLevel.SAFE`）是 first-party always-on 工具，由 `build_first_party_provider` 在传入 `skill_registry` 时无条件追加。它接收 skill name，返回 `SKILL.md` 正文和 bundled file 列表（相对路径 + 绝对路径，供 `read_file` / `bash` 使用）。加载失败（文件被删除/移动/非 UTF-8）返回带 `Try /skill reload.` 的错误，而不是让 provider 层异常包装掩盖恢复路径。

built-in/global skill root 位于 workspace 之外，所以 `AgentRuntimeV2._filesystem_readonly_roots()` 把它们暴露为只读 filesystem roots，让 `read_file` 能加载 skill 的 bundled files。project skill 已经在 workspace 内，不需要（也不应该）额外暴露——那会让它们变得不可写。

当前随包发布的 built-in skill：`code-review`（审查代码改动，产出按严重性排序、带 file:line 证据的发现报告，report-only）、`skill-creator`（创建新 Austere skill）、`skill-installer`（从本地路径/git/URL 安装外部 skill）、`research-graph`（证据与研究图）和 `chrome-screenshot`（本地 HTML/开发服务视口截图）。

`chrome-screenshot` 通过现有 bash/shell 调用随包 Python 脚本，使用可选 `browser` extra 中的 Playwright 与已安装 Chrome，不新增运行时工具或 MCP。临时 profile/context 与用户日常浏览器隔离，显式启用 Chrome 自身沙箱；macOS 外层 Seatbelt 不兼容时仍走原有逐次授权路径。脚本分开报告图片写出与清理状态，只有二者均成功才退出 0；完整契约见 `doc/agent_reference.md` 的 Built-in skills。

## 子 Agent（explore）

`explore` 工具（`RiskLevel.READS_FS`，`core/tools/implementations/subagent/`）派生一个只读探索子 agent：完整 headless runtime，只读工具面（`SAFE` / `READS_FS`），没有人类信道。它的执行器由 app 层经 `FirstPartyToolConfig.subagent_executor` 注入（`austere/app/subagent.py`），core 不认识 app——**不注入就没有该工具**，这也是派生嵌套只有一层的结构性原因（子 runtime 以 `subagent_tool=False` 装配）。

- **子 runtime 表面**：常驻 `explorer` prompt profile（`core/prompts/profiles.py`），指令带只有环境 + 项目 `AGENTS.md`，memory/skills/task 系工具关闭，git 根被 `git_confine_to_workspace` 限制在 workspace 内。审批请求由 `DENY_CONTINUE_USER_INTERACTION_PORT` 自动拒绝并以 observation 回流——一次拒绝不会终结子 run。
- **失败与预算**：墙钟硬超时（默认 1200s）与预算收敛提醒由 app 层承担；超时/失败一律带部分结果回流，绝不向上抛。
- **后台派生**：`subagent_background` 打开时（只有交互式 tty CLI 打开，headless/SDK/管道输入默认同步），`explore` 的 schema 增加 `run_in_background`（默认 true），并注册 `subagent_kill`。`SubagentTaskRegistry` 用全新的 `contextvars.Context` 起 asyncio 任务，因此用户 stop 不会取消它们；任务不跨 resume 存活。完成通知复用后台 bash 的 drain 纪律（单一 peek/mark 源），两类任务都在 **plan mode 期间照常投递**。
- **答案落盘**：`SubagentOutputStore`（`core/persistence/subagent_outputs.py`）写入只读的 `austere://subagent/<task-id>.md`，同步与后台两条路径共用同一个 store；`/rollback` 按 URI 前缀显式跳过这些答案。
- **事件**：`subagent_progress` 是 live-only 进度（绝不进 `run.events`），`subagent_task_notified` 是持久化的完成通知，见 `doc/frontend_integration.md` 的事件目录。

完整契约（deny 名单、预算档位、通知 payload、TUI 面板）见 `doc/agent_reference.md` § Tools / MCP Details。

## Persistence

`RunSnapshot` 保存：

- schema version
- run id
- graph identity 和 metadata（当前 `cwd`、完整 workspace 列表、工具模式）
- state
- history
- artifacts
- steps
- events

codec 会保留 JSON-safe 值；bytes 用 base64；不可序列化对象降级为 metadata + `None`。恢复上下文主要依赖 tool result text、status、metadata 和 artifact refs，因此这种降级不会破坏常规恢复。

默认 `SQLiteRunStore` 使用分层存储：`~/.austere/runs.sqlite3` 只保存全局索引，真实 run 数据写入 `~/.austere/runs/<run_id>/run.sqlite3`，大 artifact 内容写入 per-run `objects/sha256/...`。per-run SQLite 用 entity/ref 表保存当前 resume projection、rollback checkpoint、workspace mutation 和 tool invocation journal；checkpoint 只保存有序 refs，不复制完整 snapshot。SQLite 的 node-boundary autosave 只更新 resume projection，不写 rollback checkpoint row；SQLite step input 只保存 token/truncation metadata，不保存历史 input messages 和 tool schemas。流式 `text_delta`、`thinking_delta` 和 `content` 是实时 UI 事件，不持久化；`/replay` 从 history、journal 和 durable events 做语义回放。删除或 prune 后可调用 `SQLiteRunStore.compact()` / `vacuum()` 清理 orphan object 并对根索引和 per-run DB 执行 VACUUM。`InMemoryRunStore` 可通过 `--run-store memory` 用于纯内存场景，不写磁盘。

列表类操作走 `SavedRunRecord` 轻量投影：`list()` 跳过无法解码或 schema 不兼容的 snapshot/record，`list_records()` 则把它们标为 `corrupted` 并保留错误文本，供 `/runs` 展示和用户清理。`list_resumable_records(workspace_keys, limit=...)` 专供无参数 `/resume` 的 saved-run 选择，筛出当前 workspace 中的 waiting / executable incomplete 记录；SQLite 后端从索引表查询，避免恢复完整 run。直接 `load()` 坏 snapshot 会抛 `SnapshotDecodeError`；schema 版本不支持会抛 `SnapshotVersionError`。当前 snapshot schema 为 `v6`（`SNAPSHOT_SCHEMA_VERSION`），且**只接受 `v6`**——加载旧版本 saved run 一律抛 `SnapshotVersionError`、在 `/runs` 中标为 `corrupted`，需重建，不提供迁移。捕获的 runtime instructions 按内容哈希存入 per-run `runtime_instruction_entities` 表，run_meta 与各 checkpoint 仅保存 hash 引用，跨 checkpoint 去重，孤儿实体由 `compact()` 清理。

`/resume latest` 和 CLI `--resume` 使用 snapshot / record graph metadata 做 workspace-aware 选择：优先加载与当前 workspace 集合有交集的最近 run，找不到匹配才回退到全局最近 run 并提示 fallback。交互式无参数 `/resume` 先继续当前已加载的可执行 run；当前 run 不可直接继续时，才展示当前 workspace 的可恢复 saved-run 选择器。`/runs` 默认展示最近 5 条 record，包含状态、节点、summary 和主 workspace；`/delete-run <run_id>` 删除指定 saved run，`/prune-runs --done` 只删除已完成 run，保留 waiting、incomplete 和 corrupted。

Tool invocation journal 是 node-boundary resume 的补充，而不是替代。它记录每个 tool call 的 planned、policy/approval、started 和 terminal 状态。恢复时，`STARTED` 但无 terminal result 的调用会变成 `unknown_after_crash`，不会自动重试；terminal result 已落 journal 但未落 history 的调用会补 `ToolObservation`；还未 started 的 pending call 仍由 `/resume` 继续。拒绝路径的 `continue_batch` / `continue_graph` 会在恢复时重放，避免 batch 或 graph 控制语义丢失。

Rollback checkpoint 是面向用户撤销的独立时间线，不是 graph resume 指针。`AgentRuntimeV2` 在普通用户输入和 planner 输入前创建 `turn_start` checkpoint，在手动 save、rollback 成功后创建对应 checkpoint。SQLite autosave node boundary 只更新 resume projection，不进入 rollback 时间线。`/checkpoints` 默认只展示用户可见的 `turn_start` 对话回滚点。`ToolExecutor.execute()` 在 provider invoke 期间设置 `ToolExecutionContext`，内建 filesystem 的 `write_file` / `update_file` 借此记录 workspace mutation。`/rollback` 先预览 mutation，再让用户选择只恢复 conversation snapshot 或同时回放可逆 workspace mutation；选择文件回滚时，若当前文件内容不等于记录的 post-change hash，则标记冲突，无冲突或用户传 `--force` 后按反向顺序恢复 previous bytes 或删除新建文件。checkpoint 之后的非第一方 filesystem 写入、`RUNS_CODE`、`NETWORK`、`DANGEROUS` journal 记录会作为 unknown external side effects 展示。成功 rollback 会恢复 checkpoint snapshot，并 prune 目标 sequence 之后的 checkpoint/mutation，避免旧时间线继续参与 `/rollback --last-turn`。

## TUI event 策略

`austere/tui/` 自身的分层、token 层（`theme.py` / `keys.py` / `messages/` 三个平级单一来源）、i18n 契约、以及 14 条设计不变量各由哪条 meta-test 守住，全部在 `doc/tui_contract.md`；本节只讲事件 → 渲染的映射策略。

- `TEXT_DELTA`：进入 streaming markdown display；compact 节点输出绕过 markdown stream，直接打印。
- `THINKING_DELTA`：显示 spinner；如果已经开始 streaming，不打断可见 markdown buffer。
- `TOOL_CALL_STARTED` / `TOOL_CALL_COMPLETED` / `TOOL_DENIED`：走 tool renderer registry。
- `POLICY_DECIDED(allow)`：静默。
- `POLICY_DECIDED(require_approval|deny)`：渲染 policy 提示；`require_approval` 且 payload 带 `pending_safety_review=true` 时改为渲染一行"审查中"（`safety · <tool> · reviewing command…`）而不是 "review required"——safe verdict 会自动放行、不会出现审批面板，事件不能承诺一个可能不发生的人工审批。
- `SAFETY_REVIEWED(safe)`：渲染一行自动放行痕迹（`safety · <tool> · safe · auto approved (<model>)`）；其余 verdict 静默——审批面板本身会展示 verdict/categories/evidence，避免重复。
- `APPROVAL_REQUIRED` / `TOOL_INVOCATION_*`：默认静默，避免和 policy/tool call 展示重复。
- `CONTENT`：不渲染，避免重复打印。
- `RUN_PAUSED` / `RUN_COMPLETED`：收尾 streaming display。

Tool renderer registry 是 TUI 的扩展点。read-only filesystem 成功结果默认静默；`write_file`、`update_file`、`bash`、兼容名 `run_bash`、以及 Windows `shell` 在 approval/result 阶段有专门渲染。`write_file` / `update_file` 的**审批**渲染优先消费 `ToolInvocation.preview`（`ToolExecutor` 审批前经 provider `preview()` 钩子附加的只读 `ToolPreview`，仅审批期存在、不进快照），把基于真实文件的 diff 渲染成带行号的 GitHub 风格 review（删除暗红底、新增暗绿底、字体原色）；没有 preview 时回退到参数级 diff（标注 “no file context”，直接对比 `old_string` 和 `new_string`）。**结果**阶段的 diff 改由 `ToolResult.display_diff` 驱动（执行时计算、随 result / completed 事件持久化、不进 LLM 投影），live 与 replay 复用同一 renderer，因此自动审批下与 `--resume` 后都能看到写后 diff。工具特定的非 diff UI 载荷走并列的 `ToolResult.display_metadata`：它同样随 result 持久化并透传 completed event 与 replay、同样不进入 LLM 投影；不要复用 `provider_metadata`，后者保留给 provider 协议数据并会复制到投影消息 metadata。`update_file` 返回给 LLM 的是 diff-less 摘要（避免把对模型冗余的 diff 塞进工具返回）。

## Bash sandbox

first-party POSIX `bash` execution toolset 有两种模式：

- `sandbox`：与 host 相同以第一个 workspace 为 cwd，但命令被包进 OS 沙箱（macOS Seatbelt `sandbox-exec` / Linux bubblewrap）：全盘可读，写入只允许 workspace roots、每次调用的 runtime 临时目录、`/tmp` 和 `/var/tmp`（大量程序硬编码共享临时目录而不走 `TMPDIR`，故放开写以保证日常可用；与全盘可读同级的隔离让步）；macOS 还允许经 `confstr` 解析的每用户 Darwin 临时/缓存目录（通常为 `/var/folders/.../{T,C}`），因为 Xcode 工具链会绕过 `TMPDIR`/XDG 并直接写入这些目录。env 保留敏感值过滤，并采用“读真实、写沙箱”的 HOME 策略：`HOME` 保持宿主真实值，使 git/cargo/rustup 等工具能读取用户配置，但 OS 沙箱仍拒绝写入真实 home；只有写热点缓存（`XDG_CACHE_HOME`，以及不遵循 XDG 的 npm/yarn 缓存 `npm_config_cache`/`YARN_CACHE_FOLDER`）和 `TMPDIR`/`TMP`/`TEMP` 等临时变量重定向到可写的 runtime 目录，`XDG_CONFIG_HOME`/`XDG_DATA_HOME` 保持真实 home 对应值。**网络不隔离**：沙箱共享宿主网络栈，coding agent 需要访问宿主上的 127.0.0.1 服务（dev server、DB、代理）来调试，Linux 若用 `--unshare-net` 会把 loopback 隔进独立 netns 破坏这一点，故不启用；外部网络也因此开放。受控网络（域名 allowlist）是独立的后续件，见 `doc/notes/implemented/2026-07-07-sandbox_default_mode_plan.md`。
- `host`：以第一个 workspace 为 cwd，完全继承用户环境变量（env 过滤不是安全边界——被批准的命令本就能读 `.env`，剥掉 `DATABASE_URL`/`*_TOKEN` 类开发配置只会静默弄坏真实工作流；代价是 `env` 之类命令可能把秘密带进 LLM 上下文，真正的防线仍是逐命令人工审批。需要收紧用 `--minimal-env` + `--env-allow`），使用命令 blocklist、rm 目标检查、关闭子进程 stdin、stdout/stderr runtime 临时文件捕获、bounded timeout cleanup 和输出截断。

两种模式都不给子进程设置 rlimit——内存/fd/CPU 上限继承用户环境的 ulimit。`RLIMIT_AS` 这类地址空间上限会打破现代运行时的大地址空间预留（V8 wasm trap handler 每实例预留约 10 GiB 虚拟地址、不占物理内存，Node 24 的 `fetch`/pnpm/Vitest 都因此在 4 GiB cap 下失败），而且它按进程计、度量的不是物理占用，本就防不住多进程负载耗尽内存。进程资源隔离与网络隔离一样是独立的后续件；前台命令仍受墙钟超时 + 进程组终止兜底，后台任务由 `bash_kill` 管理。

**额外可写根**：setting.json `sandbox.writable` / `--sandbox-writable`（CLI 整体覆盖文件，空值清空；host 模式忽略并警告）在 sandbox 模式放开额外目录写权限，按 workspace root 对待（git 元数据只读、symlink `.git` fail-closed 守卫、rm 根删除守卫同等覆盖），只影响 shell 沙箱、不改文件系统工具的 out-of-scope 升级。启动时 fail-closed 校验（`shell/writable_paths.py`）：必须是存在的目录；比较按文件系统身份（inode）进行，大小写别名与 symlink 无法绕过；硬拒绝 `/`、HOME 及其祖先、`/etc` 与凭据目录（`~/.ssh`/`~/.aws`/`~/.gnupg`，双向祖先/后代关系）；TOCTOU 守卫拒绝父目录可写（workspace / scratch 区 / 另一个额外根）或包含 workspace root 的配置——可写父目录允许命令 `rm root && ln -s / root` 在下条命令突破沙箱。

**拒写引导**：沙箱内前台 bash 命令非零退出且原始输出匹配拒写特征（permission denied / read-only / EACCES / EPERM / EROFS，以及可写性预探测类工具不带 errno 的措辞——not writable / write permission(s)，须与同行的文件系统名词（path / directory / folder / dir / location）配对出现，避免命中 stream、远程 bucket/仓库 ACL 等非文件系统对象上的同类字眼；「cannot write」这类裸写失败措辞刻意不收：真实拒写几乎总伴随 strerror 文案，而裸措辞常见于无关的应用错误）时，结果标记 `data["sandbox_denial_suspected"]`（持久化供审计、不进 LLM 投影）并在文本尾部追加 `[sandbox hint]`。hint 是唯一的逃逸驱动：模型据此自行以 `sandbox=false` 重发命令（新 tool call，走 DANGEROUS 审批）——harness 从不改写工具参数，agent 收到的 observation 恒与其给出的参数一致。超过 50k 截断时 hint 与审计标记都在 journal 投影上保留。

如果主机没有可用的沙箱后端（`select_backend()` 返回 None；探测是功能性的，真实执行一次 `sandbox-exec`/`bwrap`），工具配置会失败。这是故意的（fail-closed）：sandbox 模式不能静默降级成普通 shell。

执行工具不再做 workspace 路径 guardrail：普通文件参数、重定向目标、`file://` URL、shell 展开和字面绝对路径不会被执行工具按 workspace 边界静态拒绝。它仍保留命令 blocklist 和删除目标检查；删除目标检查拒绝 workspace root 删除和通配删除，降低误删风险。host 模式没有 OS 级隔离，因此不可信任务应使用 sandbox 模式，并保持人工审批。

stdout/stderr 不直接挂在 subprocess PIPE 上等待 EOF，而是写入 runtime 临时文件，shell wrapper 退出后由 toolset 读取并截断。这样 `cmd &` / `command &` 启动的后台任务如果继承了输出句柄，也不会让工具一直等待 EOF；后台任务可在 wrapper 正常退出后继续运行。需要稳定查看输出时，应显式重定向到 workspace 内日志文件，例如 `> server.log 2>&1`。timeout 仍作用于 shell wrapper，超时路径继续负责清理 POSIX 进程组或 Windows 进程树。

### 命令 blocklist

bash/shell 的命令 blocklist 只保留 `_HARD_RED_LINE`：无条件拒绝。涵盖不可逆磁盘/引导/备份破坏、提权、fork bomb、mount/chroot、覆盖系统配置。当 `.exe` / `.com` / 全路径 / 引号变形可能绕过纯模式匹配时，红线按**归一化命令名**匹配（`_normalize_command_name` 会剥 `.com/.exe/.cmd/.bat/.ps1` 并取 basename），所以 `format.com C:`、`C:\Windows\System32\cipher.exe /w` 等都会命中。

blocklist **不是安全边界**：host 模式没有 OS 级隔离，因此真正的防线是逐条人工审批——务必保持审批为 manual，不可信任务用 sandbox 模式（OS 沙箱限制文件写入范围，限制爆炸半径；网络当前不隔离）。历史上的 `--trust` flag 及其 `tool_trust` 传递链、TUI 底部的 `trust` / `non-trust` 标记均已删除。

## Windows shell toolset

first-party Windows `shell` execution toolset 只支持 `host` 模式，以第一个 workspace 为 cwd，完全继承用户环境变量（同 POSIX host 模式；需要收紧用 `--minimal-env` + `--env-allow`），使用命令 blocklist、删除目标检查、关闭子进程 stdin、stdout/stderr runtime 临时文件捕获、进程树超时清理、bounded timeout cleanup 和输出截断。后端自动选择 `pwsh` / `powershell.exe` / `cmd.exe`。

Windows `shell` 不支持 sandbox 模式：Windows 当前实现没有提供等价的 OS-level 沙箱后端，因此会显式失败而不是静默降级。

Windows 测试中，符号链接覆盖可能因为未开启 Developer Mode 或缺少管理员权限而跳过；这属于平台能力限制，不代表 filesystem guardrail 行为失败。

## 已知限制

- CLI 目前产品化了普通 ReAct 输入和 plan mode（`@planner` / `/plan`）；其他 graph 范式还没有产品化入口。
- resume 是 node-boundary；tool invocation journal 能恢复或标记 mid-tool crash 状态，但外部副作用仍不保证 exactly-once。
- rollback 只精确回滚 first-party filesystem `write_file` / `update_file` 的 workspace mutation；命令、网络、危险工具和第三方写入只能作为 unknown side effects 提醒用户。
- bash sandbox 依赖主机可用的 OS 沙箱后端（macOS Seatbelt / Linux bubblewrap），fail-closed；filesystem 等进程内工具不经过 OS 沙箱，靠 Python 路径校验限定 workspace。
- bash/shell 执行工具不做 workspace 路径守卫；host 模式无 OS 隔离，安全依赖人工审批、命令 blocklist、删除目标检查，以及不可信任务使用 sandbox 模式。
- Windows `shell` 只支持 host 模式；真实 Windows 环境需要额外 smoke test 覆盖 PowerShell/cmd 启动和超时清理。
