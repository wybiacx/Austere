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
austere/core/resources       AustereResourceResolver / austere:// URI / ToolOutputResourceHandler / MemoryResourceHandler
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
- `resources/` 负责 `austere://` 资源 URI 解析、tool output resource handler 和 memory resource handler。
- `api/` 是公共 SDK 边界；外部嵌入优先使用 `austere.ask` / `austere.Client`，而不是直接装配 `AgentRuntimeV2`。
- provider/model/参数解析集中在 `austere.app.config`；LLM 配置统一来自 `~/.austere/setting.json`（`austere.app.settings_file`），core LLM adapter 只透传已解析的调用参数。setting.json 提供命名 provider 别名：`type`(API 形状:`chat_completions`/`anthropic_messages`/`openai_responses`,`chat_completions` 必填 `base_url`)/`base_url`/`api_key_env`、provider `defaults`、per-model `params`(raw 透传)/`capabilities`(per-field merge over LLM 类默认)/runtime 覆盖(`token_budget`/`compact_threshold`/`max_steps`)。`LLMFactory` 同时分发内置预设名(CLI 路径)与这 3 个 adapter kind(文件路径)。选择优先级 `--provider`/`--model` > `active` > 内置默认；参数优先级 **CLI flag > 文件 > 内置默认**。**参数类环境变量已废除**(仅保留 `*_API_KEY` 鉴权与 `*_BASE_URL` 传输回退)；runtime 三参由 `resolve_runtime_settings` 解析，文件缺失时退回内置默认。
- headless runtime 装配集中在 `austere.app.factory`，供 SDK 和其他无 UI 嵌入复用。
- 除 `austere/app/cli.py` 负责构造 `TerminalAdapter` 外，app 层不 import `tui`：运行输出通过 `RunEventSink`，用户决策通过 `UserInteractionPort`，会话 command/query 通过 `AgentSession`。`NullRunEventSink` 和 `DenyUserInteractionPort` 是 headless/SDK 默认实现。
- slash-command 屏跨 app↔tui 的数据形状是 `austere.app.views` 中的 view-model dataclass；`tui/renderer.py` 不允许读 `runtime.*` / `history.items()` / `executor.provider` / `list_saved_runs`（meta-test 守契约）。
- 用户问题和 plan review 跨 app↔tui 的数据形状分别通过 `ask_user_question` 的工具回调结果和 `PlanReviewRequest` / `PlanReviewResult` 承载；它们和普通工具 approval 是不同协议。计划澄清没有单独的 callback；planner 需要用户决策时统一调用 `ask_user_question`。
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

plan review 使用 graph pause。`@planner <task>` 和 `/plan <task>` 先写入 `plan_request`，把 `current_node` 设为 `plan_draft`；agent 也可在 ReAct 回合内经 `enter_plan_mode` 工具走 `plan_enter` 节点进入同一 planner 循环（见 Plannable ReAct graph 一节）；planner 可通过 `ask_user_question` 工具请求必要用户决策，回答作为 tool observation 回到 `plan_draft`，再生成计划并停在 `plan_review` 等待用户 review（经 `UserInteractionPort.request_plan_review`）。不存在独立的 plan clarify node 或 `request_plan_clarification` 回调。普通新输入会取消 active plan，并在必要时先为 pending plan tool calls 补 synthetic denied observations。所有从 plan 模式交还控制权给 ReAct 的消息都以 `PLAN_MODE_EXITED_MARKER`（`[plan mode exited]`）开头——approve/cancel 的 review handoff 如此，`begin_turn` 重定向取消 active plan、或丢弃一个未被消费的 `enter_plan_mode` 请求（成功进入请求后 run 在 `plan_enter` 之前停止）时，也会追加一条带标记的 synthetic user 消息（`node_id="plan_exit"`）；deferred 不是退出，不带标记。没有这个标记，react agent（尤其经 `enter_plan_mode` 进入后，其 "Entering plan mode" 工具结果仍留在 react 上下文里）可能误以为自己仍在 plan 模式中。

用户主动停止当前轮的信号由具体 adapter 转成 `StopSignal`，REPL 调用 `AgentSession.request_stop()`。`AgentSession` 写入 `InterruptStateKey.USER_STOP_REQUESTED` / `InterruptStateKey.CANCEL_REASON` 并取消当前 active task。其中 `USER_STOP_REQUESTED` 是进程内 transient 信号，在 `RunState` 序列化边界（`_encode_run_state` 经 `TRANSIENT_STATE_KEYS`）被剥离、绝不持久化，避免 resume 触发一个从未发生的 stop；`CANCEL_REASON` 则持久化，供下次 `begin_turn()` 解释未匹配的 pending tool calls。`LLMNode` 在流式生成阶段被取消时保存 partial assistant message 和 interrupted metadata；`ToolNode` 在工具阶段被取消时保留已完成 observation，并把当前/剩余工具调用记录为 denied/canceled observation。core 只依赖 `austere.core.runtime.interrupts` 中的 `StrEnum`，不认识 Esc、prompt_toolkit 或任何 TUI 细节。

