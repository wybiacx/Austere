# 统一 user 角色历史注入入口提案

> 创建：2026-10-11。最后修改：2026-10-12（状态改为已实施）。
> 状态：已实施。两个阶段均在 `feat/user-role-injection` 分支完成：第一阶段建立统一入口；第二阶段在入口之上实现进程内 [steer](#steer)。[待决定](#open-questions)中的问题已于 2026-10-11 确认，第二阶段的补充决策见[第二阶段实施决策](#steer-decisions)。正文保留实施时的提案与理由，不随代码更新。
> 当前行为以[上下文与压缩](../../agent_reference.md#context-projection-and-compaction)、[后台工作](../../agent_reference.md#background-work)和 [steer](../../agent_reference.md#steer) 为准。实施后已知的差异：空闲或回合已关闭时的 `/steer` 作为普通消息发送，并携带待发附件；第二阶段第 10 条“不支持附件”只适用于回合内的 steer。

<a id="background"></a>
## 背景

原始需求：

> 我想添加一个统一接口，让各种需要以 user 角色注入 history 的内容通过同一个入口处理，避免消息构造和历史写入逻辑散落在各处。来源可能包括用户输入、提醒、后台任务完成通知等。
>
> 重点是统一入口、集中公共规则、减少重复逻辑，不是建设一个持久化消息队列或可靠投递系统。

此前的[消息网关提案](../rejected/2026-10-10-message_gateway.md)把这个需求改写成了投递生命周期协议，[执行方案](../rejected/2026-10-10-message_gateway_execution_plan.md)又进一步升级为持久消息账本和 queue/steer。两份文档均已否决。这一方案曾在 `feat/message-gateway` 分支上实施，最后仍留下多条绕过网关的 user 角色写入路径。本提案回到原始需求，只解决写入入口分散和规则重复的问题。

<a id="observations"></a>
## 现状观察

以下观察基于 `master` @ `dfe95c0e` 时的代码，用来说明问题，不是实现必须保留的结构。实施时按符号重新定位。

| 重复点 | 位置 | 说明 |
| --- | --- | --- |
| 回合开始的前置逻辑 | [`app/runtime/core.py`](../../../austere/app/runtime/core.py) 的 `begin_turn`、`begin_wake_turn` | 两处各写一遍：检查恢复状态、取消未闭合的工具调用、清除压缩完成标记、判断是否等待人工输入、清除 resume 图、建 turn_start checkpoint，以及追加之后重置回合状态 |
| 工具批次未闭合时暂缓写入 | `ensure_plan_state_reminder`、`ensure_reminder_invalidations`、`flush_abandon_notices`、`recovery.py` 中暂存 `_recovery_notice` 的分支、引擎的 `tool_batch_complete` | 同一条规则由各调用方各自判断 |
| 绕过公共拼装函数 | [`app/runtime/recovery.py`](../../../austere/app/runtime/recovery.py) 的崩溃恢复通知、[`app/runtime/rollback_recovery.py`](../../../austere/app/runtime/rollback_recovery.py) 的 `flush_abandon_notices` | 直接调用 `runtime_reminder_message(...)` 再 `append_message`，元数据也是手写的 |
| 写入后发显示事件 | `append_runtime_reminders`、`ensure_reminder_invalidations`、`begin_wake_turn` | 都用了 `emit_reminder_display_events`，但“先写入、后发事件”的顺序靠每处自己保证 |
| 查看、写入、标记的顺序 | 后台完成、定时提醒各自标记已消费；`begin_wake_turn` 逐个列举 bash、subagent、用户 kill 和定时提醒 | 防止 checkpoint 失败吞掉通知的顺序约束，分散在各个来源里 |
| 历史元数据 | `austere/app` 下 6 处手写 `HistoryMetadata(run_id=...run.id)` | 元数据规则没有集中 |

已有、应复用的公共部分：[`core/context/runtime_reminders.py`](../../../austere/core/context/runtime_reminders.py) 中的 `runtime_reminder_message`、`append_split_reminders`（按 carry 类别拆分写入）和 `carried_reminder_messages`。

<a id="scope"></a>
## 目标与非目标

目标：

- 所有以 user 角色写入 history 的路径都经过同一个入口，或者在本文和代码注释里被明确列为例外。
- 公共规则在入口内集中实现，调用方不再各自实现：批次检查、carry 分类、元数据、写入顺序、显示事件。
- `begin_turn` 和 `begin_wake_turn` 共用回合开始的公共逻辑。
- 现有行为不变：模型看到的消息内容和位置、提醒的消费次数、显示事件都和现在一致。
- 第二阶段：在统一入口之上实现进程内 steer，让用户在回合进行中补充指示，见[第二阶段](#steer)。

非目标：

- 不做持久消息账本、回执、ack、跨重启的待投递状态或去重；
- 不做持久化的 queue/steer、执行锁或 turn_id 调度。回合运行中的排队输入继续由 TUI 现有的预输入列表承担；
- 不改变 `run_store="memory"`、`autosave=False` 的可用性，也不改变 explorer 的存储方式；
- 第一阶段不改变 TUI 和 SDK 的公共接口与交互；第二阶段只新增 TUI 的 `/steer` 命令，SDK 暂不提供 steer；
- 不新建 core 子系统包，入口放在 `core/context` 或 `app/runtime` 中现有模块的附近。

<a id="design"></a>
## 推荐设计

提供一个进程内的单一入口，负责：

1. **接收两类内容**：普通用户输入，即已经构造好的 `LLMMessage`，附件仍由 `ingest_user_attachments` 处理；以及 `RuntimeReminder` 序列。
2. **检查工具批次**：批次未闭合时，提醒暂缓到批次闭合后再写入；普通用户输入仍先走现有的“取消未闭合工具调用”流程。调用方不再各自判断。
3. **统一写入**：提醒统一经过 `append_split_reminders`，元数据由入口生成，调用方不再直接 `append_message` user 角色消息。
4. **固定顺序**：先写入 history，再执行来源提供的“标记已消费”回调，最后发显示事件。
5. **回合开始的公共逻辑**：抽出 `begin_turn` 和 `begin_wake_turn` 共享的前置步骤和追加后的状态重置。

必须保留的约束，继承自[原提案的投递约束](../rejected/2026-10-10-message_gateway.md#delivery)：

- checkpoint 失败不能吞掉通知：先查看，再建 checkpoint，再写入，最后标记。
- 未闭合的工具批次中不插入 user 消息，保证 assistant tool_calls 和 tool results 的配对合法。
- 压缩后重新写入的 carry 只是上下文保留，不算新的注入，不触发标记、计数或回合调度。
- 用户输入优先于后台唤醒；计划、任务快照这类状态投影按当前状态刷新并去重。

<a id="interfaces"></a>
## 候选接口

这里只描述入口要具备的能力，函数签名和命名在实施时确定。

| 能力 | 语义 |
| --- | --- |
| 注入用户输入 | 接收已构造的用户消息，写入 history，附带统一的元数据 |
| 注入提醒 | 接收提醒序列和可选的“写入后标记”回调；批次未闭合时返回“已暂缓”，不写入也不标记 |
| 回合开始 | 由 `begin_turn` 和 `begin_wake_turn` 共用，负责前置步骤和追加后的状态重置 |

<a id="steer"></a>
## 第二阶段：进程内 steer

steer 指用户在回合进行中补充的指示：它是一条真实的 user 消息，在当前回合的下一个安全边界写入，不开新回合。它是统一入口的一个新来源，注入规则复用第一阶段的入口，只增加下面这些专属规则。

已确定的决策：

- 在统一入口落地之后实现，不和第一阶段并行。
- 模型生成最终回答时到达的 steer，继续同一回合，不转为下一条输入。
- TUI 先用 `/steer <text>` 触发，以后再考虑专用快捷键。回合运行中按 Enter 仍是现有的“排队到下一回合”。

行为规则：

1. **待处理状态**：steer 先放进当前运行实例的进程内待处理列表，不写 history，不持久化。
2. **两个注入边界**：
   - 工具批次完整闭合后、下一次模型调用前，复用引擎现有的工具批次注入点；
   - 模型给出最终回答后、回合正式结束前再检查一次，如果有待处理的 steer，就写入并继续同一回合的执行循环。

   不在 assistant tool_calls 和 tool results 之间插入，也不修改已经发出的模型请求。
3. **回合关闭与 steer 接收要串行化**：“检查待处理 steer”和“回合关闭”之间不能有可以让 steer 插进来的空档。回合已经关闭后才到达的 `/steer`，按普通输入开始新回合，并在界面上明确提示，不能悄悄丢弃。
4. **不结束回合**：steer 写入时带上专门的元数据标记，表示它不结束回合。`carried_reminder_messages` 目前会把任何非提醒的 user 消息当作回合边界、清空 carry，需要改为识别这个标记，否则压缩后本回合 steer 之前的提醒会丢失。没有这个标记的旧历史保持现有行为。
5. **不重置回合**：steer 不调用 `begin_turn`，不建 turn_start checkpoint，不重置计划状态，也不取消正在进行的工具调用。注入后照常经过压缩预算检查。
6. **顺序**：多条 steer 按接收顺序写入，每条保留为独立的 user 消息；写入后发出显示事件，与提醒的顺序规则一致。
7. **stop、出错和交互等待**：用户 stop 或执行出错时，还没写入的 steer 退回 TUI 输入框，不丢失。steer 不能当作审批或 ask_user 的回答；回合在等待交互时，steer 继续保持待处理，交互结束后在下一个边界写入。
8. **运行实例替换**：load、clear、rollback 切换运行实例时，还没写入的 steer 退回输入框，不带进新的运行实例。
9. **没有进行中的回合**：空闲时执行 `/steer <text>`，按普通输入开始新回合，并提示当前没有进行中的回合。
10. **首版范围**：只支持文本，不支持附件；SDK 不提供 steer。

<a id="steer-decisions"></a>
### 第二阶段实施决策（2026-10-11）

- 工具批次之后的注入点与上文第 2 条原措辞不同：不复用工具批次提醒注入点，而是在“推进到入口节点
  `gate` 且没有未闭合工具调用时”写入。steer 因此排在本批次提醒之后、下一次模型调用之前，写入后经过
  压缩预算检查；批次以 stop 结束时不会写入一个模型再也看不到的 steer。
- 审批时选择“取消并交还用户”（`approval_canceled`）按 stop 处理：未写入的 steer 不写入，退回输入框。
- 手动 `/compact` 回合不接收 steer，按“回合已关闭”处理（作为下一条普通消息）。
- steer 不让当前回合的历史图片豁免失效，与“不结束回合”一致。
- 第一版不支持撤回已接收的 steer；rollback 放回草稿时仍只放回回合的第一条用户输入。

<a id="tradeoffs"></a>
## 取舍与风险

- **不做持久化和协议化。** 现有提醒在进程内查看并标记，已经满足当前的可靠性需求。持久账本会带来存储事务、配置限制和公共 API 变化，远超原始需求。
- **迁移期间新旧写入路径会并存。** 应按来源逐个迁移，每迁移一个就删除它原来的写入代码，避免同一条通知被写入两次。
- **行为保持靠测试保证。** 现有的注入测试覆盖了大部分顺序约束，迁移时不能放宽这些测试。
- **steer 继续同一回合需要改引擎的回合收尾逻辑。** 这是第二阶段最主要的风险：收尾前的再检查必须和 steer 接收串行化，并且不能破坏现有的暂停、resume 和压缩流程。另一种做法是把收尾时到达的 steer 退回为下一条输入，实现更简单，但已决定不采用，因为“继续同一回合”更符合直觉。
- **steer 不持久化。** 进程崩溃时，还没写入的 steer 会丢失；已经写入的 steer 随普通 history 保存。这与 TUI 现有的预输入列表一致。

<a id="open-questions"></a>
## 待决定

1. **wake 是否改为不再逐个列举来源。** 做法是加一个进程内的“查看/标记”来源注册表，`begin_wake_turn` 和 session 的待处理检查都只问注册表。纳入会多改 session 的待处理检查；不纳入则只统一写入入口。
   - 决定（2026-10-11）：纳入。所有通道统一为先写入、后标记已读。wake 与普通回合共用同一次收集，通知合并为一条 carry 消息，顺序与普通回合一致；用户 kill 的显示事件随之排在 subagent 与定时提醒之间。这是有意接受的排列变化，通知内容不变。
2. **压缩提示和 carry 重新写入是否也走统一入口。** 也可以作为引擎内部的上下文保留，列为明确的例外。
   - 决定（2026-10-11）：列为例外，留在 `GraphEngine._persist_result`，代码注释中注明。它们不标记、不计数、不发显示事件。

第一阶段实施时补充的事实：

- 崩溃重放已批准的计划退出时（`recovery.py`），也有一处直接写入提醒，同样迁到入口。
- 用户消息和 rollback 放弃通知的元数据新增 `run_id`。按 run 过滤的视图同时按 `node_id` 过滤，因此可见行为不变。

<a id="acceptance"></a>
## 成功标准与验证

- 在 `austere/` 下用 `rg` 检查 `append_message(` 写入 user 角色的位置，只剩统一入口和明确列出的例外。
- 现有测试保持通过：`tests/core/context/test_runtime_reminders.py`、`tests/core/orchestration/test_runtime_reminder_injection.py`，以及 `tests/app/` 下的 `test_runtime_background_reminders.py`、`test_runtime_subagent_reminders.py`、`test_runtime_scheduled_reminders.py`、`test_runtime_user_kill.py`、`test_runtime_recovery_reminders.py`、`test_agent_session.py`。
- 新增测试覆盖入口规则：批次未闭合时暂缓、carry 分类、写入后才标记、checkpoint 失败不标记、显示事件在写入之后发出。
- 第二阶段新增 steer 测试，覆盖以下场景：
  - 工具批次进行中到达的 steer，在批次闭合后写入；
  - 最终回答时到达的 steer，继续同一回合；
  - 回合关闭后到达的 steer，开始新回合并给出提示；
  - steer 之后发生压缩，本回合的 carry 提醒不丢失；
  - stop、出错、运行实例替换时，未写入的 steer 退回输入框；
  - 交互等待期间，steer 保持待处理；
  - steer 不建 checkpoint，也不重置计划状态。

  TUI `/steer` 的交互需要在真实终端上验证可行的部分。
- 按 AGENTS.md 运行 `uv run pytest` 和 `uv run ruff check .`；如果改了提醒文案，还要运行 prompt 结构测试和 `scripts/prompt_inventory.py`。
