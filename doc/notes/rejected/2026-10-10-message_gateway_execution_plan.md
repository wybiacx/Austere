# 持久消息网关执行方案与交接

> 创建：2026-10-10。最后修改：2026-10-10。
> 状态：方案已确认，尚未实施。按用户要求暂不执行，本文留作后续交接。
> 代码基线：`a6a9e0c1c54a`。本次只保存文档，不代表下述机制已存在，也不授权自动开始执行。
> 背景：[消息网关原提案](2026-10-10-message_gateway.md)。本文记录讨论后确认的决策。与原提案有差异时，实施目标以本文为准；当前行为仍以核对后的代码和现行契约为依据。
> 否决：2026-10-11。本方案曾在 feat/message-gateway 分支上实施，引入了持久消息账本、queue/steer 和强制持久存储，偏离了原始需求，没有合入 master。重做方向见[统一 user 角色历史注入入口提案](../implemented/2026-10-11-user_role_injection.md)。

<a id="handoff"></a>
## 交接说明：执行前先读什么

### 接手状态与使用方式

- 六个实施步骤均未开始，没有待接续的代码修改、数据库迁移或新增运行时组件。保存交接文档前，工作区干净。
- `austere/core/message_gateway/`、`app/runtime/messages.py`、`core/persistence/message_sqlite.py`、`doc/message_delivery.md` 及对应测试目录均为拟新增项，不能当作现有实现导入或调用。
- 后文的 `core/`、`app/`、`api/`、`tui/` 源码路径省略了 `austere/` 前缀；下面的阅读清单则使用仓库根目录相对路径。
- 收到明确实施指令后，先读本节和“已确认的范围”，检查 `git status`，核对当前提交与上述基线的差异，再按实施顺序推进。方案已确认不代表可以跳过核对或覆盖后续用户改动。
- 已确认的决策包括持久接收、显式 queue／steer、普通提交默认忙时拒绝、恢复后等待 resume、rollback 使旧 pending 失效、拒绝非持久入口，以及 `core/message_gateway/` 包名。技术细节可根据新证据调整；涉及范围、兼容性或可靠性的重大变化，应先说明并重新确认，不能静默退回原提案的进程内方案。

### 先读现行文档，再读背景提案

按下列顺序定位相关章节，不必一次加载整份 Agent Reference：