## Prompt 层

`austere.core.prompts` 将 prompt 文本和分层渲染从 app config、context builder、agent graph 和 node 中收敛出来：

- `catalog.py` 保存 ROLE、compact、planner、approved-plan、repair 等 prompt 文本。
- `profiles.py` 定义 `react`、`compact`、`planner` 三类 profile，每个 profile 由有序 `PromptLayer` 组成。
- `PromptAssembler` 按 `priority` 和定义顺序把 profile 渲染成 `list[LLMMessage]`（`render_profile_messages` / `render_messages` 都返回 list）。`PromptAssembly`（`prompts/model.py`）定义了 profile + messages + tools 的聚合结构，当前已定义和导出但 PromptAssembler 尚未消费，为预留数据结构。

`ContextWindow` 仍然是 provider 调用边界，包含 `llm_messages`、`llm_tools`、`estimated_tokens` 和 `truncation_report`。`AdaptiveHistoryBuilder` 负责把 prompt profile 输出、latest summary、history message/tool observations 投影为 `ContextWindow`；它不拥有 prompt 文本。`LLMNode` 和 `LLMStructNode` 不理解 prompt 层，只消费 `ContextWindow.llm_messages` / `ContextWindow.llm_tools`。Provider-specific wire shape 只在 adapter 层由 `LLMMessage` / `LLMToolSchema` 投影生成。

`austere.core.instructions` 是运行期指令入口：`InstructionSource` / `InstructionBundle` 把 environment、project、user preference 等外部指令归一化为 `PromptLayer`，再由 context builder 注入当前 prompt profile。默认 runtime source 会生成当前工作目录、workspace、OS/Python、当前日期和时区、内建工具模式、外部 MCP 状态等稳定环境摘要，并读取工作目录/workspace 根目录中的 `AGENTS.md`（截断上限 `DEFAULT_PROJECT_INSTRUCTION_CHAR_LIMIT`，16000 字符，避免大文件主导 prompt）。只有实际启用 bash/shell 工具时才会注入 shell env 策略，环境变量值和 API key 值不会注入 prompt。环境层只放短事实，`austere://` 的行为规则归 tool-use prompt 层独有，不在此重复。新 run 会在 runtime 创建时捕获 `runtime.instructions`；同一个 run 的普通 turn、`/resume` 和 `austere --resume` 都恢复并复用该 run 已保存的 instruction bundle，避免 system prompt 前缀漂移影响 provider prompt cache。`runtime.refresh_runtime_instructions()` 仅作为显式维护/debug 边界使用，不由普通用户轮次或 resume 隐式调用。`prompts/` 不负责读取 workspace 文件，只保存静态 prompt 文本和 profile。

memory 启用时（默认；`--no-memory` 关闭），`runtime_instruction_sources` 还会加入 `memory_instruction_source`，注入 memory 根（`austere://memory/`、`austere://memory/global/`、当前 project memory `austere://memory/projects/<workspace_id>/`）、index 摘要片段和使用规则（memory 仅 Markdown，相关时才读、用户明确要求才写）。memory 仅在 `memory_root` 和 `current_project_memory_uri` 都存在时注入；初始化失败时改为注入错误类名。详见 `## Memory`。

skill 子系统（默认开启）通过 `skill_manifest_instruction` 把已发现 skill 的 name + description 列表注入 prompt（priority 57，位于 memory 56 和 safety 70 之间）。这是 progressive disclosure 的发现层：只有轻量的 name/description 进入 prompt，skill 的完整 `SKILL.md` 正文由 LLM 按需通过 `skill` 工具加载。无 skill 时返回 `None`，不注入任何内容。详见 `## Skills`。

ReAct 的 `gate` / `llm` context 使用 `AdaptiveHistoryBuilder(instruction_layers=...)` 注入这批 layers；planner 的 `PlanDraftContextBuilder` 也单独接收同一批 layers，因为它会从 prior ReAct context 中剔除 system messages；compact context 不注入项目指令。

## ReAct graph

```text
gate -> [llm | compact]
llm -> [tools | human]
tools -> gate
compact -> gate
human -> gate
```

`gate` 使用和 `llm` 相同的 context policy 预估上下文。超过阈值或设置 `force_compact` 时进入 `compact`，由 `SummarizeNode` 调用 LLM 生成 summary。summary 写入 history 后再回到 `gate`。图片附件的 payload 大小不参与自动 compact 触发；自动 compact 只处理文本上下文和工具 schema 预算，图片大小风险在附件入口和 provider 调用前检查。

`llm` 没有产生 tool call 时路由到 `human`。这会让交互式 ReAct 在每次最终回复后停下来等待下一条用户消息；此状态在 `/runs` 中显示为 `waiting`，加载后不自动继续执行。

