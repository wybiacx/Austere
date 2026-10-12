# SDK 运行时能力开放提案

> 创建：2026-10-12。最后修改：2026-10-12（状态改为已实施）。
> 状态：已实施（仅 SDK；Host 见 [Host 提案](../implemented/2026-10-08-austere_host_requirements.md)）。四项能力在 `feat/sdk-runtime-capabilities` 分支逐项完成。正文保留实施前的需求与理由，不随代码更新；当前契约以[公共 SDK 契约](../../agent_reference.md#sdk-api)为准，入口为[后台任务](../../agent_reference.md#sdk-background-tasks)、[计划审阅](../../agent_reference.md#sdk-plan-review)、[唤醒与提醒](../../agent_reference.md#sdk-wake)、[模型切换](../../agent_reference.md#sdk-model-switching)。
> 实施前重新核对“现状”的差异：子代理面板行包含已结束的记录，SDK 列表另行筛出运行中的任务；bash 后台注册表是进程级的，关闭时只能按 run 归属结束；完成通知事件不覆盖 Agent 自行终止和 `bash_output` 读到退出；后台启动结果自带任务 ID，“开始”事件无需新增 runtime 发出点；SDK 原先未构造 `ModelSelection`，也未把运行时覆盖和 `parent_selection` 接入。
> [待定事项](#待定事项)的结论（2026-10-12 确认）：(1) “开始”由 SDK 在发起后台任务的工具调用完成时派生，“结束”表示 Agent 已得知结束（完成通知、宿主终止、Agent 自行终止、`bash_output` 读到退出），只在活动回合的流里出现，以列表为准；(2) 终止只覆盖 bash 与后台子代理，成功后触发唤醒检查；(3) `Client.close()` 结束本 Client 回合所用 run 拥有的 bash 任务，`runtime.close()` 与 CLI 不变；(4) 首版不提供宿主管理提醒的接口；(5) `llm_options` 绑定启动模型，切回时先合并再应用强度补丁，自定义候选沿用 `settings_file`，`read_settings=False` 时只有内置候选；(6) 命名见 SDK 契约，公共种类为 `shell` / `explore`。
> 前置：[应用嵌入 SDK 提案](../implemented/2026-10-08-embedded_sdk_requirements.md)已实施（steer、宿主上下文、通知与拉取式唤醒、计划审阅、状态查询、资源路径）。本文沿用其约束，不重新讨论。

## 目标与边界

把 runtime 和 `AgentSession` 已有、但公共 SDK 尚未开放的运行时能力接出来，让宿主（首先是 [Austere Host](../implemented/2026-10-08-austere_host_requirements.md)）能像 TUI 一样管理后台工作、退出计划和切换模型。

沿用的约束：一会话一进程；不在 Python 侧排队；只保证进程内可靠；不重写 agent loop；宿主只经公共接口，不访问 `austere.app` 内部对象。

按优先级分为四项，每项可独立交付：

1. 后台 explore，以及宿主列出和终止后台任务
2. 显式退出计划模式
3. 定时提醒
4. 会话中切换模型与推理强度

## 现状

以下核对于 2026-10-12。

### 后台任务

- **bash 后台任务已对 SDK 中的模型开放**：`bash` 的 `run_in_background`、`bash_output`、`bash_kill` 无开关、恒注册（`core/tools/assembly/first_party.py`、`shell/provider.py`）。缺的是宿主侧接口。
- **后台 explore 未开放**：`subagent_background` 在 `AgentRuntimeV2` 和 `HeadlessRuntimeConfig` 中默认 False，`ClientConfig` 没有这个字段。开启后 explore 多出 `run_in_background` 参数（默认 True），并注册 `subagent_kill`；并发上限默认 8，超限直接报错，不排队。runtime 关闭时取消运行中的子代理，最多等待 5 秒。
- **宿主侧列出与终止**：会话层有 `AgentSession.kill_background_task(kind, task_id)`，`kind` 为 `"shell"` 或 `"subagent"`；回合运行中也允许调用，成功后写入终止通知并触发唤醒检查。列出只有 TUI 用的视图构造函数（`app/views.py` 的 `build_shell_task_rows` 和 `build_subagent_panel_rows`），只包含运行中的任务，`AgentSession` 上没有对应方法。SDK 两者都没有。
- **关闭行为**：`Client.close()` 不结束 bash 后台进程（runtime 关闭路径没有 shell 注册表的 shutdown），进程退出时由 `atexit` 清理。子代理在 runtime 关闭时被取消。
- **事件**：
  - 没有“任务开始”的 runtime 事件。bash 后台启动不发事件；子代理启动只有 `SUBAGENT_PROGRESS`，它经注册表的 progress listener 直接送出，不经 `on_event`，也不持久化。
  - “结束”类事件（`BACKGROUND_TASK_NOTIFIED`、`SUBAGENT_TASK_NOTIFIED`、`BACKGROUND_TASK_KILLED`）在通知写入历史时发出，表示“Agent 已看到”，不是“进程已退出”。
  - SDK 流目前不投影上述任何事件。

### 计划模式

- `AgentSession.exit_plan_mode()`：未处于计划模式时返回 `noop`；有活动回合、正在切换模型或有未完成回滚时返回 `blocked`；成功后清除计划状态，生成“计划已关闭”提醒（不等于批准），并写 checkpoint。SDK 只能经 `exit_plan_mode` 审批退出计划，没有宿主主动退出的入口。

### 定时提醒

- `reminder_tools` 只在 `AgentRuntimeV2` 上有，默认 False，只有 CLI 会打开；`HeadlessRuntimeConfig` 和 `ClientConfig` 都没有这个字段。开启后注册 `reminder_create`、`reminder_list`、`reminder_cancel` 三个工具，到期时经通知源 `scheduled_reminders` 送达，可以唤醒。
- 计时器只在进程内有效：加载 run 时把有效的提醒标为作废，不恢复计时器；回滚同样作废。

### 模型切换

- `AgentSession.set_model(provider, model, option="default")` 统一处理换模型和换推理强度（TUI 的 `/effort` 用当前模型加新 option 调用它）。它先准备再提交：准备失败不改变 runtime。拒绝码包括推理强度不可用、图片不兼容、上下文预算不足。只允许在空闲、没有待执行工具调用、没有可续跑中断时切换；在推理参数被远端拒绝后，同一模型可以只改推理强度来修复，再显式续跑。
- 候选列表和可选强度来自 `ModelSelection`（`models_view`、`reasoning_options_view`）。`ModelSelection` 依据设置文件中的 provider 和 model 目录；没有设置文件时只有内置的 DeepSeek 和 OpenRouter。
- **与 SDK 的冲突**：SDK 不构造 `ModelSelection`。`ModelSelection` 不接受 `llm_options`，切换后经 `resolve_config` 重新解析，SDK 原先合并的 `llm_options` 会丢失。`read_settings=False` 的嵌入方式只有内置候选。
- 当前模型和强度只在 `SessionStatus` 中以展示文本出现，`ClientStatus` 没有。

## 缺口与需求

### 1. 后台 explore 与后台任务管理

需求：

- `ClientConfig` 增加开启后台 explore 的开关，**默认关闭**。一次性 `austere.ask()` 中开启时报配置错误：它结束时会取消后台任务，结果不可预期。
- `Client` 提供后台任务的列出方法，覆盖 bash 后台任务和后台子代理。返回结构化的快照（种类、任务 ID、描述、状态、已运行时长等），不暴露 TUI 视图类型。
- `Client` 提供终止方法，语义沿用 `AgentSession.kill_background_task`：回合运行中也可调用；终止后 Agent 会收到终止通知；结果区分已终止、已结束无需终止、找不到。
- 流中发出任务开始和结束事件，供宿主刷新界面，见[待定事项](#待定事项)中关于事件语义的条目。

约束：

- 复用现有注册表、通知源和唤醒路径，不新增平行的任务跟踪。
- 种类的公共命名与会话层的 `"shell"` / `"subagent"` 之间的映射在 SDK 内完成。
- 关闭语义写入契约：`Client.close()` 取消后台子代理；bash 后台进程是否同时结束需要明确（见待定事项）。

### 2. 显式退出计划模式

需求：`Client` 提供退出计划模式的方法，对应 `AgentSession.exit_plan_mode()`。**只在空闲时调用**；回合进行中抛 `AustereStateError`，宿主先 stop 再退出。不在计划模式时视为无操作，不报错。

约束：退出不等于批准计划；`ClientStatus.plan_mode` 随之变化。

### 3. 定时提醒

需求：`ClientConfig` 增加开启提醒工具的开关，**默认关闭**；一次性 `austere.ask()` 中开启时报配置错误。提醒到期后经现有通知源送达，能触发拉取式唤醒；回合运行中在下一个注入点写入。

约束：只在进程内有效，与“只做进程内可靠性”一致；重启或加载 run 后作废并通知 Agent，沿用现有实现。宿主是否需要直接查看或取消提醒，见待定事项。

### 4. 会话中切换模型与推理强度

需求：

- `Client` 提供切换方法，同时覆盖模型和推理强度，对应 `AgentSession.set_model`。**只在空闲时切换**，忙碌时抛 `AustereStateError`；准备阶段的拒绝以结构化结果或错误返回，不改变当前模型。
- `Client` 提供候选模型与可选强度的查询，供宿主展示选项。
- `ClientStatus` 增加当前模型与强度。

约束：沿用会话层的“准备后提交”事务和拒绝恢复；不在 SDK 内重复实现解析逻辑。与 `llm_options` 和 `read_settings=False` 的冲突见待定事项，必须先解决再实施。

## 不在本提案范围

- 手动压缩、发起新的文件回滚、删除存档：等有实际需求再提。回滚涉及文件副作用，需要单独评估。
- 运行中切换审批模式、“批准并改为 auto_edits”：属于 TUI 的交互便利。
- 跨重启的后台任务或提醒恢复。
- Host 的协议实现。对应命令的需求已补入 [Host 提案](../implemented/2026-10-08-austere_host_requirements.md#命令与事件)：任务列出与终止、任务开始和结束事件、退出计划、切换模型、查询候选。

## 成功标准与验证关注

- 宿主只经公共接口就能看到和终止后台任务、退出计划、使用定时提醒、切换模型与强度。
- 默认配置下 SDK 行为不变：新开关全部默认关闭，既有调用方兼容。
- 后台任务完成、被终止和提醒到期都能经 `wait_for_wake()` 唤醒，并且只送达一次。
- 切换被拒绝时当前模型与历史不变；切换后新回合使用新模型。
- 新增行为有 SDK 测试；公共契约写入 [SDK 契约](../../agent_reference.md#sdk-api)。

## 待定事项

已对齐（2026-10-12）：后台 explore 与提醒默认关闭、一次性 `ask()` 开启时报错；后台任务提供查询接口加流事件；退出计划只在空闲时调用；模型与强度都开放、只在空闲时切换、沿用会话层事务。

仍待确认（附推荐）：

1. **任务事件的语义**。推荐：
   - “开始”事件在 bash 或 explore 后台启动时发出，需要新增发出点，不复用 live-only 的 `SUBAGENT_PROGRESS`。
   - “结束”事件沿用现有通知事件，含义明确为“通知已送达 Agent”。
   - 事件只在活动回合的流里出现；空闲时任务结束，由 `wait_for_wake()` 和列表查询得知。
2. **终止范围与唤醒**。推荐只覆盖 bash 后台任务和后台子代理；终止成功后触发唤醒检查，与 TUI 一致。
3. **`Client.close()` 是否结束 bash 后台进程**。推荐结束：宿主关闭会话后不应留下无主进程。这会改变 runtime 关闭路径，需要确认不影响 CLI 的现有行为。
4. **宿主是否直接管理提醒**。推荐首版不提供：提醒由 Agent 通过工具管理，宿主只经唤醒得知；有界面需求时再加列出和取消。
5. **模型切换与 `llm_options` / `read_settings=False` 的冲突**。候选方案：
   - (a) 只允许在设置文件提供的目录内切换，`llm_options` 在切换后丢弃并写进契约。
   - (b) `ModelSelection` 支持随选择携带 `llm_options`，切换时重新合并。
   - (c) 允许宿主用显式配置构造候选目录，不依赖设置文件。
   推荐 (b) 加 (c)：嵌入方通常 `read_settings=False`，(a) 对它几乎不可用。具体形态实施前再定。
6. **方法与类型命名**，以及列表快照的字段：实施计划阶段确定。
