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
- `archived/` 是一次性历史记录；将来确需记录被否决方案时再建 `rejected/`。
- 不追随现代码改写历史正文。状态修正优先写在索引；正文必须提示时，仅追加身份/跳转说明。

## 全部笔记

| 文件 | 身份与当前阅读边界 |
|---|---|
| [future_direction](proposed/2026-06-23-future_direction.md) | 分叉探索、判断 gate 与经验契约的方案。按原始提议阅读，不据此宣布当前能力缺口已逐项核实。 |
| [eval](proposed/2026-06-27-eval.md) | 当时的 Eval 理念与推进路线；不等同于“当前仓库没有任何评估脚本”，也不代表方案已整体落地。 |
| [compact_strategy](proposed/2026-08-01-compact_strategy.md) | 当时的工具结果淘汰方案与状态表；该机制已被 summary-only 替代，当前见[压缩契约](../agent_reference.md#summary-compaction)。 |
| [model_managed_context](proposed/2026-09-17-model_managed_context.md) | 模型管理上下文的讨论提案；context_inspect/context_edit 与 history URI 是提议，不能当作可用工具。写作时的压缩现状也已变化。 |
| [resource_query](proposed/2026-09-19-resource_query.md) | 原始资源问答提议，后按缩小范围实现网页问答；没有通用 query_resource。见[网页问答](../agent_reference.md#web-page-questions-and-cache)。 |
| [embedded_sdk_requirements](proposed/2026-10-08-embedded_sdk_requirements.md) | 应用嵌入 SDK 的需求、设计取向、边界与成功标准；实施时重新核对公共能力缺口。 |
| [austere_host_requirements](proposed/2026-10-08-austere_host_requirements.md) | TS/Python 接入的候选架构、协议能力、交互流程与部署取舍；不绑定具体实现版本。 |
| [quant_tools_requirements](proposed/2026-10-08-quant_tools_requirements.md) | Trader 工具能力、资产版本、长任务、权限和结果管理的业务提案。 |
| [session_hosting_design](proposed/2026-10-10-session_hosting_design.md) | Trader 与 Agent Team 共用托管的推荐设计；保留 A/B 范围、候选接口、关键流程与成功标准，实施时适配代码现状。 |
| [message_gateway](proposed/2026-10-10-message_gateway.md) | 单 Agent 消息接收与投递机制提案；区分通知、状态投影、交互和控制，保留唤醒、消费确认、历史替换及持久化边界，不代表已实现。 |
| [message_gateway 执行方案与交接](planned/2026-10-10-message_gateway.md) | 已确认、尚未开始实施的持久消息网关方案；覆盖用户请求、queue／steer、来源通知、恢复与兼容性调整，附执行前文档／代码阅读清单、代码基线及验证入口。 |
| [stage0_remote_bash](archived/2026-06-24-stage0_remote_bash.md) | remote-bash 上的 Stage 0 离线验证，作为 future_direction 当时的证据，不作为当前测试报告。 |
| [v2_direction](implemented/2026-05-18-v2_direction.md) | runtime-first 方向及 M0–M6 里程碑史；当前分层见[架构](../v2_architecture.md)。 |
| [austere_resource_architecture](implemented/2026-06-20-austere_resource_architecture.md) | 资源模型设计推导；namespace 已扩展，当前能力与注册条件见[资源契约](../agent_reference.md#resources)。 |
| [sandbox_default_mode_plan](implemented/2026-07-07-sandbox_default_mode_plan.md) | 默认沙箱的演进方案与当时待办；不把整份待办当当前清单。显式/隐式模式、SDK 默认和跨主机恢复见[沙箱契约](../agent_reference.md#sandbox)。 |
| [subagent_design](implemented/2026-07-24-subagent_design.md) | 子 agent v1 设计与取舍；当前只读面、配置继承、后台与恢复见[探索契约](../agent_reference.md#explore)。 |

历史文件路径保留，避免破坏源码注释与旧引用；当前文档应自包含，不再反向要求读历史笔记才能理解现行契约。