## Plannable ReAct graph

`build_plannable_react_graph()` 在 ReAct 图外接一个 planner 子图。普通对话仍从 `gate` 进入；`@planner <task>` 和 `/plan <task>` 从 `plan_draft` 进入；agent 也可以在 ReAct 回合中调用 `enter_plan_mode(task)` 工具自主请求进入 planner(见下)。

```text
plan_draft -> [plan_tools | plan_review]
plan_tools -> plan_draft
plan_review -> [gate | plan_draft | stop]
gate -> [llm | compact]
llm -> [tools | human]
tools -> [plan_enter | human | gate]
plan_enter -> plan_draft
compact/human -> gate
```

`PlanDraftNode` 使用 `LLMStructNode`、planner system prompt、runtime instruction layers 和专用 context builder；`LLMStructNode` 缓冲 planner 正文直到节点完成，不向 UI 流式输出 draft body，也不为该次调用附加 JSON `response_format`。planner 有 tool call 时进入 `plan_tools`；无 tool call 且输出非空时，输出文本就是直接 Markdown plan，并送到 review。需要用户决策或偏好时，planner 调用 `ask_user_question`，由 tool observation 回到 `plan_draft` 继续生成或修订计划。planner context 会先把最近一次 `plan_request` 之前的可见 history 交给普通 ReAct `llm` context builder 投影（默认是 `AdaptiveHistoryBuilder`，因此已有 summary 时使用 latest summary + 之后的消息/工具结果），去掉其中的 ReAct system message 后，再投影当前 plan loop 的 planner request、draft/review feedback 以及 `plan_tools` observation。带 `plan_internal=True` 且没有 `react_context=True` 的旧 planner 记录不会进入这个前置上下文。

`PlanToolNode` 复用 `ToolNode`，executor 包装 runtime provider 为 planning provider：只允许 `RiskLevel.SAFE`、`RiskLevel.READS_FS` 和 `RiskLevel.USER_INPUT` 工具出现在 schema 中，也只允许这些工具被 invoke。允许的工具仍继续经过原始 `PolicySet`；`USER_INPUT` 工具必须走用户问题回调，不会被 auto approval 跳过。用户取消或缺少 UI 时，`ask_user_question` 返回 denied observation 并按工具执行控制停止当前 graph。

`PlanEnterNode` 是 agent 自主进入 planner 的过渡节点。`enter_plan_mode(task)` 工具(SAFE,`ToolPlanning(available=False)`,planner 只读视图永远看不到它)只把 task 写入 `RunState.data` 的 `plan_enter_request` 键;plannable 图**替换**了继承自 ReAct 的 tools 路由——`approval_canceled` 优先回 `human` 并清除请求键,否则检测到请求键路由到 `plan_enter`。`plan_enter` 弹出请求、在图中途补齐 `begin_plan_turn` 在回合边界做的两笔:追加 `node_id="plan_request"`、`plan_internal=True` 的锚点消息(经 `NodeResult.message_metadata` 覆盖引擎基底 metadata),再 `init_plan_state`,然后沿普通边进入 `plan_draft`。已在 plan 中调用工具会 denied;工具返回的所有结果——成功、denied、空 task 的 error——都带 `ToolResult.stop_batch=True`(瞬态控制流字段,codec 不持久化),executor 将其映射为 `continue_batch=False`,`ToolNode` 取消同批剩余 tool calls(成功/error 路径 CANCELED termination,denied 路径 SKIPPED_AFTER_DENIAL)——工具描述承诺"该工具返回的每个结果都会取消其后批量调用":模型可能据此把副作用调用批在 enter_plan_mode 之后,denied 或空 task 都不能放行它们。"进入计划审查前不再执行任何东西"因此是机械保证而非提示词约定。承诺之外的唯一路径是 raw 参数 JSON 解析失败:`ToolNode` 在进入 provider 之前就合成 error 观察(不经 journal),与所有工具一致不停批——所以描述和指令层都要求单独调用该工具、不要批其他调用。该保证覆盖崩溃恢复:journal 落库 `continue_batch=False` 后、节点边界 autosave 前崩溃时,`_apply_recovered_batch_controls` 会识别任何非 denied 的 `continue_batch=False` 终态记录(COMPLETED/FAILED),像正常路径一样为同批剩余 pending calls 写入 CANCELED 恢复观察并清空 pending;成功记录还会从 journal 的 `task` 参数重建工具写入的内存状态(`plan_enter_request` 与 used 标志随未持久化的 RunState 丢失)——resume 后 tools 路由仍进入 `plan_enter`,不依赖 LLM 从可见的 ok 观察中自行察觉 plan 其实没有进入。denied 记录则按 journal 的 `continue_batch=False` 走既有 denial 回放,跳过同批剩余调用。工具注册由装配层的 `plan_state_provider` 决定:CLI runtime 默认传入,headless 装配默认不注册(`HeadlessRuntimeConfig.plan_mode_tool=False`)——deny interaction port 会把 review 直接 cancel,自动进 plan 等于让无人值守 run 提前终止。防滥用是双层机械闸 + 软引导:每用户回合最多自动进入一次(工具接受请求时置位 `plan_enter_used_this_turn`,重入 denied,`begin_turn`/`begin_plan_turn` 在下一次用户输入时清除,同时丢弃未被消费的陈旧请求键(`begin_turn` 丢弃时追加 `[plan mode exited]` 通知);该标志随快照持久化,回合中途 resume 仍受限),CLI `--no-auto-plan` 可整体关闭该工具(`/plan`、`@planner` 不受影响),其上是工具描述 + 仅注入 ReAct 上下文的指令层;出口的 plan review 闸门保留人的最终决定权。TUI 在 `plan_enter` 的 `NODE_STARTED` 上打一行进入痕迹。

