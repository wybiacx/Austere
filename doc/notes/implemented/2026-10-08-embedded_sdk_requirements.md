# 应用嵌入通用 SDK 提案

> 创建：2026-10-08。最后修改：2026-10-12（状态改为已实施）。
> 状态：已实施（仅 SDK；Host 见 [Host 提案](../implemented/2026-10-08-austere_host_requirements.md)）。六项缺口在 `feat/embedded-sdk-gaps` 分支完成，[待定事项](#待定事项)已于 2026-10-12 确认。正文保留实施前的需求与理由，不随代码更新；当前契约以[公共 SDK 契约](../../agent_reference.md#sdk-api)为准。
> 实施时确认的决定与差异：计划审阅中，`exit_plan_mode` 上带 feedback 的 deny 视为打回，同一回合继续修改，不受 `on_denied` 影响（原“与其他审批一致”的表述不再成立）；计划需要审阅却没有 `on_approval` 时报配置错误；唤醒为拉取式（`wait_for_wake` 加 `wake` / `wake_stream`），SDK 中可唤醒的来源是宿主通知与 bash 后台任务；SDK 原本已注册 write/update/exit 三个计划工具，只缺 enter 开关。
> 2026-10-12 修订：与需求重新对齐。[会话托管提案](../rejected/2026-10-10-session_hosting_design.md)已否决，嵌入首版改为一会话一进程；新增 steer、外部通知唤醒、计划审阅和资源路径配置等需求。

## 目标与边界

补齐 Austere 的基础能力，使它能方便地嵌入其他应用。宿主应能启动会话、展示执行过程、处理用户交互、补充指示、投递外部通知，并继续已保存的工作，不依赖 CLI、TUI 或 `austere.app` 内部对象。

驱动需求的场景是量化工作台 Trader：应用主体使用 TS，Agent 使用 Python Austere，因子和策略基于 NautilusTrader 编写。SDK 保持业务无关，不引入 Pool、回测或交易概念，也不重写 agent loop。

| 文档 | 负责内容 |
| --- | --- |
| 本文 | 单会话 Python SDK：现有能力、缺口和需求 |
| [Austere Host](../implemented/2026-10-08-austere_host_requirements.md) | 无终端进程、跨语言协议和部署模型，不含业务 |
| [量化项目工具包](../proposed/2026-10-08-quant_tools_requirements.md) | 驱动场景：Trader 的业务工具、资产和作业，归应用项目所有 |

## 现有能力

以下核对于 2026-10-12，入口在 `austere/api/`：

- `Client`：`start` / `close`（幂等）；`ask` / `stream`（prompt、attachments、timeout）；`resume` / `resume_stream`；`request_stop`；`history`；`save_run` / `load_run` / `new_run`；回滚恢复 `rollback_recovery` / `retry_rollback` / `abandon_rollback`。
- `ClientConfig`：工作区、provider 与 model、system prompt、工具模式与审批、沙箱、`mcp_config`、`tool_selection`、`run_store` / `run_store_path`、`memory_enabled`、`autosave`（默认开启）、`env_file`、`read_settings` / `settings_file` 等。
- 事件：`turn_started`、`text_delta`、`text_reset`、`message_completed`、`tool_started`、`tool_output_delta`、`tool_completed`、`retrying`、`turn_finished`。`tool_completed` 携带 `result_text` 和 `filesystem_effect`，宿主可以由此得知工具返回内容和文件改动。
- 交互：`on_approval`、`on_question` 两个异步回调；未提供审批回调时按 headless 规则自动拒绝。

需要遵守的约束：

- 一个 Client 绑定一个 asyncio loop，同一时间只允许一个操作；忙碌时调用抛出 `AustereStateError`，不排队。
- 流上下文退出时会停止并等待当前回合；事件缓冲上限为 1024 条或 8 MiB。
- 事件的 `sequence` 只用于本次执行内的排序，不是持久回放游标。
- `SessionInfo` 描述保存或加载后的状态，不是实时状态。
- 契约允许同一进程中有多个 Client（“并发会话用不同 Client”），但仓库中没有同进程多 Client 的测试。

已在 runtime 或 `AgentSession` 中实现、但 SDK 未开放的能力：

- steer：`AgentSession.accept_steer` / `take_returned_steers`，见 [steer](../../agent_reference.md#steer)。
- 空闲唤醒：通知源登记 `NoticeSource`、`AgentSession.notify_wake`、`begin_wake_turn`，见[后台通知](../../agent_reference.md#background-work)。SDK 不开启唤醒，SDK 内后台任务完成后也不会自动开启回合。
- 计划模式：计划审阅以 `exit_plan_mode` 的工具审批进行流转，审批预览携带计划文件全文，SDK 原样转为 `ApprovalRequest.preview`；`ApprovalDecision` 可以附带反馈，拒绝即打回修改。headless 装配默认 `plan_mode_tool=False`，`ClientConfig` 未开放这个开关，`Client` 也没有 `submit_plan`。
- memory 根目录：runtime 支持 `memory_root`，`ClientConfig` 未开放。

## 缺口与需求

### 运行状态查询

现状：宿主只能从事件流推断会话状态。

需求：提供同步的状态查询，至少区分空闲、运行中、等待交互和需要恢复处理；结束原因与能否继续另行表达。Host 的状态查询以此为来源，不从日志或事件文本推断。

### steer

现状：2026-10-11 决定 SDK 不提供 steer（见 [steer](../../agent_reference.md#steer)）。

需求：SDK 开放 steer，**推翻上述决定**。理由：嵌入场景下，Agent 忙碌时的新输入由前端自行排队；前端还需要一个“把这句话补充给当前回合”的入口。如果改由 Python 侧排队，取消和确认排队项的复杂度会转移到协议里。

约束：语义沿用 `AgentSession`，返回 `accepted` / `closed` / `no_turn`，后两种由宿主作为新消息发送；回合结束后仍未送达的文本必须交还宿主（对应 `take_returned_steers`）。首版只支持文本。

### 结构化宿主上下文

现状：`ask` / `stream` 只接受 prompt 和 attachments。宿主把当前项目、选中资产或代码片段拼进 prompt 后，历史里的用户消息和附带上下文无法区分，重放时界面只能自行解析。

需求：`ask` / `stream` 接受上下文项，每项包含标签、文本内容和可选的业务引用。业务引用是宿主定义的字符串，SDK 不解析。

约束：

- 写入点复用统一注入入口 `inject_user_message`（见[上下文与压缩](../../agent_reference.md#context-projection-and-compaction)），以 history 元数据标记上下文部分。
- 模型看到统一格式；`history()` 和重放时把正文与上下文分开返回。
- 上下文与正文同样以用户角色进入历史，不提升为系统指令。
- 首版只做文本。

### 外部通知与空闲唤醒

现状：runtime 已有通用机制。带 `has_pending` 的通知源可以在空闲时开启唤醒回合；回合运行中的通知在下一个注入点写入，不打断当前回合。SDK 没有投递入口，也没有唤醒。

需求：

1. 通知投递入口：宿主投递一条外部通知（来源标签和文本），登记为通知源。回合运行中，通知在下一个注入点写入；空闲时可以唤醒 Agent。
2. 唤醒回合的观察入口：唤醒回合不是由 `stream()` 发起的，宿主需要有办法取得它的事件流和结果。

约束：

- 复用现有通知源和唤醒路径，不新增平行的投递路径。
- 通知只在进程内等待投递，进程退出即丢失。外部作业的真实状态由宿主的业务服务保存，Agent 可以重新查询。
- 通知是外部信息，不等同于用户授权。
- 哪些事件需要通知、通知哪个会话，由宿主决定。

### 计划审阅

现状：审阅本身已经可以经 `on_approval` 完成，计划内容、批准和带反馈的打回都已具备（见“现有能力”）。缺口有两处：

- 无法进入计划模式：Agent 不能自主进入，宿主也不能主动发起计划回合。
- `approval="auto"` 会自动批准 `exit_plan_mode`（`build_default_tool_policy` 中的 `plan_exit_requires_review` 规则配合 auto 审批）。宿主为了少弹审批而选择 auto 时，计划审阅会被静默跳过。这一行为源于早期 eval 的设定，并非嵌入场景的需要。

需求：

- `ClientConfig` 开放 Agent 自主进入计划模式的开关；`Client` 提供宿主主动发起计划回合的入口，对应 `AgentSession.submit_plan`。
- `ClientConfig` 增加独立开关，决定 auto 审批下是否仍审阅计划，**默认不跳过**：即使审批为 auto，`exit_plan_mode` 仍交给 `on_approval`。本提案只定 SDK 的开关和默认值；CLI/TUI 与 eval 的 auto 语义是否调整，留待之后处理 eval 时再定。

约束：

- 复用 `on_approval`，不新增专门的回调；审阅的批准、拒绝和反馈语义与其他审批一致。
- SDK 不为计划审阅增加类型标记；宿主按工具名 `exit_plan_mode` 识别，Host 的映射见[交互桥](../implemented/2026-10-08-austere_host_requirements.md#交互桥)。

### 资源路径配置

现状：

| 命名空间 | 存储位置 | SDK 能否指定 |
| --- | --- | --- |
| `austere://plans`、`subagent`、`web`、`tool-output` | `<runs_root>/<run_id>/` 下 | 通过 `run_store_path` 间接指定，默认 `~/.austere` |
| `austere://memory` | 默认 `~/.austere/memory` | 不能，只能用 `memory_enabled` 整体关闭 |
| `austere://skills`（全局） | 固定为 `~/.austere/skills` | 不能 |

需求：

- `ClientConfig` 提供一个总根目录，替代 `~/.austere`，各命名空间默认跟随它。
- 可以逐项覆盖 runs 和 memory 的根目录。
- skills 接受多个目录，以便应用提供自带的 skills。
- 用户设置文件继续由 `read_settings` / `settings_file` 控制。

## 不在本提案范围

- 多会话管理：首版一会话一进程，见 [Host 部署模型](../implemented/2026-10-08-austere_host_requirements.md#deployment)。需要一进程多会话时，在 `austere/api/sessions.py` 新增公开模块，届时另行提案。
- 产物事件：业务产物由宿主自己的业务服务创建，并由它刷新界面；聊天展示使用 `tool_completed` 已有的 `result_text` 和 `filesystem_effect`。
- 进程内 Python 工具注册：首版业务工具经 MCP 接入，出现 Python 宿主时再提。
- 跨重启可靠受理：只做进程内。出现无人值守触发场景（定时任务、webhook 等提交方不在场的情况）时再单独提案。

## 成功标准与验证关注

- Host 只通过公共接口就能完成会话驱动、状态查询、steer、通知唤醒、计划审阅和交互，不访问 `austere.app` 内部对象。
- 宿主上下文确实送达模型，并在历史和重放中与正文可区分。
- 默认配置下，审批设为 auto 时计划审阅仍然交给宿主；关闭该开关后才自动批准。
- 指定总根目录且不读取用户设置时，Agent 不读写 `~/.austere` 下的内容。
- 新增行为有 SDK 测试覆盖，既有调用方保持兼容；公共契约写入 [SDK 契约](../../agent_reference.md#sdk-api)。

## 待定事项

- 状态查询和唤醒观察入口的具体类型与方法名。
- 上下文项的 history 元数据格式，以及模型看到的呈现格式。
- SDK 内 bash、explore 等后台任务完成时，是否同时开启唤醒。
- 开启计划模式但未提供 `on_approval` 时的行为：按现有 headless 规则，`exit_plan_mode` 会被拒绝，计划永远无法通过。