1. [AGENTS.md](../../../AGENTS.md)：变更纪律、测试要求和文档归属规则。
2. [Agent Reference](../../agent_reference.md) 的[图与状态](../../agent_reference.md#current-graphs)、[上下文与压缩](../../agent_reference.md#context-projection-and-compaction)、[AgentSession 边界](../../agent_reference.md#agent-session-protocol)、[持久化](../../agent_reference.md#persistence-details)、[回滚恢复](../../agent_reference.md#rollback-recovery)、[后台生命周期](../../agent_reference.md#background-work)。重点分清 turn、pause、工具批次、checkpoint、历史投影和来源消费。
3. [前端接入](../../frontend_integration.md)：`AgentSession` 使用约束、事件桥、turn／后台通知事件和交互桥；[SDK 示例](../../sdk_examples.md)：公共输入、流式结果及恢复用法。现行入口与本文目标有差异，实施时要明确更新契约，而不是把本文当作已有 API。
4. [TUI 契约](../../tui_contract.md)：分层、主输入框、全屏会话、回合展示及验收章节。queue／steer 接入会涉及预输入、Esc、附件与事件生命周期。
5. [测试布局](../../test_suite_layout.md)：测试归属、共享 helper 和 HOME／平台隔离；涉及提醒指令文案时再读 [Prompt 治理](../../prompt_governance.md)。
6. [消息网关原提案](2026-10-10-message_gateway.md)：问题背景和被讨论的边界；[会话托管提案的身份约定](../proposed/2026-10-10-session_hosting_design.md#identity)及[持久化考虑](../proposed/2026-10-10-session_hosting_design.md#phase-b-recovery)：仅用于理解协作边界，不把完整托管层纳入本次实施。

### 执行前的代码阅读顺序

先完成 1–3 组主链阅读；其余组在开始对应步骤前读入。代码可能移动，优先按符号检索，不依赖交接时行号。

| 顺序／主题 | 必读代码与定位符号 | 要核对的边界 |
| --- | --- | --- |
| 1. 输入与执行所有权 | `austere/app/session.py`：`submit_message`、`submit_plan`、`_run_turn`、`_finish_turn`、`request_stop`、wake 入口；`austere/app/runners.py`；`austere/app/runtime/core.py`：`begin_turn`、`begin_wake_turn`、`begin_plan_turn`、`can_resume` | 谁持有执行权，何时关闭旧工具批次、建 checkpoint、追加输入、生成结果和 flush；不能把 queue 受理等同于执行，也不能让 steer 重置回合。 |
| 2. 图、历史与上下文 | `austere/core/orchestration/engine.py`：`run`、`_run_node`、`_persist_result`、`_record_failure`；`austere/core/orchestration/nodes/tool_node.py`；`austere/core/context/runtime_reminders.py`：`append_split_reminders`、`carried_reminder_messages`；同目录 `history_store.py`、`history_metadata.py` | partial batch 的角色配对、状态更新与保存先后、模型上下文构造和回合收尾；现有 carry 把普通 user 消息当新回合边界，steer 不能原样套用。 |
| 3. 持久事务与资源 | `austere/core/persistence/store.py`、`sqlite_store.py`、`run_data_store.py`、`rollback_sqlite.py`、`codec.py`、`snapshot.py`、`object_store.py`；`austere/app/runtime/persistence.py` | 重点读 `_write_snapshot`、`save_run_projection`、`_publish_index`、`finish`、guard／revision 和 GC。per-run 提交与索引发布分离；现有 GC 不认识新消息引用，需补保护。 |
| 4. 来源与确认 | `austere/app/runtime/reminders.py`、`scheduled_reminders.py`、`task_control.py`；`austere/core/tools/implementations/shell/background.py`、`subagent/background.py`、`reminder/registry.py`；`austere/core/tools/flow/execution_context.py`、`provider_invoker.py`、`executor.py` | provider 的 peek/build/mark、线程与 listener、单次提醒计数、kill 与其他通道已告知；当前 deferred commit 不等于新的持久历史提交点。 |
| 5. load／rollback／close | `austere/app/runtime/core.py`：`load_run`、`clear_history`、`_reset_turn_notices`；同目录 `rollback.py`、`rollback_recovery.py`、`assembly.py`；`austere/core/runtime/interrupts.py` | 同 ID load 也替换 Run 对象；成功 rollback、abandon、cleanup retry 的行为不同；迟到 kill、来源重绑定、timer 失效与关闭竞争。 |
| 6. 附件、SDK 与结果隔离 | `austere/app/attachments.py`：`ingest_user_attachments`；`austere/api/client.py`：`_begin`、`ask`、`stream`、load／resume；同目录 `stream.py`、`turn.py`、`results.py`、`types.py`、`config.py` | 附件先完整准备再提交；当前 `ResultCursor` 按历史／步骤／artifact 边界截取结果，queued 附件与下一回合不能污染当前结果。 |
| 7. 前端预输入 | `austere/app/repl.py`：`_read_submission_or_run_wake`；`austere/tui/adapter.py`；`austere/tui/controls/input_app.py`：`_pending`、`_submit`；同目录 `input_keys.py` | 当前预输入是前端内存列表；改为持久回执视图后，REPL 不能把同一正文再次提交，撤回不能只删 UI 行。 |
| 8. 配置与 explorer | `austere/app/cli.py`、`factory.py`、`subagent.py`：`build_subagent_spawn_executor`；`austere/app/runtime/core.py` 的默认参数与装配 | CLI／SDK 的 memory、autosave 入口及直接 Runtime 默认值；explorer 当前使用 memory，不能在迁移后留下非持久旁路。 |

### 配套测试也要先读

- 注入与消费：`tests/core/context/test_runtime_reminders.py`、`tests/core/orchestration/test_runtime_reminder_injection.py`，以及 `tests/app/test_runtime_background_reminders.py`、`test_runtime_subagent_reminders.py`、`test_runtime_scheduled_reminders.py`。
- 生命周期：`tests/app/test_agent_session.py`、`test_runtime_user_kill.py`、`test_runtime_subagent_recovery.py`、`test_runtime_subagent_rollback.py`、`test_runtime_rollback_recovery.py`、`test_session_rollback_recovery.py`。
- 来源与工具提交：`tests/core/tools/test_bash_output_wait.py`、`test_subagent_background.py`、`test_execution_context.py`。
- SQLite 与回滚：从 `tests/core/persistence/test_sqlite_run_store.py`、`test_rollback_operations.py`、`test_rollback_index_recovery.py`、`test_sqlite_artifacts.py` 进入，再定位 checkpoint、schema 和 journal 的相邻测试。
- SDK／TUI：从 `tests/api/test_client.py`、`tests/api/` 的 stream／结果测试和 `tests/tui/` 的输入／附件／撤回测试进入。改 fixture 前读 `tests/conftest.py`、`tests/api/conftest.py`、`tests/tui/conftest.py`、`tests/helpers/runtime.py`、`tests/helpers/sdk_api.py`。

2026-10-10，规划阶段在上述代码提交上运行了 7 个基线测试文件：

```bash
uv run --no-sync pytest -q --tb=short \
  tests/core/context/test_runtime_reminders.py \
  tests/core/orchestration/test_runtime_reminder_injection.py \
  tests/app/test_runtime_background_reminders.py \
  tests/app/test_runtime_subagent_reminders.py \
  tests/app/test_runtime_scheduled_reminders.py \
  tests/core/persistence/test_sqlite_run_store.py \
  tests/core/persistence/test_rollback_operations.py
```

结果：`87 passed in 3.49s`。这不是完整测试套件，也没有验证新网关、queue／steer 或跨进程故障恢复。后续执行前重新跑基线；实施后按第四节完整验收。本次交接文件保存没有重新运行这些测试。

---

## 一、已确认的范围

用户已选择以下边界，本方案不再沿用原提案的“首期仅进程内”假设：

- 用户请求与一次性通知都进入统一接收协议；首期实现显式 `queue` 和 `steer`。普通 `submit_message`／SDK `ask/stream` 默认仍在忙时拒绝，不自动转成 queue 或 steer。
- 接收成功必须表示消息及必要引用已经持久保存；进程重启后可恢复 pending、去重记录和待确认项。
- 加载后恢复的用户请求等待显式 `resume`；通知仍受自动唤醒开关及执行许可约束。
- rollback 使旧时间线尚未投递的消息失效，保留可查询原因，不自动移入新时间线。
- 统一入口不支持 `run_store="memory"` 或 `autosave=False`；不能静默降级。

本次不实现会话托管层、网络入口、全局 EventBus、跨机器调度或业务操作 exactly-once，也不恢复旧进程、子任务执行或 timer。可靠性承诺限于进程异常退出与重启，不扩展到硬件断电或介质损坏。

steer 不强制中断正在执行的 LLM／工具；需要立即停止时，仍走 stop 控制端口。工具结果、审批、问答和 stop/load/rollback 继续使用各自的独立协议。

## 二、推荐实现及关键约束

### 1. 独立消息机制包，一个协调者，一份持久投递账本

消息网关是新的 core 子系统，新增 `austere/core/message_gateway/`，不塞入现有 `runtime` 包或 reminder helper：

```text
austere/core/message_gateway/
├── __init__.py    # 明确导出接入端使用的公共类型
├── models.py      # 信封、身份、回执、投递状态及边界类型
├── ports.py       # 存储、来源确认、历史投递提交的协议
└── gateway.py     # 接收校验、投递选择、去重、确认与失效协调
```

- `message_gateway` 只依赖上述端口和必要的 core 值类型；不依赖 app、终端、LLM、具体 registry、SQLite 实现或 GraphEngine。协议由机制包拥有，外层实现端口并注入。
- 不再额外建立一个独立推进状态的 `Inbox` 类；待投递状态归同一持久账本，`MessageGateway` 负责协调。
- `app/runtime/messages.py` 装配具体来源适配、渲染和执行调度；`core/orchestration/engine.py` 提供安全投递调用点。现有 `RuntimeReminder` 和历史投影留在 `core/context/`，不为新目录进行无关搬迁。
- 在现有 `runs/<run_id>/run.sqlite3` 内增加消息表及资源引用表，由 `core/persistence/message_sqlite.py` 配合 `RunDataStore` 实现 `message_gateway.ports`；不创建另一份对话或队列数据库。SQL、schema 迁移和资源 GC 仍由 persistence 层负责。
- registry 继续管理进程、子任务、timer 等业务资源；消息成功接收后，投递资格由持久账本决定。来源重复报告同一事件只查回原记录，不能再直接 drain 并写历史。

### 2. 身份、状态与容量

信封至少包含 `message_id`、`run_id`、持久时间线标识、来源／来源事件键、类型、版本化载荷或持久引用、任务关联、接收顺序和唤醒资格。

用户请求另设 `delivery_mode=new_turn|steer`，新回合入口通过 `on_busy=reject|queue` 区分忙态策略；steer 必须绑定稳定的 `target_turn_id`。运行实例另有绑定 token，用于拒绝旧回调。重载同一时间线时，已接收的消息不得丢失。

- 用户入口支持可选 `request_id`，未提供时自动生成。ID、输入、投递策略和目标回合均相同时，返回原回执，不重复执行；同 ID 的内容或策略发生变化时，明确报告冲突。相同文本使用不同 ID，仍视为不同意图。更换投递方式前，须明确放弃未投递的旧消息，再以新 ID 提交。
- shell/subagent 完成通知按来源、任务身份和事件类型去重；恢复通知使用触发恢复的稳定操作／调用身份；提醒使用 `(reminder_id, occurrence)`，不能只用 reminder ID。
- 投递状态为 `pending → delivered`，或 `pending → invalidated / covered`。`covered` 表示同一事实已由成功提交的工具结果告知，不算作网关投递。
- 来源确认另设 `ack_pending / acked` 状态。`delivered` 不等于回合完成或业务成功；持久保存、确认和展示错误应分别报告。
- 每个 Run 同时最多执行一个回合，但可持久保存多个显式 queue 请求和绑定该回合的 steer。首版 pending 上限为 1024 条，载荷及附件总量上限为 64 MiB，均在写入前检查。超出上限时明确拒绝，由来源保留未受理事件；不得静默丢弃或忙循环重试。queue 按接收顺序逐条执行，steer 在目标回合内按接收顺序投递，暂不引入通用优先级系统。
- 去重终态记录保留至 Run 被显式删除。消息结束后可释放载荷及资源引用，仅保留身份、输入指纹、历史关联和原因。普通 compaction、GC、rollback 不删除去重墓碑。

### 3. 两个明确的持久提交点

**接收提交：**普通用户提交须先通过忙态检查。显式 queue、有效 steer 和通知可在回合运行期间接收，但仍须检查 Run 归属、关闭状态、恢复限制、容量和 steer 目标。

持有 Run 所有权的 Session 串行准备完整输入和附件，待事务写入消息及引用后才返回 `accepted`，不为接收另开执行者。新 Run 同时建立最小恢复投影，避免留下无法加载的孤立消息。接收本身不写 history，也不调用模型。

**投递提交：**在合法边界生成历史内容，并在同一 per-run 事务中提交 Run 投影、消息与历史的关联、投递状态、必要的来源账本变化和回合启动标记。事务成功后，才能确认来源、展示通知或继续调用模型。

实施注意：

- 复用现有投影写入与 rollback 的连接内提交方式，增加明确的组合提交 API，而不是先 `save_run()` 再另存 ack。
- 工具批次提交必须包含更新后的 pending calls、Step 和恢复位置；不能在当前 `_persist_result()` 尚未完成状态更新时提前保存不一致投影。
- 同一边界选中的消息须原子提交，避免多次独立 append/save 导致一批消息只提交一部分。每条消息仍保留独立身份和结果；渲染失败的项保持 pending，其余可另组成一批。
- 若内存已暂存历史，而持久事务失败，必须停止后续模型调用，要求重载或对账。恢复前先核对数据库记录，不能直接再次 append。若数据库已提交，随后索引发布或 UI 失败，则保留已投递事实，并沿用既有索引修复机制。
- ack 失败时，将待确认状态持久保存。加载、后续正常边界或显式重试只重试确认，不重新投递，也不单独启动模型回合；某项确认失败不得阻止其他消息。
- `HistoryMetadata` 增加逻辑消息 ID、`turn_id` 和是否开启新回合的关联。steer 是真实可见的 user 消息，但不开新回合，也不标成 runtime reminder。因此需修正当前“所有普通 user 消息都结束上一回合”的 carry 判断；旧历史缺少新字段时仍保留旧行为。合并提醒和 compaction carry 均保留消息关联，carry 不产生新接收、ack、提醒计数或调度。

### 4. 来源接入与其他通道告知

迁移范围包括 shell/subagent 完成、定时到期及失效、用户 kill、crash recovery、lost subagent、上一回合中断等一次性通知。计划／任务快照、压缩提示和按工具观察生成的状态指引，仍沿用现有 provider 刷新路径；这些路径不得再消费一次性来源的通知。

- app 统一注册来源，提供接收、补查待受理事实、按身份确认或撤销的能力。Session 与 wake 不再逐一枚举 shell、subagent、timer 等来源。
- shell waiter 线程只向事件循环转交带归属的事件。completion 须补齐 run／spawn 身份；目前单一的全局 listener 改为按归属订阅、可注销的形式，避免多个 runtime 互相覆盖，但不扩展为通用事件总线。
- 接收监听与 `background_wake` 解耦：关闭自动唤醒后，仍接收并持久保存消息。doorbell 只提示检查，待投递事实以来源补查和数据库 pending 为依据。
- `bash_output`、模型 kill、提醒取消等由适配器提供结构化的“已告知／撤销”意图。只有在相应成功工具观察及其恢复证据提交时，才能更新持久消息状态；不能在开始读取输出时，或在现有 invoker 提前执行的 deferred callback 中，永久抑制消息。journal 恢复工具结果时执行相同对账。即使完成通知尚未接收，也须按来源事件键保存抑制记录，防止迟到的通知再次投递已告知的事实。
- 提醒投递计数与 occurrence 交付状态在同一事务中更新，后续 timer 只在本次实例中安排。ack 重试不得重复计数或重复安排 timer。为来源消失后的确认定义明确的幂等终态，不伪造源任务完成。
- 接收 shell 完成通知时，保存退出事实及可恢复的输出快照引用；恢复后的通知不能再要求读取已不存在的进程内 task。子 Agent 正文和 kill 日志同样必须在接收时已保存，并受到引用保护，不能只记录临时路径。来源失败时须保留未受理事实并报告错误，不沿用 advisory collector 的“记录日志后当作没有通知”。

### 5. 用户请求的 queue／steer 与执行所有权

这两类是用户请求的投递策略，不是不同权限或模型 role，也不是通知来源。用户身份和投递资格由受信接入端确定；外部通知或工具输出不能靠声明 `steer` 获得用户指令身份。

| 入口 | 忙时接收 | 投递位置与回合语义 |
| --- | --- | --- |
| 普通提交：`new_turn + reject` | `blocked`，不接收 | 空闲且无更早待执行请求时，沿现有 `begin_turn` 开启独立回合。 |
| 显式 queue：`new_turn + queue` | 可持久接收 | 按接收顺序逐条开启独立回合，不拼成一个用户请求，不插队已受理请求。 |
| 显式 steer | 仅接受绑定当前有效回合的请求 | 在该回合的下一个安全边界插入真实用户指示，保持同一 `turn_id`，不开新回合。 |

**steer 的安全边界：**

- 在下一次模型上下文构造前检查；有未闭合 tool batch 时必须先完成或按既有协议结算，不能在 assistant tool calls 与 tool results 之间插入。通知、steer 和 journal 恢复共用批次完整性判断。
- 不修改已经发出的模型请求，不强制中断当前工具，也不把 steer 当成审批或问答回答。需要立即阻止在途操作，用户仍应使用 stop。
- 如果 steer 到达时模型正在生成最终回答，提交该回答后、回合正式结束前再检查一次；有有效 steer 就继续同一回合。回合关闭检查与 steer 受理串行化，避免已受理消息错过最后边界。
- 注入后重新经过必要的 gate／压缩预算检查；不调用 `begin_turn()`，不新建 turn-start checkpoint，不重置 plan 状态／回合计数或擅自取消工具调用。只更新继续当前回合所需的路由状态。
- 没有活跃回合或目标已关闭时拒绝受理。受理后若因 stop／错误暂停，保留 pending，等显式 resume 原回合；目标确实失效时保留失效原因，不能悄悄转成 queue。

**queue 的调度：**

- Session 负责单执行者派发，Gateway 只提供按顺序可投递项。复用现有 runner／GraphEngine，不建立第二套 Agent loop；每次派发仍走完整 `_run_turn` 生命周期。
- 正常回答结束后，须先完成事件 flush、冻结本回合结果并释放本回合的输出 sink，才派发下一个 queue 请求。queued 用户请求优先于通知 wake；steer 只作用于自己的当前回合，不跨回合抢占 queue。
- stop、执行错误、未决审批／问答、恢复门禁、close 都暂停自动派发；不能因为队列非空就继续执行。加载后恢复的用户请求也等待显式 resume。
- resume 优先续跑尚未结束的原回合及其 steer，再处理 queue；没有待续跑回合时执行队首。普通提交不能绕过更早的 pending，请求方可查询并显式放弃旧消息。

**统一入口与回执：**

- `submit_message`、`submit_plan`、skill 展开后的输入及 runner 直接入口统一接入同一协议。新回合保留附件、旧工具批次闭合、计划入口和 checkpoint 语义。计划入口等副作用只在派发时应用，不能在接收 queue 请求时提前改变正在运行的回合；控制命令不进入文本队列。
- 持久输入与回合启动标记一并提交，覆盖“输入已写入、engine 尚未启动就崩溃”的窗口。持久 `turn_id` 由 Session 统一定义，SDK 不再生成与调度脱节的独立回合身份。
- Session／SDK 新增 `queue_message`、`steer_message` 接收方法，即时返回持久回执，不等待当前回合结束。通过 `message_id` 可查询目标／实际 `turn_id` 及回合状态，但接收、投递和回合结束仍须分别表达。
- 普通 `ask/stream` 可携带 `request_id`，仍只返回自身回合的结果。steer 在原回合历史中可见，后续 queue 回合不得混入同一 `TurnResult`／stream。SDK 统一依据 Session 的执行所有权判断忙态，不能只检查旧的 `_active` 调用句柄。
- 重试已投递 ID 时，返回既有状态或明确的状态错误，不伪造新的成功 `TurnResult`；续跑仍需 resume。`/inbox` 和 SDK 提供查询、放弃未投递消息及重试确认的入口。取消与投递发生竞争时，按同一提交点裁定。
- TUI 保留 Enter 的预输入体验，但通过 queue 接口受理；新增显式入口 `/steer <text>`，支持随消息绑定附件。

  草稿和控制命令仍归前端管理。已受理消息的 `_pending` 改为回执视图，不再维护另一份独立推进的权威队列；REPL 按消息 ID 协调 Session，不重复提交正文。Esc 撤回须通过消息 ID 请求持久取消，失败时不能只删除 UI 行；持久受理失败时，保留草稿并显示错误。

- 对同一 Run 持有本机执行锁，直至 detach/close。实现借鉴现有跨平台 rollback 文件锁，但使用独立锁文件。接收消息不取得第二个执行租约，持久写入须校验绑定和时间线，并明确拒绝第二个执行者。

### 6. 生命周期规则

| 操作 | 消息处理 |
| --- | --- |
| 同一时间线的 load／进程恢复 | 重新绑定实例，恢复 queue、原回合 steer 和 ack；不重放 delivered，用户请求及队列派发等待显式 resume。 |
| stop／交互未决／执行错误 | 停止或暂停当前执行与后续 queue 派发；已受理消息仍持久保留。steer 不解除暂停，也不替代交互回答。 |
| close／切换到其他 Run | 停止新接收并解除来源订阅，保留原 Run 已接受的消息；关闭期间的迟到结果不可写进新 Run。 |
| clear／new_run | 新建 Run，不把旧消息带过去；旧 Run 中已接收内容仍可按原 Run 查询／恢复，除非被显式放弃或删除。 |
| rollback 成功提交 | 在回滚投影事务内推进时间线并使旧 pending 失效；保留终态／去重记录。失败、abandon 和只重试 cleanup 不提前失效。 |
| 提醒重启恢复 | 已接受的本次到期通知保留；未来 timer 不恢复。失效说明必须区分“无后续定时调度”和“已有待投递通知”，避免相互矛盾。 |
| 旧回调／跨替换 kill | 验证实例及 spawn 关联；仍存活的来源只有经过显式重绑定校验才可产生新事件，不复活已失效消息。 |
| delete Run | 沿既有显式删除语义删除消息、引用及子运行数据；墓碑仍防止旧回调重建 Run。 |

关闭时先关闭接收入口，等待已进入接收提交阶段的工作完成，再清理来源并释放执行锁；无法受理的迟到 kill 等结果走明确的失败／即时回执，不能标成“模型已收到”。durable receipt 不保证关闭前尚未成功受理的来源事件也能跨重启恢复。

## 三、实施顺序与交付条件

### 第 1 步：协议、持久账本和资源引用

先建立 `core/message_gateway/` 的模型、端口与网关，再实现 persistence 层的 SQLite 适配，并扩展 `store.py`、`run_data_store.py`、`sqlite_store.py`、`HistoryMetadata`。完成接收／投递／失效事务、幂等记录、容量限制、执行锁及旧数据库增量建表。纯消息机制测试放入 `tests/core/message_gateway/`，状态机应能脱离 app runtime 独立验证。

附件沿既有 `ingest_user_attachments` 批次校验与 ArtifactStore／ContentObjectStore 实现分离“准备”和“提交”，不重复读取临时路径。尚未投递的 queue／steer 附件只由消息引用表保护，投递时才加入活动 Run 的 artifact 投影，避免混入当前回合结果。pending 引用纳入 entity/object GC；普通保存和压缩不得清空消息表。保持现有 v6 快照可读，不仅为新增表强制旧会话失效。

交付条件：SQLite 独立重开后可查询 pending；事务中途失败不会留下半份回执或丢失附件；重复 ID／内容冲突／容量／双执行者均有测试。

### 第 2 步：接入安全投递边界

修改 `app/runtime/core.py`、`app/runtime/persistence.py`、`app/runners.py`、`core/orchestration/engine.py`、`core/context/runtime_reminders.py`，建立输入和完整工具批次的组合提交；保留状态 provider 与 carry，并增加下一次模型请求前及回合收尾前的 steer 安全边界。

交付条件：partial batch 的角色顺序不变；steer 保持同一回合、在最终回答收尾竞争中不遗漏，且不错误清除 carried reminders；投递失败不会继续 LLM；提交后索引／ack／展示失败不会重投；同批消息事务回滚可恢复。

### 第 3 步：迁移全部一次性来源

修改 `app/runtime/reminders.py`、`scheduled_reminders.py`、`task_control.py`、shell/subagent/reminder registry 及相关成功工具观察对账。逐个迁移来源；每迁移一类便移除它的旧 drain，禁止新旧路径双消费。最后将 Session pending/wake 改为只依赖网关。

交付条件：新增测试来源只需适配和注册，不改 Session/engine/wake；三条投递路径共用去重；取消／其他通道已告知／来源确认失败均按单次事件处理。

### 第 4 步：恢复、回滚和关闭

接入 `core.py.load_run/clear_history`、`rollback_recovery.py`、`assembly.close`；在 `rollback_sqlite.finish` 的同一事务中提交时间线及失效。修正恢复通知与 timer 文案，补同 ID 重载、迟到 kill、close 竞争及原 Run 消息保留。

交付条件：真实子进程异常退出后能够重开恢复，且不重放已交付消息或未知业务副作用；rollback 的失效不会因重启、索引修复或 cleanup 重试被撤回。

### 第 5 步：统一用户入口并收紧配置

接入 `session.py`、`runners.py`、`repl.py`、`api/client.py`、`api/stream.py`、`api/turn.py`、`api/results.py` 和结果类型，实现 queue 派发、steer 接收、单回合结果边界及 CLI `/inbox`。

调整 `tui/adapter.py`、`tui/controls/input_app.py`／`input_keys.py`：Enter 通过 queue 受理，`/steer` 显式接入，预输入列表改为持久回执视图，撤回操作交给网关提交。

入口预检须拒绝 memory、关闭 autosave，以及不支持事务消息协议的自定义 store；直接 Runtime 的默认配置也改为持久模式。

`app/subagent.py` 中的 explorer 当前使用 memory，必须改用父 Run 下的独立持久子运行存储。子运行与主会话列表保持隔离，不恢复执行，也不扩大工具权限；删除父 Run 时统一清理。关闭后即删除的临时数据库不满足持久接收要求。

纯存储／图测试可继续使用 `InMemoryRunStore`，但实际网关接收入口不得绕过新约束。现有 app/SDK/explorer 测试改用 `tmp_path` SQLite fixtures；旧非持久入口的测试改为验证明确拒绝，保留无关断言。

交付条件：普通提交忙时零受理，显式 queue／steer 可受理且分别遵守回合边界；附件先落盘、request ID 重试安全，队列不越过 stop／交互／恢复门禁；SDK 单回合结果不混入后续 queue 及其未投递附件；加载后用户请求只由 resume 执行；CLI、headless、SDK 和 explorer 都没有非持久旁路。

### 第 6 步：契约与整体验证

以 `doc/message_delivery.md` 作为当前协议的唯一详细文档，更新 Agent Reference、前端／SDK 文档和配置说明的链接及行为变化。原提案仅补状态与当前契约入口，不改写成历史上已经实施的事实。

更新涉及的工具说明、事件目录、回执展示及 `doc/tui_contract.md` 的预输入／steer 语义；不改变审批权限，保持用户请求优先于通知 wake 的原则。

## 四、验证与验收

新增 `tests/core/message_gateway/` 验证新机制的身份、状态转换、来源端口和选择规则；引擎边界、真实事务、装配、公共 API 和终端交互分别放入 `tests/core/orchestration/`、`tests/core/persistence/`、`tests/app/`、`tests/api/`、`tests/tui/`、`tests/integration/`。补依赖边界测试，防止 `core/message_gateway` 反向依赖 app 或具体后端；同步更新 `doc/test_suite_layout.md` 的主要边界，不另造 `tests/core/runtime/`。

必须覆盖：

1. 接收事务前／中／后、附件写入失败、成功受理但响应丢失；重开数据库后按 ID 查到唯一结果。
2. 历史与 receipt 提交中途失败、提交后索引／UI／ack 失败；重启后无重复历史、无重复 wake、无重复提醒计数。
3. 用户回合、完整／部分工具批次、idle wake、直接 resume、journal recovery、反复 compaction 的同消息关联。
4. 到期撤销、output 已告知、模型／用户 kill、重复来源报告、同 ID load、rollback、abandon、cleanup retry 和 close 竞争。
5. 已接受到期通知跨重启保留，但未来 timer 不恢复；已有消息不能被旧 callback 或来源缺失复活／吞掉。
6. pending 附件／答案／日志在 GC 后仍可读取；终态释放引用后可回收；旧 v6 Run 加载、索引修复、Run 删除与双执行者拒绝。
7. memory／autosave=False 明确拒绝，主运行及 explorer 均走持久入口，SDK 普通提交忙态与现有审批／问答／工具关联不变。
8. queue FIFO、独立 checkpoint／turn_id、逐回合事件和结果隔离；steer 在生成中、工具批次中、最终回答收尾、压缩前后及交互等待时的到达与注入；stop 后队列不自行续跑、过期目标不转 queue、恢复等待显式 resume。
9. TUI 持久受理失败保留草稿、附件绑定、Esc 撤回与投递竞争；UI 重建后的回执状态与数据库一致。queued 附件及后续回合不能污染正在返回的 SDK 结果。

迭代运行相应定向测试；交付前运行 `uv run pytest` 和 `uv run ruff check .`。提醒文案调整还需相关 prompt 结构测试及 `uv run python scripts/prompt_inventory.py --workspace . --tool-mode sandbox`。CLI 新入口用实际终端验证可行部分；无真实 Windows／物理终端验证时如实说明，不能用 mock 声称覆盖。

改动前基线的命令与结果见交接说明；新持久网关和跨进程故障路径尚未实现、尚未验证。

## 五、主要成本与验收原则

本次交付超出“小范围 helper 合并”：持久接收和 queue／steer 涉及存储事务、附件引用、回合内注入与顺序调度、TUI 队列迁移、SDK 结果隔离、恢复入口、配置兼容及 explorer 存储，须一并完成。实施可按上述依赖顺序分步推进，但只接入部分来源或仍保留非持久入口，都只能算中间状态。

验收以可复现的受理／崩溃／恢复测试和消除来源枚举为准。所有代码经过同一个方法、测试数量增加，或 receipt 状态为 delivered，都不能证明业务操作已经完成。