`PlanReviewNode` 通过 `UserInteractionPort.request_plan_review()` 请求用户审阅：

- approve：`state.data["plan"]` 标为 approved，并追加一条 `react_context=True` / `plan_handoff=True` / `plan_approved=True` 的 user message，包含原始请求、批准计划、`ask_user_question` 用户答案和 review feedback，随后路由到 `gate` 执行。
- reject/chat：把反馈写成 `plan_internal=True` 的 user message，路由回 `plan_draft` 修订。
- defer：追加一条 `react_context=True` / `plan_handoff=True` 的 deferred handoff，标记该计划未批准不可执行，然后 pause 在 `plan_review`（`_plan_review_route` 返回 `None` → stop），保留当前计划供 `/resume` 继续审阅。
- cancel：追加一条 canceled handoff，标记该计划已取消不可执行，然后标记计划 canceled 并结束当前图（返回 `None` → stop）。
- 未知 action：fail-closed 为 cancel，避免继续执行未确认计划。

ReAct 的 `gate` / `llm` / `compact` context builder 被 `ReactPlanFilterContextBuilder` 包装，会过滤 `plan_internal=True` 的 history item。显式 `react_context=True` 的 plan review handoff 会进入执行上下文；同一 `plan_id` 只保留最新 handoff，避免 deferred 后又 approved 时产生冲突上下文。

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

`LLMNode` 不持有 `ToolExecutor`；它只接收 `ContextWindow.llm_messages` 和 `ContextWindow.llm_tools`，调用 `BaseLLM.generate_stream()` 并组装文本、reasoning 和 tool calls。`LLMStructNode` 复用同一类流聚合逻辑，但会缓冲 assistant 正文而不发 `TEXT_DELTA` / `CONTENT`，用于 plan draft 先进入 review 再展示；它不负责 structured-output kwargs。

`ToolNode` 不实现 policy；它只解析 tool call 参数、构造 `ToolInvocation`、调用 executor，并把 tools 层 audit event 适配为 runtime `EventKind`。

## Tool policy

`ToolExecutor.execute()` 是唯一策略入口：

1. 根据 `PolicySet` 做 allow / deny / require approval。
2. deny 时返回 synthetic denied result，不调用 provider。
3. require approval 时，先看 `PolicySet.approval_mode`：`auto` 直接视为已批准；`fs_auto` / `fs_auto_safety` 只对 `READS_FS` / `WRITES_FS` 短路批准；`fs_auto_safety` 额外对带 `command` 参数的 EXECUTION 工具做一次 LLM 安全审查（`CommandSafetyReviewer`）——`safe` 一次性放行（journal 理由 `llm_safety_review:safe`），`uncertain` / `dangerous` / 审查不可用则把 verdict 瞬态挂到 invocation 上走 approval callback；否则才调用 approval callback。
4. approval allow 后调用 provider。
5. 发出 invocation started/completed/failed audit event（安全审查另发 `SAFETY_REVIEWED`）。

默认 app policy 对以下风险工具要求审批：

- `WRITES_FS`
- `RUNS_CODE`
- `NETWORK`
- `DANGEROUS`

`PolicySet.approval_mode` 是 session-level override，由 `AgentSession`（响应 Terminal Shift+Tab、`/approval` 命令）在 `manual` / `fs_auto` / `fs_auto_safety` / `auto` 间循环切换，adapter 只请求 session 切换。executor 和 session 共享同一 `PolicySet` 实例，因此切换即时生效，不需要 UI 全局变量。

用户问题和 plan review 不等于普通工具 auto-approve。`RiskLevel.USER_INPUT` 工具不绑定 Shift+Tab auto approve，必须走 user question callback；`DenyUserInteractionPort` 会拒绝用户问题，并让 plan review 默认 cancel，避免无 UI 场景自动执行未审阅计划。因此无人值守（headless）场景通常用 `tool_selection` 在 listing 层去掉 `ask_user_question`（见下），否则 agent 一旦提问就会因 `USER_INPUT` 永不被 auto approve 而卡住整个 run。

