# GUI / WebUI 集成边界

本文记录 GUI、WebUI、IDE 插件等前端接入现有 app/core 的边界，不表示仓库已提供 HTTP 服务。
常规嵌入先看 [SDK 示例](sdk_examples.md)；需要底层控制时按以下入口阅读。

- [接入结构](#推荐接入结构)与 [AgentSession](#agentsession-使用约束)。
- [事件桥](#event-bridge)、[事件目录](#事件目录)与[交互桥](#interaction-bridge)。
- [命令查询](#slash-commands)与[边界测试](#应保留的边界测试)。
- 非 Python 宿主（如 TS 桌面应用）不直接嵌入 SDK，而是启动 Austere Host 进程，按 [Host 协议](host_protocol.md)经 stdio 驱动会话。
- 终端专属细则在 [TUI 契约](tui_contract.md)，运行时状态机在[开发参考](agent_reference.md)。

## 总体原则

- 非终端前端不应复用 `austere.app.repl.repl_v2()` 作为主循环；`repl.py` 是 terminal shell orchestration。
- 非终端前端应通过 `AgentSession` 驱动 graph turn。`austere.app.runners` 是低层执行层：只接收 `on_event` 回调输出原始事件流，不驱动 `RunEventSink` 生命周期，也不发射 turn 汇总事件（`TURN_FINISHED`）——直接调用 runner 的前端需要自行承担这些职责。
- 运行时事件通过 `RunEventSink` 输出。
- 用户决策通过 `UserInteractionPort` 输入，包括 tool approval、`ask_user_question` 和 plan review。
- 静态屏幕数据通过 `austere.app.views` 中的 view-model dataclass 获取（回放视图在 `austere.app.replay`）；前端自行渲染。
- 除 `austere/app/cli.py` 外，app 层不应依赖 `austere.tui`。

## 推荐接入结构

常规外部应用优先使用公共 `austere.Client(ClientConfig(...))`：`stream()` / `resume_stream()`
提供类型化异步事件流，`on_approval` / `on_question` 接入人工交互，`request_stop()` 负责停止，
`status()` 同步查询会话状态（见[状态查询](agent_reference.md#sdk-status)），不要从事件或日志文本推断。
SDK 已通过 `AgentSession` 管理回合和资源生命周期；用法见 [SDK 使用示例](sdk_examples.md)，
接口契约见 [SDK API](agent_reference.md#sdk-api)。每个 Client 一个活动会话，宿主自行管理用户隔离和 HTTP 生命周期。

SDK 不直接暴露下文的原始 Event：它投影白名单字段，处理文本重试重置，并在流上下文退出时
停止和等待当前回合。缓冲上限 1024 条／8 MiB，超限明确报错，只有工具实时输出例外：合并并截断，
用 `omitted_chars` 标出（见[事件契约与配置](agent_reference.md#事件契约与配置)）；流不是无限缓存或授权／脱敏代理。
交互回调可 await 前端响应，但不能阻塞 asyncio loop。外部通知与空闲唤醒由宿主拉取
（见[外部通知与唤醒](agent_reference.md#sdk-wake)）；跨进程审批和 HTTP 协议不属于当前公共 SDK 能力。

需要 SDK 之外的计划审阅、后台唤醒或底层 view 查询时，GUI / WebUI 可在自身适配层中实现三类对象：

- 会话驱动：管理 `AgentSession` 生命周期、后台 turn task、停止请求和 turn 状态。
- 事件桥：实现 `RunEventSink`，把同步 runtime event 写入队列，供 WebSocket、SSE、GUI event loop 或插件 host 消费。
- 交互桥：实现 `UserInteractionPort`，把审批、用户问题和 plan review 暂存为 pending interaction，并等待前端提交用户选择。

典型 Web 请求流：

```text
POST /messages
  -> 校验输入和附件
  -> SessionDriver.start_message(...)
  -> 返回 {run_id, turn_id}

Graph turn 在后台运行
  -> RunEventSink.on_event(event)
  -> 事件入队
  -> WebSocket/SSE client 消费事件队列

Tool approval / user question / plan review
  -> UserInteractionPort 创建 pending interaction
  -> 前端渲染该交互请求
  -> POST /interactions/{id}/answer
  -> graph 继续执行
```

HTTP handler 不应直接等待完整的 `AgentSession.submit_message()` 调用，除非该接口明确设计成长时间运行的 async 操作。普通请求/响应 API 应创建后台 turn，并立即返回标识符。

## `AgentSession` 使用约束

`AgentSession` 是 CLI、Web、GUI、SDK 和 headless 调用方共享的 command/query 边界。

- `submit_message()`、`submit_plan()`、`compact()` 和 `resume_current()` 是 async command；它们会运行完整 graph turn 后再返回。
- 每个 session 同一时间只允许一个回合；busy 包含 graph 结束后的事件与持久化收尾。
  替换 run 的拒绝条件和 stop 后的等待要求见 [AgentSession 边界](agent_reference.md#agent-session-protocol)。
- `request_stop()` 是停止当前 turn 的平台无关入口。前端应把取消按钮、Esc handler 或 HTTP cancel action 映射到这个方法。
- `accept_steer(text)` 是同步方法，在回合运行中把纯文本补充指示交给当前回合（返回 `accepted` / `closed` / `no_turn`，
  后两者应作为新消息发送）；每个回合方法返回后调用 `take_returned_steers()` 取回未送达的文本并还给用户。
  规则见 [steer](agent_reference.md#steer)；SDK 不提供。
- `messages_view()`、`stats_view()`、`runs_view()`、`checkpoints_view()`、`replay_view()` 等 query 方法是安全的 UI 数据边界；它们返回 app 层 view model，而不是终端 renderable。
- load 后先查询 `rollback_recovery()`；未完成时展示恢复信息，让用户选择 `retry_rollback()` 或
  `abandon_rollback()`。不要由前端自动选择。阶段、文件影响及受限操作见
  [回滚恢复](agent_reference.md#rollback-recovery)。

如果前端需要非阻塞命令提交，应在 `AgentSession` 外加一层小的 driver，而不是修改 `repl.py`。未来 driver 可以暴露类似方法：

- `start_message(...) -> turn_id`
- `start_plan(...) -> turn_id`
- `await_turn(turn_id)`
- `stop_turn(turn_id, reason)`
- `active_turn()`

这些属于前端 orchestration 关注点。core graph runner 不应感知 HTTP、WebSocket、GUI toolkit 或终端概念。

<a id="event-bridge"></a>
## 事件桥

`RunEventSink.on_event(event)` 目前按同步接口设计。WebSocket、SSE 和 GUI toolkit 通常需要 async 或绑定特定线程的投递方式，因此前端实现不应在 `on_event()` 中直接执行网络发送或 GUI 渲染。

推荐行为：

- `on_event()` 只做快速、非阻塞的入队。
- 独立 async task 消费队列，并把事件发送给 client。
- 明确 backpressure 策略：有界队列、丢弃策略、断连策略或持久化 event log。
- `reset_run_events()` 表示开始新的 turn stream。
- `flush_run_events()` 表示当前 turn 已发出的事件已经交给 bridge。
- 生命周期由 `AgentSession._run_turn` 驱动：`reset` → N × `on_event` → `flush`。turn 汇总事件 `TURN_FINISHED` 在正常结束（ok/stopped/canceled/error）的 turn 中是最后一个事件，但进程级中断（KeyboardInterrupt、外部取消）会跳过它——**关流信号必须用 `flush_run_events()`**，不要等 `TURN_FINISHED`。事件桥只需实现这三个方法，不需要自己判定 turn 边界。
- `TURN_FINISHED` 也**不等于会话进入空闲**：后台完成（子代理 / bash 任务）已排队待通知时，下一个 wake turn 会紧接着开始。前端如果要渲染「本轮结束 / 轮到用户」这类标记，先问 `AgentSession.has_pending_background_wake()`——终端适配器就是这么做的（`TerminalAdapter._wake_turn_imminent`），否则标记会宣布一个不存在的停顿。这是**只有 live 能做的判断**：持久化的事件流里，「唤醒取代了停顿」与「空闲一段时间后才等到完成」同构（都是 `TURN_FINISHED` 紧跟一个 `*_TASK_NOTIFIED`），据此推断必然误删真实标记，所以回放一侧保守保留——`ReplayView` 与 live 在这一处不逐像素一致是有意的。`print_turn_finished` 的后台从句不在此列：它读事件自身记下的 `background_explorations` / `background_commands`，live 与回放打出同一句（旧记录缺字段按 0，不打从句）。

事件桥可以 fan out 到多个 client，但必须为同一 session 保持每个 turn 内的事件顺序。

## 事件目录

事件类型定义在 `austere/core/runtime/event.py` 的 `EventKind`，下表是全量清单。`Event` 本身是
`{run_id, step_id, node_id, kind, payload, ts}`：`step_id` 非空即 step scope（由 `GraphEngine._run_node`
的 emit 闭包构造），空串即 run scope。

持久化分三档，前端据此决定「实时渲染」与「回放渲染」能拿到什么：

- **live-only**——`text_delta`、`thinking_delta`、`tool_output_delta`、`subagent_progress`
  绝不写入快照（`core/persistence/codec.py` 的 `_LIVE_ONLY_EVENT_KINDS`），回放侧要么从 history
  合成（正文），要么就没有。
- **durable**——`core/persistence/event_policy.py` 的 `_DURABLE_EVENT_KINDS` 白名单，默认 SQLite
  run store 只落这一组，`--resume` 与回放能原样拿回。
- **进程内**——其余事件进快照结构，但默认 store 保存时被白名单过滤，重载后不可见；只有当前进程的
  `RunEventSink` 看得到。

### 流式

| 事件 | payload 关键字段 | 持久化 | 前端 |
| --- | --- | --- | --- |
| `text_delta` | `text` | live-only（回放从 history 合成） | 必需：正文增量 |
| `thinking_delta` | `text` | live-only | 必需：推理增量 |
| `llm_retrying` | `attempt`、`max_retries`、`next_attempt`、`delay_seconds`、`error_type`、`phase`（`stream_setup_or_pre_delta` \| `mid_stream_after_delta`） | durable | 必需：重试状态；**`phase=="mid_stream_after_delta"` 是回放去重边界**，作废的 delta 必须丢弃（见 `views._drop_discarded_stream_deltas`） |
| `llm_stream_interrupted` | `partial`、`reason`、`message` | 进程内 | 可选：中断提示 |

`summarize_node` 的合规重试也发 `llm_retrying`，但 payload 只有 `reason`——消费方按 `phase` 判断即可。

### 工具生命周期

`tool_call_*` 是 tool node 层（含参数与脱敏后的 `display_arguments`），`tool_invocation_*` 是 provider
调用层（含 `invocation_id`，服务 journal 与崩溃恢复）。审批交互本身不走事件，走 `UserInteractionPort`。

| 事件 | payload 关键字段 | 持久化 | 前端 |
| --- | --- | --- | --- |
| `tool_call_started` | `name`、`arguments`、`display_arguments` | 进程内（回放可从 history/journal 合成） | 必需：工具块开头 |
| `tool_call_completed` | `name`、`tool_call_id`、`invocation_id`、`status`、`text`、`duration_ms`（provider 执行耗时，含启动与收尾，不含审批等待；旧事件可缺省），可选 `output`、`filesystem_effect`、`termination`、`provider_metadata`、`display_diff`、`display_metadata` | 进程内（同上） | 必需：工具块结局；`display_*` 是 UI-only 通道 |
| `tool_denied` | 同上（`status=="denied"`） | 进程内 | 必需 |
| `tool_output_delta` | `name`、`invocation_id`、`stream`（stdout/stderr/combined）、`text`、`sequence`；单条超过 256K 字符时只保留末尾（尽量从行首开始），并带 `omitted_chars`、`omitted_lines`（被丢弃部分的字符数和换行数） | live-only | 必需：长任务实时输出；有省略时应提示已省略的行数 |
| `policy_decided` | `decision`、`reason`、`rule`、`auto_approved`、`approval_mode`、`pending_safety_review` | 进程内 | 建议：审批面板 |
| `safety_reviewed` | `tool_call_id`、`invocation_id`、`command`、`verdict`、`reason`、`categories`、`model`、`unavailable`、`truncated` | durable | 建议：仅 `auto_edits` 模式产生。结论只存在于本事件，回放按 `invocation_id` 把它挂回被审查的调用（`app/replay.py` 的语义回放紧跟合成的 `tool_call_started`），调用头行的 `· dangerous` 等记录才能在 resume 后保留；旧记录缺身份字段 |
| `approval_required` | `name`、`arguments`、`reason`、`rule` | 进程内 | 可忽略：审批走交互桥，TUI 不渲染它 |
| `tool_invocation_started` / `_completed` / `_failed` | `tool_call_id`、`invocation_id`、`status`、`error`、`exit_code`、`duration_ms` | 进程内 | 可忽略：审计用，TUI 不消费 |
| `tool_invocation_unknown` | `name`、`tool_call_id`、`invocation_id`、`arguments`、`risk`、`reason` | durable | 必需：崩溃后 journal 中已 started 未完成的调用，必须让用户看见；旧记录可缺身份字段 |

<a id="tool-replay-identity"></a>
### 工具回放身份

历史回放与事件回放共用 journal 索引。优先使用 `invocation_id`；显式 ID 无匹配或与已有
run/step/node/call 信息冲突时，不再降级猜测。旧记录没有 invocation ID 时，按以下顺序兼容：

1. 有 step 和 call ID：按 `(step_id, tool_call_id)` 查找。
2. 只有 call ID：仅在已知作用域内存在唯一匹配时关联。
3. 没有调用 ID：使用工具名及已有参数等信息，也必须只有一个匹配。

有歧义的旧事件保留显示，journal 仍补齐未确认覆盖的调用；不能为避免重复展示而省略审计记录。
不同 step 可以复用 call ID，不能仅凭相同 call ID 去重。unknown、denied/canceled、completed/failed
还按终态兼容性判断是否覆盖，不能用 unknown 事件压掉另一项 completed 结果。
恢复产生的新 unknown 事件携 invocation ID；旧记录缺失的字段不伪造。

### 节点与图

| 事件 | payload | 持久化 | 前端 |
| --- | --- | --- | --- |
| `node_started` | `{}` | 进程内 | 可选：分段刷新 |
| `node_completed` | `stop`、`duration_ms`、`context_build_ms` | 进程内 | 可选 |
| `node_failed` | `error`、`duration_ms`、`context_build_ms` | durable | 必需：错误展示 |
| `phase_transition` | `target`（llm/compact）、`reason`、`overflow_tokens` | durable | 可选：摘要压缩路由可观测性 |
| `run_paused` | `{}` | durable | 可选：等待用户输入 |
| `run_completed` | `{}` | durable | 可选：图跑完 |

### turn 与后台通知

| 事件 | payload | 持久化 | 前端 |
| --- | --- | --- | --- |
| `turn_finished` | `duration_ms`、`outcome`（`ok` \| `stopped` \| `canceled` \| `error`）、`background_explorations`、`background_commands`（turn 结束时仍在运行的后台子代理／命令数，旧记录缺省） | durable | 必需：见上文 turn 边界与 `has_pending_background_wake()` 的约束 |
| `user_steered` | `steer_id`、`text` | durable | 支持 steer 时必需：steer 已写入 history，live 渲染为带 steer 标签的用户消息并移除对应待处理项；run scope。回放从 history 中带 `steer` 标记的消息渲染（`ReplayUserPrompt.steer`），`build_replay_view` 不输出本事件 |
| `background_task_notified` | `tasks: [{task_id, command, explanation, exit_code}]` | durable | 必需：后台 bash 完成气泡；run scope 与工具批次 step scope 都会出现 |
| `subagent_task_notified` | `tasks: [{task_id, status, uri, task, summary, cost, summary_truncated?, answer_persisted?}]` | durable | 必需：子代理完成块；`uri` 指向只读的 `austere://subagent/<task-id>.md`。TUI 头行显示任务标签、调用数、耗时，所有状态另起 `⎿` 行，异常原因接在状态之后；`cost.failure_reason` 为可选字段，旧记录回退摘要首个非空行。摘要、URI 和计量仍保留在事件中；新增可选布尔字段说明摘要是否截断、答案是否成功保存，旧记录缺字段时完整性未知。Ctrl+O 通过事件的父运行 ID 读取答案，不能使用 `cost.run_id` |
| `background_task_killed` | `tasks: [{kind, task_id, label, explanation, uri, exit_code, settling?}]` | durable | 必需：用户主动 kill 的气泡（`kind` 为 `shell` \| `subagent`）；scope 同上 |
| `subagent_progress` | `task_id`、`phase`（spawned/tool_call/denied/node_failed/killing/finished/killed）、`action` | live-only，且**绝不进 `run.events`** | 可选：后台子代理实时面板；无 listener 时直接丢弃 |

三个 `*_notified` / `*_killed` 事件共享同一套 scope 约定：`begin_turn` /
`begin_wake_turn` 通道是 run scope（`step_id==""`），工具批次通道经 engine 的
emit 闭包是 step scope——消费方两种都要认。`explanation` 是 UI-only 的人类可读
说明（缺失时回落到 `command` / `label`）。`background_task_killed` 的
`exit_code` 在 kill 的确认宽限内未观测到退出时是 `null`，**不得当作真实退出
码**。`settling` 为真表示子代理在等待窗口内尚未确认结束（任务仍在运行）；
旧记录缺该字段时按已结束处理。

### 会话提醒

| 事件 | payload | 持久化 | 前端 |
| --- | --- | --- | --- |
| `reminder_due` | `reminders: [{id, message, notifications_delivered, max_notifications, scheduled_due_at, delivered_at, is_final}]` | durable | 展示实际投递时间、次数与最后一次标记；消息按数据原样渲染 |
| `reminder_invalidated` | `reminders: [{id, message, notifications_delivered, max_notifications, reason}]` | durable | 说明旧计时器失效且不会再通知；不自动重建 |

发射形状由 `app/runtime/scheduled_reminders.py::_build_notice` 构造，经已有提醒投递路径发射，
也可能是 run 或工具 step scope。时间是带本地 UTC 偏移的 ISO 8601；scheduled_due_at 为原定时间，
delivered_at 为进入模型历史的时间，不是模型完成后续工作的时间。失效事件没有 due 专属字段。
旧 due 记录可能缺时间/is_final；不能补造时间，仅在次数有效时回退推断最后一次。
这些事件供展示与回放，不表示恢复了 timer；完整生命周期见
[会话提醒契约](agent_reference.md#session-reminders)。

### 非流式回退

| 事件 | payload | 持久化 | 前端 |
| --- | --- | --- | --- |
| `content` | `text` | 进程内 | 可忽略：非流式路径的完整输出；与 `text_delta` 重复渲染会出双份，TUI 有意不处理 |

<a id="interaction-bridge"></a>
## 交互桥

`UserInteractionPort` 是 runtime 请求用户决策的唯一平台无关入口。

- `request_tool_approval(invocation)` 询问某个 tool invocation 是否可以执行。plan review 也走这里：无参 `exit_plan_mode` 的待审阅 Markdown 计划来自 `invocation.preview.content`（provider 的 preview hook 读取当前会话 `plan["file"]` 指针指向的计划文件），approve 放行、deny 携 `feedback` 打回修订；不要从 `arguments` 读取计划正文。
- `request_user_questions(invocation)` 处理 `ask_user_question` 工具 payload。

批准后的 `exit_plan_mode` 结果还会在 completed event 和 replay payload 的 `display_metadata["plan_document"]` 中携带计划正文。该字段是持久化但不进入 LLM 投影的 UI-only 展示通道：人工审批路径已经在审阅面板展示过正文，前端应避免在结果阶段重复展开；`auto` 审批路径不会出现面板，前端必须从该字段渲染获批计划，确保用户和恢复后的 replay 都能看到实际批准的内容。

`enter_plan_mode` 在已激活状态下重复调用仍成功，但不更换任务或计划文件。
其 completed event 和 replay payload 带
`display_metadata["plan_entry"] = "already_active"`，前端应显示“已经处于计划模式，
继续当前计划”，不要把本次 `arguments.task` 展示为新计划。首次进入的展示保持不变。

Web/GUI 交互桥应当：

- 创建稳定的 interaction id；
- 保存 request payload 和预期 result type；
- 向前端发布 pending-interaction event；
- 等待前端提交有效 answer 或 cancellation；
- 向 graph 返回对应的 domain result object。

Tool approval 和用户问题是不同协议。plan review 是 `exit_plan_mode` 的 tool approval（前端应为该工具渲染专用审阅面板与 revise/feedback 选项），不要让 approval auto-mode 绕过 `RiskLevel.USER_INPUT` question。

无法询问用户的 headless 调用方应使用 `DenyUserInteractionPort` 或等价的 fail-safe 实现；若无人值守的 run 有自己的预算兜底、且希望在一次拒绝后继续存活（如 explore 子 run），用 `DenyContinueUserInteractionPort`（拒绝以 observation 回流，图不终结）。

<a id="slash-commands"></a>
## 命令查询

命令名、帮助与参数解析在 `app/commands.py`；`repl.py` 拥有终端命令分发和终端展示。GUI / WebUI 不应调用 `repl_v2()` 或实现 `ReplUI`，除非它明确要模拟终端 REPL。

确要实现 `ReplUI` 时注意：主输入通道是 `read_submission()`，返回 `PromptSubmission`（文本 + 绑定到该条输入的粘贴附件，见 `austere/app/attachments.py`）；没有附件通道的实现可直接用 `PromptSubmission(text=await self.read_prompt(...))` 委托。`read_prompt()` 仍是带 label 的一次性子输入（feedback / clarify）协议。
REPL 自己的提示以 `print_notice(NoticeView)` 交出（code + 参数，见 `austere/app/notices.py`），实现方按 code 自备文案；
`print_exit_hint` 与 `restore_steers` 是必需成员，循环不再为缺失实现提供英文兜底。回合失败已由 `node_failed`
事件展示时，REPL 只补下一步提示，不重复错误（[D56](tui_contract.md#附录裁决表)）。
附件失败后是否消费前端待发附件，应根据用户消息是否实际进入历史判断：在提交前后比较
`AgentSession.landed_user_input_count`，不要比较历史条数（开回合时会先补写上一回合未完成工具调用的
取消记录，用户消息仍可能随后读取附件失败）；批次提交范围见
[用户附件批次](agent_reference.md#attachment-ingestion)。

初期 Web/GUI 工作应优先使用明确的前端动作，而不是解析终端命令：

- "clear conversation" -> `AgentSession.clear_conversation()`
- "save run" -> `AgentSession.save_run()`
- "resume run" -> `AgentSession.load_run()`，必要时再调用 `resume_current()`
- "inspect/retry/abandon rollback" -> `rollback_recovery()` / `retry_rollback()` / `abandon_rollback()`
- "show messages/stats/tools/runs" -> 对应 view 方法
- "start planner" -> `AgentSession.submit_plan()`

如果后续多个前端都需要 slash-command 兼容，在 `app/commands.py` 的命令表与解析之上补平台无关的 command dispatcher，让它返回结构化 command result 和 view model。不要让 Web/GUI 依赖终端打印方法。

## TerminalAdapter

`TerminalAdapter` 在一个具体类中同时实现 `RunEventSink`、`UserInteractionPort`、REPL input 与终端状态。这是可接受的，因为它是终端前端实现，不是平台边界。渲染本身已不在它里面——块与屏在 `blocks/` / `screens/` / `tools/`，live region 在 `live/`，控件在 `controls/`，审批面板在 `approval.py`；`adapter.py` 只剩协议实现与 turn 生命周期编排（见 `doc/tui_contract.md`）。

未来 GUI / WebUI 实现应实现自己的小 adapter，而不是 subclass 或 import `TerminalAdapter`。

不要仅为了理论上的复用拆分 `TerminalAdapter`。只有当终端维护变困难，或已经有具体第二实现可以共享提取出的代码且不会把 TUI 依赖带入 app/core 时，再拆分。

## 应保留的边界测试

以下约束由 `tests/integration/test_layer_boundaries.py` 覆盖，新增前端能力时不要绕开：

- `austere.app.runners` 不 import `austere.tui` 模块。
- `austere.app.session`、`austere.app.events`、`austere.app.interactions`、`austere.app.views`、`austere.app.replay` 和 `austere.app.frontend` 不 import `austere.tui` 模块（子进程验证传递依赖，本进程 `sys.modules` 会被别的测试污染）。
- fake 非终端 `RunEventSink` 和 `UserInteractionPort` 可以 headless 跑完整 turn。
- 顶层 `import austere` 不加载 TUI 模块。
- 各顶层包的 import 只能沿[分层](v2_architecture.md#layers)规定的方向（语法树扫描，含函数内延迟导入）。
  TUI 只 import `austere.app`，需要的 core 名称先加入 `austere.app.frontend` 再使用。
- app 内部的结构约束（服务不引用门面、不访问他人私有属性、RunState 只经归属函数修改、只导入 core 包入口声明的名称），
  见[app 内部结构](v2_architecture.md#app-internals)。

TUI 消费 app 层数据仍应通过 typed event 与 view model，不直接读取 live runtime、history、
provider 或持久化对象。这条由代码评审维护；不再扫描源码 token，也不维护被扫模块名单。
上述 import 方向与 headless 执行测试不等价于对所有 TUI 数据访问路径的静态约束。

## 暂不做

- 命令名、帮助与参数解析已集中在 `app/commands.py`；在另一个前端实际需要共享交互流程前，不重写 `repl.py` 的命令处理流程。
- 除非有明确需求，不把 `RunEventSink` 改成 async；同步 enqueue 边界更简单，也适用于终端、Web、GUI 和测试。
- 不把 HTTP/WebSocket 概念引入 `austere.core`。
- 不让 SDK 依赖 Web/GUI session driver。

## 网页问答结果

`web_fetch` 的工具参数为 `query`、`url`，同步执行；沿用工具开始、审批、结束和取消事件，不新增后台通知。
模型可见的 `result.text` 只包含阅读答案和最终来源 URL，实际提取或阅读限制才追加说明。
不附 Evidence、内部行号、资源保存通知或成功诊断报告。
完成事件及回放中的 `display_metadata.web_fetch` 保留 query、最终 URL、抓取时间、cache_hit、source_uri、
answer_uri、partial、limitation、model、calls、usage、duration_ms；答案不再在 metadata 中重复保存。
头行显示来源域名、耗时，缓存命中加简短标记；阅读模型及 token 数留在 metadata 中。
成功、部分读取、失败和超时均在独立的 `⎿` 行显示状态，头行不重复状态；
实际限制或错误原因接在状态之后，额外保存失败另起说明行，各自保留短预览。
抓取阶段异常另带 `display_metadata.web_fetch_error`（`url`、`duration_ms`、`reason`），
不使用会触发答案持久化的 `web_fetch` 字段；原始模型文本和错误状态不变。
时间戳、完整 URL 和资源入口保留在记录中，不默认展示。
`calls` 是包含重试的实际请求次数，usage 只累计 provider 已报告的用量；不将其作为主会话上下文校准依据。
旧记录没有这一 metadata 时保留原 Markdown 抓取结果展示。
