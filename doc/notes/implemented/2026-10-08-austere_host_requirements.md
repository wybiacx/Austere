# Austere Host 进程服务提案

> 创建：2026-10-08。最后修改：2026-10-13（状态改为已实施）。
> 状态：已实施，在 `feat/austere-host` 分支逐步完成。正文保留实施前的需求与理由，命令和事件名称以当时的示例为准，不随代码更新；当前契约以 [Host 协议](../../host_protocol.md)为准。
> 实施时与本文的差异：`session.open` 的 `config` 必须给出 `home`，保证不读写用户的 `~/.austere`；不带 run 标识打开时结果中的 `session` 为 null（SDK 没有公开途径取得新 run 的 `SessionInfo`）；交互结束统一用 `interaction.resolved`（`answered` / `canceled`）报告；`turn.start` 的受理响应保证先于该回合的事件，但交互请求与流事件之间不保证顺序；附件路径由 SDK 在回合内读取，读取失败表现为回合错误，且 SDK 目前只支持图片附件；输出积压不停止也不暂停 Agent，而是分级降级：超过软阈值时实时增量只保留末尾并标出 `omitted_chars`，超过硬上限时丢弃进度事件、回落后发出 `session.resync_required`。
> 2026-10-12 修订：[会话托管提案](../rejected/2026-10-10-session_hosting_design.md)已否决，Host 直接建立在单会话 SDK 之上；确定首版使用 stdio、一会话一进程，可靠性只做进程内。
> 2026-10-12 再次修订：SDK 能力实施后，核对了本文与 [SDK 契约](../../agent_reference.md#sdk-api)的差异，并确定了待定事项，见[与 SDK 契约的差异](#与-sdk-契约的差异)和[实施决策](#实施决策)。凡涉及 SDK 接口事实，以契约和代码为准。
> 2026-10-26 修订：「业务工具接入」一节的 MCP 方案已被宿主注册工具取代（`session.open.host_tools`，见[宿主工具](../../host_protocol.md#host-tools)），这是 V3 提案的 M0；正文不改。

## 目标与边界

提供一个无终端的 Python 进程，把 [SDK](../implemented/2026-10-08-embedded_sdk_requirements.md) 转换成跨语言协议，让任何语言的宿主应用都能启动并驱动 Austere。首个使用方是 Trader 的 TS 应用。

Host 是适配层：不实现模型循环、恢复逻辑或业务流程，也不代理业务工具调用。遇到 SDK 缺口时回到 SDK 补齐，不在 Host 中绕过公共接口。

<a id="deployment"></a>
## 部署模型

- 一个 Host 进程承载一个会话，持有一个 Client。宿主应用负责启动、监控和重启进程，以及多会话之间的管理，例如打开哪些会话、何时关闭空闲进程。
- 协议消息从一开始就携带 `session_id`，以后改成一进程多会话时协议不变。届时多会话管理放在 `austere/api/sessions.py`，另行提案。
- 会话与项目、工作区的关联由宿主应用保存。重开会话时，由宿主传入 run 标识和配置，Host 不推断业务归属。

取舍：在本机实测（2026-10-12），每个进程导入 Austere 约需 1 秒，常驻内存约 140 MB，不含模型连接和 MCP 子进程。桌面应用同时打开的会话不多，这个成本可以接受。换来的好处是：故障和配置天然隔离；可以直接结束进程，作为最后的停止手段；避开同进程多 Client 尚未测试的风险。

## 传输

- 首版使用 stdio：宿主以子进程方式启动 Host，通过标准输入输出交换协议消息。stdout 只承载协议数据，日志写入 stderr。
- 不监听端口，因此不需要调用方鉴权。以后增加 WebSocket 等传输时，需要补充调用方识别和访问限制，不能因为服务在本机就默认可信。
- 协议层与传输层解耦，命令分发不依赖具体的传输方式。

## 命令与事件

| 方向 | 能力 | 示例 |
| --- | --- | --- |
| 宿主 → Host | 打开、关闭、查询会话 | `session.open/close/get_state` |
| 宿主 → Host | 发送输入、停止回合、补充指示 | `turn.start/stop/steer` |
| 宿主 → Host | 投递外部通知 | `session.notify` |
| 宿主 → Host | 回答待处理交互 | `interaction.respond` |
| 宿主 → Host | 列出和终止后台任务、退出计划、查询候选模型并切换模型与强度 | `task.list/kill`、`plan.exit`、`model.list/set` |
| Host → 宿主 | 文本、消息和重试 | `text.delta/reset`、`message.completed` |
| Host → 宿主 | 工具执行 | `tool.started/output/completed` |
| Host → 宿主 | 后台任务开始和结束 | `task.started/finished` |
| Host → 宿主 | 交互、steer 退回、回合结束和错误 | `interaction.requested`、`steer.returned`、`turn.finished`、`session.error` |

- 明确请求与响应的关联、协议版本、参数校验、错误码和未知能力的处理方式。
- `turn.start` 先返回受理结果，进度通过事件交付。回合运行中仍能处理 `turn.stop`、`turn.steer`、`interaction.respond`、`task.list/kill` 和 `session.get_state`；`plan.exit` 和 `model.set` 只在空闲时受理，忙碌时返回忙碌错误。后台任务、退出计划和模型切换依赖的 SDK 能力见 [SDK 运行时能力提案](../implemented/2026-10-12-sdk_runtime_capabilities.md)（已实施，当前接口见 [SDK 契约](../../agent_reference.md#sdk-api)）。
- 区分命令已受理、操作已完成和回合已结束；错误携带可定位的标识和必要的部分结果。
- 会话忙碌时，`turn.start` 返回忙碌错误，不排队。前端自行排队，或改用 `turn.steer`。steer 返回 `closed` / `no_turn` 时，或经 `steer.returned` 退回时，前端把文本作为新消息发送。
- 由通知唤醒的回合与普通回合使用相同的事件，在回合开始时标明触发来源。
- 不提供产物事件，理由见 [SDK 提案](../implemented/2026-10-08-embedded_sdk_requirements.md#不在本提案范围)。
- 提供宿主可直接使用的协议类型（首先是 TS 类型），避免两端各自维护字段含义。

## 交互桥

覆盖审批、问答和计划审阅。Host 收到 SDK 的交互回调后，生成交互标识并发出 `interaction.requested`，然后异步等待 `interaction.respond`；等待期间不阻塞命令处理。

- 工具名为 `exit_plan_mode` 的审批请求，映射为协议中独立的 `plan_review` 交互，携带审批预览中的计划全文；回答支持批准，以及附带修改意见的打回。SDK 不提供专门的类型标记。
- 交互标识绑定会话、回合和工具调用。工具调用 ID 可能复用，不能单独作为决策键。
- 不设超时：一直等到用户回答、停止回合或关闭会话。
- 停止回合或关闭会话时，结束待处理的交互并通知宿主。
- 重复、不匹配或过期的回答一律明确拒绝，不重复执行。
- 进程重启后，旧交互全部失效。
- 交互请求不能被事件合并或节流策略丢弃。

## 生命周期与恢复

- 启动：接收宿主传入的配置，就绪后报告协议版本和支持的能力。
- `session.close`：停止回合、收尾保存、释放资源后退出进程，并如实报告结果；保存或清理失败时不伪称成功。
- stdin 关闭（宿主退出或崩溃）：立即请求停止当前回合，等待收尾和保存完成后退出。此时已经没有事件接收方，不应继续执行、产生用户看不到的工具副作用。
- 不做事件补发或订阅游标。宿主切换面板时，自己保留已收到的事件；重开会话时，从已保存的 run 读取历史快照。
- Host 崩溃后：SDK 默认自动保存，重开时从最后保存的 run 恢复；未完成的工具调用按现有恢复规则处理，不自动重跑。

## 配置与隔离

- 所有配置由宿主显式传入：不读取用户本人的 Austere 设置（`~/.austere/setting.json`）。宿主可传入应用自己的 `settings_file`（以 `read_settings=True` 读取），否则 `read_settings=False`，见[实施决策](#实施决策)；run 存储、记忆和 skills 的根目录指向宿主指定的位置。这依赖 SDK 的[资源路径配置](../implemented/2026-10-08-embedded_sdk_requirements.md#资源路径配置)。
- 协议不返回凭据；API key 诊断只报告是否已设置。
- Host 使用独立的 Python 环境，不受宿主业务依赖影响，例如量化项目的 NautilusTrader 依赖。

## 业务工具接入

- 业务工具由宿主经 MCP 提供。Host 通过 `mcp_config` 交给 SDK，不代理工具调用。
- 推荐宿主运行一个 streamable-http MCP server。每个会话的 `mcp_config` 使用同一地址，通过请求头携带该会话的项目和授权信息，业务服务据此鉴权。Austere 已支持 stdio、sse 和 streamable-http 三种 MCP 传输。
- 工具参数可以定位业务对象，但不能代替业务服务的授权检查；Austere 的审批也不替代业务授权。
- Austere 原生的读写和 shell 工具是否开放，由宿主通过 `tool_selection` 和工作区控制。

## 可靠性边界

只保证进程内：宿主侧排队的输入、待投递的通知和待处理的交互，都随进程退出而丢失；进程重启后能依赖的只有已保存的 run。出现无人值守触发场景（定时任务、webhook 等提交方不在场的情况）时再单独提案。

## 对 Agent Team 的兼容性检查

Team 不驱动本设计。下面几条约束现在几乎没有成本，可以避免将来返工：

- 会话身份（`session_id`、run 标识）不绑定某个连接或 Host 进程。
- 同进程的多个 Client 不共享全局可变配置。目前没有测试覆盖，转为一进程多会话前需要先验证。
- 长回合运行时，控制命令不被阻塞。

## 成功标准与验证关注

- 宿主可以完整驱动一个会话：输入、事件、steer、通知唤醒、交互、停止和关闭。
- 停止、steer 和交互回答不会因为长回合而被占住通道。
- stdin 关闭、重复回答和进程重启都有明确结果；重开会话保持正确的项目关联，界面不会保留已失效的等待状态。
- 提供协议说明、TS 类型和接入示例；契约测试覆盖典型交互、退出收尾和失败路径。

## 与 SDK 契约的差异

本文部分内容写于 SDK 实施之前。以下差异于 2026-10-12 按 `austere/api/` 代码核对，以 SDK 为准：

1. 设置：上文原写 `read_settings=False`，但自定义候选模型需要 `settings_file` 加 `read_settings=True`。见决策 4。
2. 唤醒：SDK 采用拉取式（`wait_for_wake()` 之后调用 `wake_stream()`），自身不开启回合；本文没写由谁拉取。见决策 1。
3. steer 退回：SDK 把未送达的文本放在 `TurnResult.returned_steers`，只有文本、没有 `steer_id`；前端可以用“已 accepted 的 steer 减去已送达的”按顺序对应。见决策 2。
4. 回滚恢复：`load_run` 可能返回 `rollback_pending`，处理之前不能开始回合；本文没有提到。见决策 3。
5. 附件：SDK 支持路径和图片字节；本文没有提到。见决策 5。
6. `turn.start` 缺少 `plan` 标志（任务不能为空）和 `context` 项（`label`、`content`、可选 `ref`）。
7. 事件表缺少 `user_steered`（steer 写入 history）。
8. 缺少 `reasoning_options` 查询。
9. 缺少 `ClientStatus` 的字段映射：state 的 7 个取值（含 `awaiting_interaction`、`recovery_required`）、`turn_trigger`、`wake_pending`、`last_status`/`last_finish_reason`、`provider`/`model`/`reasoning`。SDK 的 `interaction` 只有 approval/question，计划审阅由 Host 标为 `plan_review`。
10. 缺少续跑：paused 或 step_limit 状态的 run 需要 `resume_stream()`。
11. 重试事件没有命名；`text_reset` 表示撤销同一 message 的失败尝试。
12. 缺少历史快照与存档命令（`history()`、`load_run`、`new_run`、`save_run`）。
13. 交互：SDK 请求不带 turn_id，Host 在回调时从 `status().turn_id` 取得并绑定。问答回答由 SDK 在回调返回后校验，不合法时整个回合以 `interaction_error` 结束，见决策 7。计划审阅的打回是“带非空 feedback 的 deny”，不带 feedback 的 deny 和 cancel 按普通审批结束回合。
14. 模型切换被拒绝时返回结果（`status="rejected"` 加 `code`），不是错误；run 带可续跑工作时 SDK 抛状态错误。
15. 后台任务的“结束”事件表示 Agent 已得知结束，只出现在活动回合中，任务状态以列表为准；终止还可能返回 `terminating`。
16. `Client.close()` 会结束本 Client 回合所用 run 拥有的 bash 后台任务。
17. `session_id` 是 Host 层的概念，SDK 中没有。

## 实施决策

2026-10-12 确认，替代原“待定事项”：

1. 唤醒：Host 在后台等待 `wait_for_wake()`，返回后立即开启唤醒回合；与前端 `turn.start` 撞车时，后到者得到忙碌错误。唤醒回合以错误结束时暂停自动唤醒，直到下一次 `session.notify` 或某个回合正常结束，避免失败的回合反复重启。`session.open` 的 `auto_wake` 默认开启；关闭时不自动唤醒，通知在下一回合开始时写入，前端通过状态查询看到 `wake_pending`。
2. steer 退回：单独的 `steer.returned {turn_id, texts}` 事件，只在非空时、在 `turn.finished` 之前发出；`turn.finished` 的结果中不再重复。steer 写入 history 时发出 `steer.delivered`。
3. 回滚恢复：开放查询、重试和放弃三个命令，只在空闲时受理；打开会话和加载 run 的结果带 warnings 与恢复信息。
4. 设置文件：Host 从不读取 `~/.austere/setting.json`。宿主传入 `settings_file` 时以 `read_settings=True` 读取该文件（文件不存在时报配置错误），否则 `read_settings=False`；协议不暴露 `read_settings`。
5. 附件：同时支持本地文件路径和 base64 内联图片，单行消息设置大小上限。
6. 包名 `austere.host`，用 `python -m austere.host` 或脚本入口 `austere-host` 启动。消息格式为 JSON-RPC 2.0，换行分隔（NDJSON），不支持 batch；事件是 notification；应用错误码取 -32000 段，`data.reason` 放稳定的字符串码。Python 协议模块是唯一来源，由仓库内脚本生成并提交 TS 类型，测试保证两者一致。
7. 问答校验：Host 在协议层按公开的 `QuestionRequest` 复刻 SDK 的回答规则，先拒绝不合法的回答、保持交互待处理；测试用同一组用例同时检查 Host 和 SDK，以发现漂移。SDK 不改动。
8. 补齐协议项：`turn.start` 支持 `plan` 与 `context`，新增 `turn.resume`、`model.reasoning_options`、`session.history` 与存档命令；状态查询映射 `ClientStatus` 的全部字段。