工具面裁剪走 listing 层，不走 policy 层。传入 `tool_selection`（`ToolSelection`：按工具名 + 按 `RiskLevel` 的 allow/deny，`deny` 优先）时，`AgentRuntimeV2.start()` 把组装好的 `CompositeToolProvider` 包一层 `FilteredToolProvider`（`providers/filtered.py`）：被过滤的工具不进 `list()`、不进 LLM schema，模型看不见就不会调用。它是 owning 包装（替换 `self.provider`），委托 `preview`/`preflight`/`close` 以保住 approval preview 通道和 MCP 子进程回收；与 planner 只读视图叠加时取交集（planner 至多只读）。经 `ask` / `Client` / `HeadlessRuntimeConfig` 的可选 `tool_selection` 暴露。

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

默认 first-party 工具组合：

- `host`：POSIX 为内建 `safe`、`filesystem`、`git`（只读）、`bash`；Windows 为内建 `safe`、`filesystem`、`git`（只读）、`shell`
- `sandbox`：内建 first-party provider 按 tool mode 配置 filesystem / execution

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

默认风险分级中，`read_file` / `find_files` / `list_directory` / 文本搜索工具 / `file_info` 是 `READS_FS`，`write_file` / `update_file` 是 `WRITES_FS`。文本搜索工具在 provider 组装时二选一：ripgrep 在 `PATH` 上时注册 `rg`（ripgrep 引擎，默认尊重 `.gitignore`，rg 原生参数 `glob`/`file_type`/`fixed_strings`/`no_ignore`/`hidden`），否则注册纯 Python 的 `grep`（`include`/`exclude`/`literal`），对应的 read-search instruction 也随之切换。filesystem path 参数接受绝对路径、相对第一个 workspace 解析的 workspace-relative path，以及受支持的 `austere://` resource URI。两种工具模式的 filesystem 语义已统一为 workspace 作用域（sandbox 不再用私有临时目录）：所有普通路径都会经过 realpath 和 workspace/read-only root containment 校验。工具 schema 使用统一基础描述 `Absolute path, workspace-relative path, or supported austere:// resource URI.`，并追加 file/directory/file-or-directory 的目标类型语义，避免 LLM 丢失参数用途。

filesystem implementation 保持 `toolset.py` 作为 public facade 和 per-provider state binder，具体职责拆分到 `state.py`（mode/workspace/resource state）、`paths.py`（路径校验、resource URI、read-only roots、workspace containment）、`reads.py`（`read_file` / `list_directory` / `file_info`）、`search.py`（`find_files` / `grep` / `ripgrep`）、`replace.py`（exact replace 准备和 diff）、`mutations.py`（snapshot、atomic write、rollback mutation recording）、`writes.py`（write/update/preview/preflight）和 `common.py`（JSON/glob/path formatting helper）。新增路径行为应集中修改 `paths._resolve()`，不要在单个工具入口再加绝对路径预检。

`update_file` 的契约是 `file_path`、`old_string`、`new_string` 加可选 `replace_all`，在文件中查找 `old_string` 并替换为 `new_string`。`replace_all` 为 true 时替换所有出现；为 false 时，0 匹配会拒绝并用 `Hint:` 指导纠正，多次匹配也会拒绝并提示开启 `replace_all`。校验通过后执行替换并原子写入，保留文件权限。返回给 LLM 的是 diff-less 摘要（diff 对模型是冗余内容——模型自己写的 `old_string`/`new_string`，无需回显）；执行时的 unified diff 走 `ToolResult.display_diff`（不进 LLM 投影，但随 result / completed 事件持久化，供 live 与 replay 渲染）。

## First-party Providers

Austere 默认使用内建 first-party provider，不启动本地 MCP server。默认 safe provider 只注册：

```text
web_search
```

`web_search` 用于显式联网搜索，标为 `NETWORK` 风险。calculator、get_current_time、text_count、regex_match、json_parse、date_math、hash_text 等 helper builtins 保留实现和 schema，但默认不注册到 first-party 工具集；需要时通过 `build_local_provider(enabled_tools=...)` 显式打开。filesystem 和 bash/shell 作为 first-party provider 直接接入 `ToolExecutor`。

大型工具输出由 provider 在 `ToolDefinition.metadata` 中声明
`OUTPUT_PERSISTENCE_KIND`：shell 前台输出声明 `foreground`，`bash_output` /
`shell_output` 声明 `background`，`web_fetch` 声明 `web_fetch`；`web_search` 只
声明 web category，不声明输出持久化策略。`ToolExecutor` enrich invocation 时把
definition metadata 带入 `ToolInvocation.metadata`，`ToolResultPreparer` 再按该
capability 决定是否保存完整输出、截断 context 文本，并剥离
`web_fetch_full_content` / `web_fetch_content_truncated` 这类内部 metadata。

