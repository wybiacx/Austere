# 设计笔记与历史索引

本目录保存构想、已实施方案的推导和一次性实验，**不作为当前行为权威**。
当前行为从[运行时参考](../agent_reference.md)与其专题链接查阅，操作看[用户指南](../user_guide.md)。
下表说明笔记的身份及与现状的关系，不把历史“已实现/未开始”直接当作今天的结论。

## 约定

- 文件名为 `<首次提交日>-<主题>.md`；正文保留创建、最后修改日期，只修引用不改历史成文时间。
- `proposed/` 存提议或部分实施的方案；目录位置不保证其中每个子项仍未实施。
- `planned/` 存已确认、待执行的方案与交接说明；执行前核对代码基线、当前契约和文中阅读清单，目录位置不代表已实施，也不自动授权开始执行。
- 提案应保留充分的问题背景、需求范围、设计理由、候选接口与流程、风险取舍和成功标准。区分设计意图与代码现状，不把某次提交、私有实现或临时限制固化为未来实现前提；实施前重新核对代码并调整方案。
- `implemented/` 保留落地时的理由；实现细节可能已被替换，应沿当前契约链接核对。
- `archived/` 是一次性历史记录。
- `rejected/` 保留被否决的方案及否决原因；正文不改，只在顶部追加否决说明和跳转链接。
- 不追随现代码改写历史正文。状态修正优先写在索引；正文必须提示时，仅追加身份/跳转说明。

## 全部笔记

