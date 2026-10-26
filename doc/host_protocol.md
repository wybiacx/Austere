<a id="host-protocol"></a>
# Austere Host 协议

Austere Host 是一个无终端的 Python 进程，通过 stdio 用 JSON-RPC 2.0 把一个 SDK 会话开放给任何语言的宿主应用。
本文是 Host 协议契约的唯一归属文档。Host 只是 SDK 之上的适配层，回合、交互、后台任务、模型切换和回滚的语义以
[SDK 契约](agent_reference.md#sdk-api)为准，本文只写协议层的形状、映射和附加规则。需求与取舍的来历见
[Host 提案](notes/implemented/2026-10-08-austere_host_requirements.md)（历史记录，不作为当前依据）。

- 代码：`austere/host/`，只依赖公共 SDK `austere.api`（边界测试 `tests/integration/test_layer_boundaries.py`）。
- 协议定义：`austere/host/protocol.py` 是唯一来源；TS 类型 `austere/host/protocol.ts` 由它生成，见 [TS 类型](#host-typescript)。
- 接入示例：[doc/host_example.ts](host_example.ts)。

<a id="host-transport"></a>
## 启动与传输

- 启动：`austere-host` 或 `python -m austere.host`，可选 `--log-level DEBUG|INFO|WARNING|ERROR`（默认 WARNING），
  以及输出积压的三个阈值 `--output-soft-limit-kib`（默认 16384）、`--output-hard-limit-kib`（默认 65536）、
  `--output-tail-kib`（默认 64），含义见[背压与可靠性](#host-backpressure)；必须满足 0 < 尾部 < 软阈值 < 硬上限。
  一个进程只承载一个会话；多会话由宿主启动多个进程。
- stdout 只承载协议数据：启动时 Host 复制一份 fd 1 专供协议使用，再把 fd 1 指向 stderr，因此库代码的 `print`
  和继承 fd 1 的子进程输出都会落到 stderr。日志也写 stderr。
- 分帧：每行一个 UTF-8 JSON 对象（NDJSON），空行忽略。单条消息上限 32 MiB（`MAX_MESSAGE_BYTES`），
  超限时这一行被丢弃，并返回 `id: null` 的 `message_too_large` 错误。
- 不支持 batch。前端发来的每条消息都必须是带 `id` 的请求；不带 id 的 notification 返回 `invalid_request`。
- 退出码：0 表示正常关闭；1 表示关闭时保存或释放资源失败；2 表示命令行参数错误。

<a id="host-envelope"></a>
## 消息、版本与能力

| 方向 | 形状 |
|---|---|
| 请求（前端 → Host） | `{"jsonrpc": "2.0", "id": <string\|integer>, "method": "...", "params": {...}}` |
| 成功响应 | `{"jsonrpc": "2.0", "id": ..., "result": {...}}` |
| 错误响应 | `{"jsonrpc": "2.0", "id": ... \| null, "error": {"code": <int>, "message": "...", "data": {"reason": "...", ...}}}` |
| 事件（Host → 前端） | `{"jsonrpc": "2.0", "method": "<事件名>", "params": {...}}` |

- 进程启动后先发出 `host.ready {protocol_version, host_version, capabilities}`。`capabilities` 列出已实现的
  `methods`、`events`、`interaction_kinds`、`attachment_sources` 与 `features`（`auto_wake`、`rollback_recovery`、
  `host_tools`）。
- 当前协议版本为 `1`。新增方法、事件或可选字段不提升版本：前端应忽略未知事件和未知字段；Host 对请求严格校验，
  未知参数字段返回 `invalid_params`。`session.open` 可以带 `protocol_version`，与 Host 不一致时返回
  `unsupported_protocol_version`（`data.supported` 列出支持的版本）。
- 每个请求在各自的任务中处理，响应用 `id` 关联，响应顺序不保证与请求顺序一致。

<a id="host-errors"></a>
## 错误

前端以 `error.data.reason` 为准，`code` 与之一一对应。错误不包含凭据。

| reason | code | 含义 |
|---|---|---|
| `parse_error` | -32700 | 不是合法 JSON |
| `invalid_request` | -32600 | 信封不合法：batch、缺 id、id 类型错误、`jsonrpc` 不是 "2.0"、多余的信封字段 |
| `method_not_found` | -32601 | 未知方法 |
| `invalid_params` | -32602 | 参数形状不合法（`data.errors` 逐条列出），或交互回答不合法 |
| `internal_error` | -32603 | Host 自身缺陷；消息含异常类型 |
| `busy` | -32000 | 会话忙碌，`data.busy_with` 为占用者（`turn`、`wake` 或某个方法名） |
| `session_not_open` | -32001 | 尚未 `session.open` |
| `session_already_open` | -32002 | 本进程已打开过会话 |
| `session_mismatch` | -32003 | `session_id` 与本进程的会话不符 |
| `session_closing` | -32004 | 会话正在关闭，或请求因进程退出被取消 |
| `state_error` | -32005 | SDK 的 `AustereStateError`（如没有可续跑的工作） |
| `recovery_required` | -32006 | 有未完成回滚，先处理[回滚恢复](#host-recovery) |
| `configuration_error` | -32007 | SDK 的 `AustereConfigurationError`，或 Host 的配置检查（`home` 为空、`settings_file` 不存在） |
| `run_not_found` | -32008 | 指定的 run 不存在 |
| `persistence_error` | -32009 | 保存、加载或回滚恢复失败 |
| `execution_error` | -32010 | SDK 的 `AustereExecutionError`，`data.code` 为 SDK 错误码（如 `background_kill_failed`） |
| `interaction_not_found` | -32011 | 没有这个待处理交互 |
| `interaction_resolved` | -32012 | 交互已经结束，`data.outcome` 为 `answered` 或 `canceled` |
| `unsupported_protocol_version` | -32013 | 协议版本不受支持 |
| `message_too_large` | -32014 | 单行超过上限，`data.limit` 为上限字节数 |

回合内部的失败不走错误响应，而是体现在 `turn.finished` 的结果中（`status: "error"` 与 `error`）。

<a id="host-lifecycle"></a>
## 会话与生命周期

- `session.open {session_id, config, run_id?, auto_wake?, protocol_version?, host_tools?}`：`session_id` 由宿主分配，
  之后每个请求都必须带同一个值。`config` 对应 `ClientConfig`，但不包含 `read_settings`，且 `home` 必填，
  因此 Host 不会读写用户的 `~/.austere`。给出 `settings_file` 时，Host 以 `read_settings=True` 读取应用自己的
  设置文件（文件不存在时报 `configuration_error`）；不给时为 `read_settings=False`。`tool_selection` 写成
  `{allow_names?, deny_names?, allow_risks?, deny_risks?}`。给出 `run_id` 时加载该 run。
  `mcp_config` 指向的 MCP 服务的时限与调用失败语义见 [超时与调用失败](../config/README.md#mcp-timeouts)。
  `host_tools` 声明宿主自己实现的工具，见[宿主工具](#host-tools)。
  结果为 `{state, session, recovery}`：`session` 是加载的 run 的 `SessionInfo`（未给 run_id 时为 null），
  `recovery` 是当前 run 最近的回滚记录。打开失败时 Host 清理 Client，保持未打开状态，可以重试。
- `session.get_state` 任何时候都可调用，返回 `ClientStatus` 的全部字段，另加 `session_id`、
  `interaction_id`、`auto_wake`、`auto_wake_suspended`，以及 `output_backlog_bytes`（尚未写出的输出字节数）和
  `output_mode`（`normal` / `trimming` / `resync`，见[背压与可靠性](#host-backpressure)）。计划审阅时 `interaction`
  为 `plan_review`；宿主工具执行期间为 `host_tool`，`interaction_tool_call_id` 是该调用的 `tool_call_id`。
- `session.close`：停止当前回合（待处理交互以 `canceled` 结束，`turn.finished` 照常发出），停止自动唤醒，等待进行中的
  命令，本进程有改动时显式保存，然后关闭 Client，返回 `{saved, save_error, close_error}` 后退出。`saved` 为真表示
  没有未保存的改动；保存或关闭失败时如实报告，退出码为 1。关闭开始后，除 `session.get_state` 和 `session.close`
  外的请求返回 `session_closing`。
- stdin 关闭或 stdout 写入失败时，按同样的流程收尾后退出，不发送响应。
- 不做事件补发或订阅游标。重开会话时启动新进程，用 `run_id` 打开，再用 `session.history` 读取历史快照。
  进程退出后，排队中的通知和待处理交互全部失效。
- 存档命令 `session.history`、`session.load_run {run_id}`、`session.new_run {discard_unsaved?}`、`session.save_run`
  只在空闲时受理，语义同 SDK；后三者返回 `{session, recovery}`。

<a id="host-methods"></a>
## 命令

“回合中”一列为“否”的命令只在空闲时受理：Host 用一个槽位串行化回合和这类命令，槽位被占用时返回 `busy`，不排队。

| 方法 | 参数（均含 `session_id`） | 结果 | 回合中 |
|---|---|---|---|
| `session.open` | 见上文 | `{state, session, recovery}` | — |
| `session.close` | — | `{saved, save_error, close_error}` | 是 |
| `session.get_state` | — | 会话状态 | 是 |
| `session.history` | — | `{run_id, messages, artifacts, usage}`，工具调用在 `messages[].tool_calls`，见[历史中的工具调用](#host-history-tools) | 否 |
| `session.load_run` / `new_run` / `save_run` | `run_id` / `discard_unsaved?` / — | `{session, recovery}` | 否 |
| `session.notify` | `source`、`text` | `{}` | 是 |
| `turn.start` | `text`、`plan?`、`context?`、`attachments?`、`timeout?` | `{turn_id, run_id, trigger}` | 否 |
| `turn.resume` | `timeout?` | `{turn_id, run_id, trigger}` | 否 |
| `turn.stop` | — | `{requested}` | 是 |
| `turn.steer` | `text` | `{status, steer_id}` | 是 |
| `interaction.respond` | `interaction_id`、`response` | `{}` | 是 |
| `task.list` | — | `{tasks}` | 是 |
| `task.kill` | `kind`、`task_id` | `{status, message}` | 是 |
| `plan.exit` | — | `{exited}` | 否 |
| `model.list` | — | `{models}` | 是 |
| `model.reasoning_options` | `provider`、`model` | `ReasoningOptions` | 是 |
| `model.set` | `provider`、`model`、`reasoning?` | `ModelSwitchResult` | 否 |
| `recovery.get` | — | `{recovery}` | 否 |
| `recovery.retry` | `force?` | `{recovery}` | 否 |
| `recovery.abandon` | — | `{recovery}` | 否 |

- `turn.start` 先返回受理结果，进度通过事件交付；受理响应保证先于该回合的第一个事件写出。`plan: true` 发起计划回合
  （任务不能为空）。`context` 项为 `{label, content, ref?}`，即 SDK 的[宿主上下文](agent_reference.md#host-context)。
- 附件有两种形式：`{path, kind?, mime_type?}`，路径由 SDK 在回合内读取，读取失败时回合以错误结束；以及
  `{data_base64, mime_type, name?}`，只允许图片，Host 严格解码，base64 不合法或类型不是 `image/*` 时返回 `invalid_params`。
  SDK 目前只支持图片附件。
- `turn.resume` 续跑可续跑的 run，语义同 `resume_stream()`。
- `model.set` 被拒绝时返回结果（`status: "rejected"` 及 `code`），不是错误；拒绝码见[模型切换](agent_reference.md#sdk-model-switching)。
- `task.kill` 的结果语义见[后台任务](agent_reference.md#sdk-background-tasks)。

<a id="host-events"></a>
## 事件

回合事件都带 `session_id`、`run_id`、`turn_id`、`sequence`、`ts`；载荷字段与 SDK 事件同名同义，见
[事件契约](agent_reference.md#事件契约与配置)。

| 协议事件 | 来源 | 说明 |
|---|---|---|
| `host.ready` | Host | 启动后的第一条消息 |
| `turn.started` | `turn_started` | `trigger` 为 `message` / `plan` / `resume` / `wake` |
| `text.delta` / `text.reset` | `text_delta` / `text_reset` | reset 撤销同一 message 的失败尝试；`text.delta.omitted_chars` 是积压截断时该 message 在 `text` 之前被丢弃的字符数，平时为 0 |
| `message.completed` | `message_completed` | 替换值，不再追加 |
| `tool.started` / `tool.output` / `tool.completed` | 对应工具事件 | 按 `tool_call_id` + `step_id` 关联；`tool.output.omitted_chars` 是该流在 `text` 之前被丢弃的字符数，包括 SDK 的截断（见[事件契约与配置](agent_reference.md#事件契约与配置)）和 Host 的积压截断 |
| `turn.retrying` | `retrying` | |
| `steer.delivered` | `user_steered` | steer 已写入 history |
| `task.started` / `task.finished` | 后台任务事件 | 只在活动回合中出现，任务状态以 `task.list` 为准 |
| `steer.returned` | `TurnResult.returned_steers` | `{turn_id, texts}`，只在非空时、在 `turn.finished` 之前发出 |
| `turn.finished` | `turn_finished` | `result` 为 `TurnResult`，不含 `returned_steers` |
| `interaction.requested` / `interaction.resolved` | Host | 见[交互](#host-interactions) |
| `session.error` | Host | 回合之外的错误，`reason` 见下文 |
| `session.resync_required` | Host | `{dropped_events, dropped_bytes, turn_ids}`：积压期间丢弃过进度事件，见[背压与可靠性](#host-backpressure) |

- 顺序：同一回合的事件按 SDK 顺序写出；`steer.returned` 先于 `turn.finished`。`interaction.requested` 与流事件
  之间不保证先后（交互回调与事件流是两个任务），前端用 `tool_call_id` + `step_id` 关联。
- `sequence` 在每个回合内递增，不是持久回放游标。排队时相邻的 `text.delta`（同一 message 和 attempt）或
  `tool.output`（同一工具调用和 stream）会合并成一条，合并后的事件带最后一条的 `sequence` 和 `ts`，所以 `sequence`
  可能不连续。正常模式下合并不丢文本；自带 `omitted_chars` 的增量不并入前一条。
- `session.error` 的 `reason`：`auto_wake_suspended`（唤醒回合失败，自动唤醒已暂停）、`internal_error`（事件泵故障）。

<a id="host-history-tools"></a>
### 历史中的工具调用

`Message.tool_calls` 是 assistant 消息声明的调用，按调用顺序排列，元素是与 `tool.completed.tool_call` 相同的
`ToolCall`；user 消息上恒为空列表。`session.history`、`turn.finished.result.messages` 和 `message.completed.message`
都按同一规则填充，`message.completed` 时调用还没有执行，`status` 为空字符串。配对、可见范围和旧存档行为见
[SDK 历史中的工具调用](agent_reference.md#sdk-history-tool-calls)。

- 还原视图：按 `messages` 的顺序，先显示消息正文（只调用工具的消息 `content` 为空），再显示它的 `tool_calls`，然后显示下一条消息。
- 与实时事件对应：消息 `id` 等于 `text.delta` / `message.completed` 的 `message_id`；调用的 `(step_id, id)` 等于
  `tool.*` 的 `(step_id, tool_call_id)`，`invocation_id` 与 `tool.completed.tool_call.invocation_id` 相同。调用 ID 可以跨批复用，单看 `id` 不唯一。
- `ToolCall` 新增的字段：`step_id`（处理该调用的工具步骤，尚未处理时为空），`result_truncated` 和 `result_omitted_chars`，后两者
  表示 `result_text` 是否被工具层截断以及省略了多少字符。history 不另做截断，`result_text` 与实时的 `tool.completed` 逐字相同。
- 有的调用没有实时 `tool.started` / `tool.completed`，但会出现在 history 和 `TurnResult.tool_calls` 里：同一批中，
  前一个调用被拒绝、停止或要求停批后，后面还没开始的调用会被跳过或取消（`status: "denied"`，`termination.kind` 为
  `skipped_after_denial` 或 `canceled`）；开新回合时，挂起的调用也会被取消，这类调用的 `step_id` 为空。
- 这些都是新增字段，按[版本规则](#host-envelope)协议版本仍为 `1`。history 返回整段会话，工具输出很多的长会话可能逼近
  32 MiB 的单行上限。

<a id="host-interactions"></a>
## 交互

审批、问答、计划审阅和宿主工具调用都由 Host 生成 `interaction_id`，发出 `interaction.requested`，然后等待
`interaction.respond`（只有宿主工具可以声明超时）；等待期间照常处理其他命令。请求绑定会话、回合（`turn_id`）、
`tool_call_id` 和 `step_id`。

| kind | `request` | `response` |
|---|---|---|
| `approval` | `{tool_name, arguments, risk, execution_sandboxed, preview}` | `{action: "approve" \| "deny" \| "cancel", feedback?}` |
| `plan_review` | `{plan, path}`（计划全文与计划文件路径） | `{action: "approve" \| "revise" \| "reject", feedback?}` |
| `question` | `{questions: [{id, text, choices: [{id, label}], multiple, why}]}` | `{answers?: {<question id>: {selected?, custom?}}, canceled?, feedback?}` |
| `host_tool` | `{tool_name, arguments}` | `{status: "ok" \| "error", text, data?, error?}` |

- `plan_review` 来自工具名为 `exit_plan_mode` 的审批。`approve` 退出计划模式并在同一回合执行；`revise` 必须带非空
  `feedback`，同一回合继续修改并再次提交；`reject` 按普通拒绝结束回合。语义见[计划审阅](agent_reference.md#sdk-plan-review)。
- 审批与问答的结束语义见[审批与问答](agent_reference.md#审批与问答)。问答回答在送达 SDK 之前按 SDK 的规则校验：
  `answers` 必须恰好覆盖全部问题 id；选项 id 必须存在且不重复；单选只能选一项或给一个自定义回答；每题至少一项。
  `canceled: true` 或空 `answers` 表示不回答，回合以 `question_unanswered` 结束。
- 被接受的回答发出 `interaction.resolved {outcome: "answered"}`。停止回合或关闭会话时，待处理交互以
  `{outcome: "canceled", reason: "turn_ended" | "session_closing"}` 结束；宿主工具超时以 `reason: "timeout"` 结束。
- 未知 id 返回 `interaction_not_found`；重复或过期的回答返回 `interaction_resolved`；形状或内容与该交互不符时返回
  `invalid_params`，交互保持待处理。同一份回答不会被执行两次。进程重启后旧交互全部失效。

<a id="host-tools"></a>
### 宿主工具

宿主在 `session.open` 的 `host_tools` 里声明自己实现的工具：`{name, description, schema, risk, timeout_seconds?}`。
`schema` 是 `type: object` 的 JSON Schema；`risk` 取 `safe` / `reads_fs` / `manages_process` / `writes_fs` / `runs_code` /
`network` / `dangerous`，不接受 `user_input`；`name` 只含字母、数字、`_`、`-`。工具表在会话期间固定。
声明有误返回 `invalid_params`（`data.errors` 逐条列出）；与第一方或 MCP 工具重名返回 `configuration_error`。

- 调用走 SDK 的完整工具流程：先按声明的风险经策略与审批（`manual` 下 `writes_fs` 等风险先收到 `approval` 交互），
  再发出 `interaction.requested {kind: "host_tool", request: {tool_name, arguments}}`，`tool_call_id` 与同一调用的
  `tool.started` / `tool.completed` 事件相同。`tool_selection` 对宿主工具同样生效。
- 回应 `{status, text, data?, error?}`：`text` 进入模型上下文，`data` 随结果保存，`status: "error"` 记为失败调用。
  回合结果里该调用的 `status` 与 `result_text` 对应回应。
- `timeout_seconds` 到期时发出 `interaction.resolved {outcome: "canceled", reason: "timeout"}`，调用结果为 `timeout`，
  文本告知模型结果未知、重试前先核实；Host 不自动重试，去重与状态查询由宿主应用负责。未声明则不限时。
- 停止回合或关闭会话时与其他交互一样以 `canceled` 结束，调用记为已取消；之后的回应返回 `interaction_resolved`。
- 不支持预览、`tool.output` 流式输出和会话中增删工具。

<a id="host-steer-wake"></a>
## steer、通知与唤醒

- `turn.steer` 返回 SDK 的 `SteerResult`：`accepted` 表示进入当前回合待写入，写入时发出 `steer.delivered`；
  `closed` / `no_turn` 表示没有进入，前端把文本作为新消息发送。回合结束时仍未写入的文本经 `steer.returned` 退回，
  前端可以用“已 accepted 的 steer 减去收到 `steer.delivered` 的”按顺序对应 `steer_id`。
- `session.notify` 登记一条外部通知，语义见[外部通知与唤醒](agent_reference.md#sdk-wake)。
- 自动唤醒（`auto_wake` 默认 true）：Host 在后台等待 SDK 的 `wait_for_wake()`，会话空闲时立即开启唤醒回合
  （`turn.started.trigger = "wake"`），事件与普通回合相同。唤醒回合与前端的 `turn.start` 撞车时，后到者得到 `busy`。
  唤醒回合以错误结束时，Host 暂停自动唤醒并发出 `session.error {reason: "auto_wake_suspended"}`，直到下一次
  `session.notify` 或某个回合正常结束。输出积压不影响自动唤醒。
- `auto_wake: false` 时 Host 不主动开启唤醒回合，通知在下一回合开始时写入；`session.get_state` 的 `wake_pending`
  表示有待送达的通知。

<a id="host-recovery"></a>
## 回滚恢复

用 `run_id` 打开或 `session.load_run` 加载的 run 若有未完成回滚，结果中的 `session.warnings` 含 `rollback_pending`，
`recovery.pending` 为真，状态为 `recovery_required`；此时 `turn.start` / `turn.resume` 返回 `recovery_required`。
宿主应展示恢复信息，由用户选择 `recovery.retry {force?}`（继续未完成的回滚）或 `recovery.abandon`（保留当前文件）。
恢复字段与文件语义见 [SDK 中的未完成回滚](agent_reference.md#sdk-rollback-recovery)。

<a id="host-backpressure"></a>
## 背压与可靠性

- Host 持续消费 SDK 的事件流：事件泵只把事件放入出站队列，从不等待 stdout，因此 SDK 1024 条 / 8 MiB 的流缓冲不会
  因为前端读得慢而溢出。
- 出站队列由单独的写任务写出。积压只降低实时进度的保真度，不停止也不暂停 Agent；Agent 的推进不依赖前端是否在读。
  宿主应持续读取 stdout，不要把读取 stdout 和推送到浏览器等慢速下游绑在一起。
- 按待写字节数（含正在写出的部分）分三种模式，`session.get_state` 的 `output_mode` 和 `output_backlog_bytes` 反映当前状态：
  - `normal`：不丢任何消息。
  - `trimming`：超过软阈值（默认 16 MiB）时进入。队列中每条 `text.delta` / `tool.output` 只保留末尾一段文本
    （默认 64 KiB；之后的追加超过两倍时再截断），尽量从行首开始，丢弃的字符数累加到 `omitted_chars`。
  - `resync`：超过硬上限（默认 64 MiB）时进入。删除队列中的进度事件，之后新到的进度事件也直接丢弃，直到积压回落。
    进度事件为 `text.delta`、`text.reset`、`message.completed`、`tool.*`、`task.*`、`steer.delivered`、`turn.retrying`。
    `turn.started`、`turn.finished`（含完整结果）、`steer.returned`、`interaction.*`、`session.*` 和全部响应照常发出。
- 积压回落到软阈值一半以下时回到 `normal`。从 `resync` 回来时先发出
  `session.resync_required {session_id, dropped_events, dropped_bytes, turn_ids}`：前端应丢弃 `turn_ids` 中回合的
  实时视图，改用 `turn.finished` 的结果或 `session.history` 重建；`task.*` 丢失时用 `task.list` 核对。
- 模式切换写入 stderr 日志（进入时 WARNING，回落时 INFO），包含积压字节数、峰值和丢弃量。
- 可靠性只在进程内：待处理交互、未送达的通知和宿主侧排队的输入随进程退出而丢失，重启后只能依赖已保存的 run。

<a id="host-typescript"></a>
## TS 类型与接入示例

- `austere/host/protocol.ts` 随包发布，包含全部参数、结果和事件接口，以及 `HostMethods`、`HostEvents`、
  `ERROR_CODES`、`METHODS_DURING_TURN` 和 JSON-RPC 信封类型。不要手改：修改 `protocol.py` 后运行
  `uv run python scripts/generate_host_protocol_ts.py`，`--check` 检查是否过期。
- [doc/host_example.ts](host_example.ts) 是最小的 TS 客户端：启动进程、打开会话、运行一个回合、转发交互、关闭。
  Node 23.6 以上可以直接运行（22.6 以上需要 `--experimental-strip-types`）。
- 契约测试在 `tests/host/`：真实子进程经 stdio 驱动 Host，只把模型替换成脚本（`tests/helpers/host_fake_llm.py`、
  `tests/helpers/host_process.py`）。生成类型与示例还使用固定版本的 TypeScript 编译器和 Node 类型执行
  `strict`、`noEmit` 检查；Node 剥离类型后的加载与运行测试仍独立保留。
- 非 Windows 环境运行测试前，用 `npm ci --prefix tests/host/typescript` 安装锁定的测试依赖；随后可运行
  `npm run typecheck --prefix tests/host/typescript`，或 `uv run pytest tests/host/test_typescript_types.py`。
  非 Windows 全量 pytest 也需要这些依赖；CI 在运行 pytest 前安装。类型检查不依赖全局 `tsc`。
- Windows pytest 跳过严格 TS 检查及两个 Node 加载／运行测试，不要求安装 Node.js 或 npm 依赖；
  纯 Python 的生成文件一致性、协议名称覆盖及字段限定符检查仍运行。该平台例外不表示 TS 已通过验证，
  不改变非 Windows 的严格检查门禁及 Node 运行测试的版本条件。