执行工具除前台同步执行外，还支持 `run_in_background`：立即返回 task id 而不阻塞，由 `bash_output` / `shell_output`（`READS_FS`，读增量日志和状态）和 `bash_kill` / `shell_kill`（`MANAGES_PROCESS` 免审批，非只读：不进 planner，回滚审计计为未知副作用）管理。后台任务创建时从工具执行上下文记录 owner run id，output/kill 对归属其它 run 的任务一律拒绝（无上下文创建的任务不受限，兼容直连嵌入）。后台任务登记在模块级 registry，日志目录在进程退出（`atexit`）或确认 kill 后回收；确认 kill 指进程 `poll()` 已返回退出码，still-terminating 的任务会保留以便重试/查看/兜底回收。后台进程去掉 CPU 时间 rlimit（否则会误杀 CPU 密集的长任务）并强制 `PYTHONUNBUFFERED=1`。`LocalToolProvider.invoke` 通过 `asyncio.to_thread` 把同步工具放到事件循环外执行，长命令不会阻塞 loop（用户停止信号保持可响应），async 工具仍在 loop 上运行；前台命令超时会返回已捕获的部分输出。

## Artifacts

工具结果可能包含大型内容。GraphEngine 会把完整 `Artifact` 放入 `Run.artifacts`，history 和 context 中只保留 `ArtifactRef` 与 summary。这样可以保留可追踪性，同时避免把大对象直接塞进 LLM context。

## Memory

memory 是跨 run 持久的 Markdown 存储，模型可读可写，默认开启（`memory_enabled=True`），`--no-memory` / SDK `memory_enabled=False` 可按 run 关闭（同时关闭 `austere://memory` 资源和 memory instruction 注入）。

存储位于 `memory_root`，默认 `~/.austere/memory/`。`AgentRuntimeV2._bootstrap_memory_store()` 在启动时创建目录布局并补齐缺失的 `index.md`：

```text
austere://memory/                          memory 根目录
austere://memory/index.md                  根索引文件
austere://memory/global/                   跨项目用户偏好和长期上下文
austere://memory/projects/<workspace_id>/  按 workspace 区分的项目 memory
```

`<workspace_id>` 为 `sha256(第一个 workspace 路径)[:16]`。

模型通过普通 filesystem 工具用 `austere://memory/...` URI 访问 memory（读走 `READS_FS`，写走 `write_file` / `update_file`）。`MemoryResourceHandler`（`austere.core.resources.memory`）把这些 URI 解析到 `memory_root` 下的真实文件，仅当 `memory_root` 和 `current_workspace_id` 都提供时才注册进 `AustereResourceResolver`。资源解析层是 memory 与 filesystem 工具的衔接点，工具本身不感知 memory 物理路径。

## Skills

skill 是按需加载的指令手册（on-demand instruction manuals）。每个 skill 是一个目录，内含 `SKILL.md`（YAML-style frontmatter 声明 `name` 和 `description`，正文是完整指令）和可选的 bundled files。skill 子系统采用 progressive disclosure：只有轻量的 name + description 进入 prompt manifest，完整 `SKILL.md` 正文由 LLM 按需通过 `skill` 工具加载，或由用户通过 `/skill` 命令加载。

`SkillRegistry`（`austere.core.skills.registry`）按三层优先级发现 skill：built-in（随包发布，`austere/core/skills/builtin/`）< global（`~/.austere/skills/<name>/`）< project（`<workspace>/.austere/skills/<name>/`）。同名 skill 按优先级覆盖，project 覆盖 global，global 覆盖 built-in。目录名是权威 skill 名；frontmatter 中不匹配的 `name` 被忽略。缺少 description 的 skill 被跳过（不报错），因为没有 description 就没有发现基础。

发现层（name/description）在 session 内缓存；`reload()` 清空缓存重新扫描。skill 正文（`SKILL.md` body）由 `load_skill_body()` 每次实时读取，所以编辑正文立即生效，而新增/删除 skill 或编辑 frontmatter 需要 `/skill reload` 刷新。`AgentRuntimeV2.reload_skills()` 同时刷新 registry 缓存和 instruction bundle，使新 skill 在下一轮对 `skill` 工具、`/skill` 命令和 prompt 中的 Available Skills 列表可见。

`skill` 工具（`austere.core.skills.tool`，`RiskLevel.SAFE`）是 first-party always-on 工具，由 `build_first_party_provider` 在传入 `skill_registry` 时无条件追加。它接收 skill name，返回 `SKILL.md` 正文和 bundled file 列表（相对路径 + 绝对路径，供 `read_file` / `bash` 使用）。加载失败（文件被删除/移动/非 UTF-8）返回带 `Try /skill reload.` 的错误，而不是让 provider 层异常包装掩盖恢复路径。

built-in/global skill root 位于 workspace 之外，所以 `AgentRuntimeV2._filesystem_readonly_roots()` 把它们暴露为只读 filesystem roots，让 `read_file` 能加载 skill 的 bundled files。project skill 已经在 workspace 内，不需要（也不应该）额外暴露——那会让它们变得不可写。