| 文件 | 身份与当前阅读边界 |
|---|---|
| [future_direction](proposed/2026-06-23-future_direction.md) | 分叉探索、判断 gate 与经验契约的方案。按原始提议阅读，不据此宣布当前能力缺口已逐项核实。 |
| [eval](proposed/2026-06-27-eval.md) | 当时的 Eval 理念与推进路线；不等同于“当前仓库没有任何评估脚本”，也不代表方案已整体落地。 |
| [compact_strategy](proposed/2026-08-01-compact_strategy.md) | 当时的工具结果淘汰方案与状态表；该机制已被 summary-only 替代，当前见[压缩契约](../agent_reference.md#summary-compaction)。 |
| [model_managed_context](proposed/2026-09-17-model_managed_context.md) | 模型管理上下文的讨论提案；context_inspect/context_edit 与 history URI 是提议，不能当作可用工具。写作时的压缩现状也已变化。 |
| [resource_query](proposed/2026-09-19-resource_query.md) | 原始资源问答提议，后按缩小范围实现网页问答；没有通用 query_resource。见[网页问答](../agent_reference.md#web-page-questions-and-cache)。 |
| [quant_tools_requirements](proposed/2026-10-08-quant_tools_requirements.md) | 驱动嵌入需求的 Trader 业务场景（2026-10-12 修订）：职责边界、MCP 工具能力、资产版本、作业通知与实盘确认。工具包归量化应用项目。 |
| [subagent_role_registry](proposed/2026-10-19-subagent_role_registry.md) | 子 agent 角色注册机制提案（2026-10-19）：代码内注册、角色声明风险集合、单一 `subagent` 工具加 `role`、公共 kind 改为 `subagent` 并升级 Host 协议到 2、执行型角色的沙箱与审批策略、旧数据兼容。reviewer 相关决策已撤回待定，另起提案。 |
| [v3_direction](proposed/2026-10-23-v3_direction.md) | V3 架构方向提案（2026-10-23，2026-10-26 修订），未实施：优先服务作者与自有应用，不排斥作为通用框架使用；新顶层包 `austere3` 与 V2 并行、代码完全独立、不兼容旧存档；极简内核，文件与 shell 工具、模型适配器和压缩策略都是内置扩展；SQLite 只追加会话日志作为唯一事实来源，reducer 折叠出类型化状态，条目只在内核入口写入；固定 AgentLoop 拥有回合语义；扩展可改写但不能放行被拒绝的调用，`before_model` 只追加；agent 自改首版到声明层并随回滚撤销；SDK 即会话层，TUI 与 Host 建在其上，手写命令表加一致性测试、单一配置模型、展示逻辑归前端；Host 增加宿主注册工具并提前到 M1；三条多会话兼容规则，Agent Team 不进首版；分叉命令推后、TUI 同步迁移。迁移路线的 M0（宿主注册工具、api 导入边界）已于 2026-10-26 实施。 |
| [message_gateway](rejected/2026-10-10-message_gateway.md) | 已否决（2026-10-11）。把统一注入入口的需求扩展成了投递生命周期协议；其中仍有效的投递约束由 user_role_injection 继承。 |
| [message_gateway 执行方案与交接](rejected/2026-10-10-message_gateway_execution_plan.md) | 已否决（2026-10-11）。持久消息账本、queue／steer 与强制持久存储方案，曾在 feat/message-gateway 分支上实施，未合入 master；重做见 user_role_injection。 |
| [session_hosting_design](rejected/2026-10-10-session_hosting_design.md) | 已否决（2026-10-12）。以尚未开始的 Agent Team 驱动通用多会话托管，并在托管层排队输入、分 A/B 规划跨重启可靠性；改为一会话一进程、前端排队加 steer、只做进程内，见 SDK 与 Host 提案。 |
| [stage0_remote_bash](archived/2026-06-24-stage0_remote_bash.md) | remote-bash 上的 Stage 0 离线验证，作为 future_direction 当时的证据，不作为当前测试报告。 |
| [v2_direction](implemented/2026-05-18-v2_direction.md) | runtime-first 方向及 M0–M6 里程碑史；当前分层见[架构](../v2_architecture.md)。 |
| [austere_resource_architecture](implemented/2026-06-20-austere_resource_architecture.md) | 资源模型设计推导；namespace 已扩展，当前能力与注册条件见[资源契约](../agent_reference.md#resources)。 |
| [sandbox_default_mode_plan](implemented/2026-07-07-sandbox_default_mode_plan.md) | 默认沙箱的演进方案与当时待办；不把整份待办当当前清单。显式/隐式模式、SDK 默认和跨主机恢复见[沙箱契约](../agent_reference.md#sandbox)。 |
| [subagent_design](implemented/2026-07-24-subagent_design.md) | 子 agent v1 设计与取舍；当前只读面、配置继承、后台与恢复见[探索契约](../agent_reference.md#explore)。 |
| [embedded_sdk_requirements](implemented/2026-10-08-embedded_sdk_requirements.md) | 应用嵌入的单会话 SDK 需求与取舍（2026-10-12 修订并实施）：steer、宿主上下文、通知与拉取式唤醒、计划审阅、状态查询、资源路径；开放 steer 推翻了 user_role_injection 中“SDK 不提供 steer”的决定。顶部记录了实施时的差异；当前接口见[SDK 契约](../agent_reference.md#sdk-api)。Host 部分见 austere_host_requirements（已实施）。 |
| [austere_host_requirements](implemented/2026-10-08-austere_host_requirements.md) | 无终端 Host 与跨语言协议的需求与取舍（2026-10-12 修订，2026-10-13 实施）：stdio 上的 JSON-RPC、一会话一进程、协议带 session_id、自动唤醒、交互桥、回滚恢复、生成的 TS 类型，可靠性只做进程内。正文命令名是当时的示例，顶部记录了实施时的差异；当前协议见 [Host 协议](../host_protocol.md)。 |
| [sdk_runtime_capabilities](implemented/2026-10-12-sdk_runtime_capabilities.md) | 把 runtime 已有能力开放给 SDK 的需求与取舍（2026-10-12 实施）：后台 explore 与后台任务列出/终止/事件、显式退出计划、定时提醒、会话中切换模型与强度；新开关默认关闭。顶部记录了现状差异与待定事项结论（含 llm_options 绑定启动模型）；当前接口见[SDK 契约](../agent_reference.md#sdk-api)。Host 协议见 austere_host_requirements（已实施）。 |
| [user_role_injection](implemented/2026-10-11-user_role_injection.md) | 统一 user 角色历史注入入口与进程内 steer（`/steer`，继续同一回合）的设计与取舍，两个阶段均已实施；不含持久化或投递协议。当前注入规则见[上下文与压缩](../agent_reference.md#context-projection-and-compaction)，steer 见[steer 契约](../agent_reference.md#steer)。 |
| [app_core_import_surface](implemented/2026-10-15-app_core_import_surface.md) | 收窄 app 对 core 依赖面的方案（2026-10-15 提议并实施）：app 的普通模块只经 core 包入口导入，深路径只留给装配模块，tools 入口只导出契约；api→core 不收窄。顶部记录了实施时的差异；当前规则见[app 内部结构](../v2_architecture.md#app-internals)。 |

历史文件路径保留，避免破坏源码注释与旧引用；当前文档应自包含，不再反向要求读历史笔记才能理解现行契约。