当前随包发布的 built-in skill：`skill-creator`（创建新 Austere skill）和 `skill-installer`（从本地路径/git/URL 安装外部 skill）。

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

列表类操作走 `SavedRunRecord` 轻量投影：`list()` 跳过无法解码或 schema 不兼容的 snapshot/record，`list_records()` 则把它们标为 `corrupted` 并保留错误文本，供 `/runs` 展示和用户清理。`list_resumable_records(workspace_keys, limit=...)` 专供无参数 `/resume` 的 saved-run 选择，筛出当前 workspace 中的 waiting / executable incomplete 记录；SQLite 后端从索引表查询，避免恢复完整 run。直接 `load()` 坏 snapshot 会抛 `SnapshotDecodeError`；schema 版本不支持会抛 `SnapshotVersionError`。当前 snapshot schema 为 `v5`（`SNAPSHOT_SCHEMA_VERSION`），且**只接受 `v5`**——不再兼容旧的 `v4` saved run，加载 `v4` 一律抛 `SnapshotVersionError`、在 `/runs` 中标为 `corrupted`，需重建。捕获的 runtime instructions 按内容哈希存入 per-run `runtime_instruction_entities` 表，run_meta 与各 checkpoint 仅保存 hash 引用，跨 checkpoint 去重，孤儿实体由 `compact()` 清理。

`/resume latest` 和 CLI `--resume` 使用 snapshot / record graph metadata 做 workspace-aware 选择：优先加载与当前 workspace 集合有交集的最近 run，找不到匹配才回退到全局最近 run 并提示 fallback。交互式无参数 `/resume` 先继续当前已加载的可执行 run；当前 run 不可直接继续时，才展示当前 workspace 的可恢复 saved-run 选择器。`/runs` 默认展示最近 5 条 record，包含状态、节点、summary 和主 workspace；`/delete-run <run_id>` 删除指定 saved run，`/prune-runs --done` 只删除已完成 run，保留 waiting、incomplete 和 corrupted。

Tool invocation journal 是 node-boundary resume 的补充，而不是替代。它记录每个 tool call 的 planned、policy/approval、started 和 terminal 状态。恢复时，`STARTED` 但无 terminal result 的调用会变成 `unknown_after_crash`，不会自动重试；terminal result 已落 journal 但未落 history 的调用会补 `ToolObservation`；还未 started 的 pending call 仍由 `/resume` 继续。拒绝路径的 `continue_batch` / `continue_graph` 会在恢复时重放，避免 batch 或 graph 控制语义丢失。

Rollback checkpoint 是面向用户撤销的独立时间线，不是 graph resume 指针。`AgentRuntimeV2` 在普通用户输入和 planner 输入前创建 `turn_start` checkpoint，在手动 save、rollback 成功后创建对应 checkpoint。SQLite autosave node boundary 只更新 resume projection，不进入 rollback 时间线。`/checkpoints` 默认只展示用户可见的 `turn_start` 对话回滚点。`ToolExecutor.execute()` 在 provider invoke 期间设置 `ToolExecutionContext`，内建 filesystem 的 `write_file` / `update_file` 借此记录 workspace mutation。`/rollback` 先预览 mutation，再让用户选择只恢复 conversation snapshot 或同时回放可逆 workspace mutation；选择文件回滚时，若当前文件内容不等于记录的 post-change hash，则标记冲突，无冲突或用户传 `--force` 后按反向顺序恢复 previous bytes 或删除新建文件。checkpoint 之后的非第一方 filesystem 写入、`RUNS_CODE`、`NETWORK`、`DANGEROUS` journal 记录会作为 unknown external side effects 展示。成功 rollback 会恢复 checkpoint snapshot，并 prune 目标 sequence 之后的 checkpoint/mutation，避免旧时间线继续参与 `/rollback --last-turn`。

## TUI event 策略

- `TEXT_DELTA`：进入 streaming markdown display；compact 节点输出绕过 markdown stream，直接打印。
- `plan_draft` 的 `TEXT_DELTA`：只显示 thinking spinner，不流式打印草稿；完整计划由 review 面板展示。
- `THINKING_DELTA`：显示 spinner；如果已经开始 streaming，不打断可见 markdown buffer。
- `TOOL_CALL_STARTED` / `TOOL_CALL_COMPLETED` / `TOOL_DENIED`：走 tool renderer registry。
- `POLICY_DECIDED(allow)`：静默。
- `POLICY_DECIDED(require_approval|deny)`：渲染 policy 提示；`require_approval` 且 payload 带 `pending_safety_review=true` 时改为渲染一行"审查中"（`safety · <tool> · reviewing command…`）而不是 "review required"——safe verdict 会自动放行、不会出现审批面板，事件不能承诺一个可能不发生的人工审批。
- `SAFETY_REVIEWED(safe)`：渲染一行自动放行痕迹（`safety · <tool> · safe · auto approved (<model>)`）；其余 verdict 静默——审批面板本身会展示 verdict/categories/evidence，避免重复。
- `APPROVAL_REQUIRED` / `TOOL_INVOCATION_*`：默认静默，避免和 policy/tool call 展示重复。
- `CONTENT`：不渲染，避免重复打印。
- `RUN_PAUSED` / `RUN_COMPLETED`：收尾 streaming display。

Tool renderer registry 是 TUI 的扩展点。read-only filesystem 成功结果默认静默；`write_file`、`update_file`、`bash`、兼容名 `run_bash`、以及 Windows `shell` 在 approval/result 阶段有专门渲染。`write_file` / `update_file` 的**审批**渲染优先消费 `ToolInvocation.preview`（`ToolExecutor` 审批前经 provider `preview()` 钩子附加的只读 `ToolPreview`，仅审批期存在、不进快照），把基于真实文件的 diff 渲染成带行号的 GitHub 风格 review（删除暗红底、新增暗绿底、字体原色）；没有 preview 时回退到参数级 diff（标注 “no file context”，直接对比 `old_string` 和 `new_string`）。**结果**阶段的 diff 改由 `ToolResult.display_diff` 驱动（执行时计算、随 result / completed 事件持久化、不进 LLM 投影），live 与 replay 复用同一 renderer，因此自动审批下与 `--resume` 后都能看到写后 diff。`update_file` 返回给 LLM 的是 diff-less 摘要（避免把对模型冗余的 diff 塞进工具返回）。

## Bash sandbox

first-party POSIX `bash` execution toolset 有两种模式：

- `sandbox`：与 host 相同以第一个 workspace 为 cwd，但命令被包进 OS 沙箱（macOS Seatbelt `sandbox-exec` / Linux bubblewrap）：全盘可读，写入只允许 workspace roots、每次调用的 runtime 临时目录、`/tmp` 和 `/var/tmp`（大量程序硬编码共享临时目录而不走 `TMPDIR`，故放开写以保证日常可用；与全盘可读同级的隔离让步）；macOS 还允许经 `confstr` 解析的每用户 Darwin 临时/缓存目录（通常为 `/var/folders/.../{T,C}`），因为 Xcode 工具链会绕过 `TMPDIR`/XDG 并直接写入这些目录。env 保留敏感值过滤，并采用“读真实、写沙箱”的 HOME 策略：`HOME` 保持宿主真实值，使 git/cargo/rustup 等工具能读取用户配置，但 OS 沙箱仍拒绝写入真实 home；只有写热点 `XDG_CACHE_HOME` 和 `TMPDIR`/`TMP`/`TEMP` 等临时变量重定向到可写的 runtime 目录，`XDG_CONFIG_HOME`/`XDG_DATA_HOME` 保持真实 home 对应值。**网络不隔离**：沙箱共享宿主网络栈，coding agent 需要访问宿主上的 127.0.0.1 服务（dev server、DB、代理）来调试，Linux 若用 `--unshare-net` 会把 loopback 隔进独立 netns 破坏这一点，故不启用；外部网络也因此开放。受控网络（域名 allowlist）是独立的后续件，见 `doc/sandbox_default_mode_plan.md`。
- `host`：以第一个 workspace 为 cwd，完全继承用户环境变量（env 过滤不是安全边界——被批准的命令本就能读 `.env`，剥掉 `DATABASE_URL`/`*_TOKEN` 类开发配置只会静默弄坏真实工作流；代价是 `env` 之类命令可能把秘密带进 LLM 上下文，真正的防线仍是逐命令人工审批。需要收紧用 `--minimal-env` + `--env-allow`），使用命令 blocklist、rm 目标检查、资源限制、关闭子进程 stdin、stdout/stderr runtime 临时文件捕获、bounded timeout cleanup 和输出截断。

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

- CLI 目前产品化了普通 ReAct 输入和 planner 子图（`@planner` / `/plan`）；其他 graph 范式还没有产品化入口。
- resume 是 node-boundary；tool invocation journal 能恢复或标记 mid-tool crash 状态，但外部副作用仍不保证 exactly-once。
- rollback 只精确回滚 first-party filesystem `write_file` / `update_file` 的 workspace mutation；命令、网络、危险工具和第三方写入只能作为 unknown side effects 提醒用户。
- bash sandbox 依赖主机可用的 OS 沙箱后端（macOS Seatbelt / Linux bubblewrap），fail-closed；filesystem 等进程内工具不经过 OS 沙箱，靠 Python 路径校验限定 workspace。
- bash/shell 执行工具不做 workspace 路径守卫；host 模式无 OS 隔离，安全依赖人工审批、命令 blocklist、删除目标检查，以及不可信任务使用 sandbox 模式。
- Windows `shell` 只支持 host 模式；真实 Windows 环境需要额外 smoke test 覆盖 PowerShell/cmd 启动和超时清理。
