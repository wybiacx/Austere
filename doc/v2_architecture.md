# Austere 分层架构

本文是当前架构的地图：说明职责、依赖方向与关键数据流，不重复参数表和完整状态机。
修改某一机制时，再沿链接读取[开发与运行时参考](agent_reference.md)的对应章节。
文件名保留 `v2_architecture.md` 以兼容已有引用，不表示只描述某个历史发行版。

<a id="layers"></a>
## 分层

```text
austere/host  无终端 Host（JSON-RPC），只依赖公共 SDK
     │
     ▼
austere/api   公共 Python SDK：ClientConfig / ask / Client / 结果与事件
     │        （也直接使用 core 类型）
     ▼
austere/app   CLI、REPL、装配、AgentSession、ports、view models
     │                         ▲
     ▼                         │ typed events / views / interactions / app.frontend
austere/core                 austere/tui（终端适配器）
```

依赖只沿图中箭头方向，由 `tests/integration/test_layer_boundaries.py` 按层检查（包括函数内延迟导入）：
core 不导入其他顶层包；app 导入 core 与 `austere.logging`；api 导入 app 与 core；tui 只导入 app；
host 只导入 api。只有 `app/cli.py` 构造 TerminalAdapter，是 app 中唯一导入 TUI 的模块；其余 app 依赖
RunEventSink、UserInteractionPort。TUI 需要的 core 名称只经 `app/frontend.py` 转出，
新增前先加到该模块；TUI 不直接读取 runtime/history/provider/store。
SDK 复用 app 装配与 session，不要求用户自行拼装 core；回合结果的推导（最终回答、工具调用、
结局）在 `app/turn_outcome.py`，SDK 只把它映射为公开类型。

<a id="app-internals"></a>
### app 内部结构

- 运行时 `app/runtime/`：`AgentRuntimeV2`（`core.py`）只组合服务并委托，公共方法与只读属性是 session、
  runners、views、SDK 与 CLI 的使用面。状态归各服务独占：`options`（构造参数）、`state`（当前 run 与共享
  存储）、`notices`、`models`、`workspace`、`tooling`、`persistence`、`recovery`、`rollback`、
  `reminders`、`task_control`、`turns`；清空、加载与回滚安装的有序步骤在 `lifecycle.py`。服务之间按构造
  顺序显式传依赖，不持有门面。
- app 自有的 RunState 键（恢复图、回滚放弃审计）只在 `app/runtime/run_keys.py` 写入；core 定义的字段与键
  经 `austere.core.runtime` 的状态迁移函数修改（`interrupts`、`turn_state`、`compaction_state`、
  `tool_recovery`、`human`、`plan`）。
- CLI 与 headless 共用 `app/factory.py` 的 `resolve_model_setup` / `assemble_runtime`；斜杠命令表与参数
  解析在 `app/commands.py`，REPL 与 TUI 的补全、帮助都取自它；回放视图在 `app/replay.py`。
- app 的普通模块只从 core 的**包入口**导入，且只导入入口 `__all__` 声明的名称，`__all__` 就是上层依赖的面；
  只有装配模块（`app/cli.py`、`app/factory.py`、`app/runtime/core.py`、`models.py`、`tooling.py`）可直接导入
  core 的叶子模块。入口可以把子模块声明为命名空间（目前是 `core.runtime` 的 `rollback` 与 shell 的
  `background`）：上层在调用时经模块属性取函数，对该模块的 patch 因此作用于所有调用方。
  `austere.core.tools` 入口只导出契约，具体工具在各自的 `tools.implementations.<tool>` 包入口。

以上结构约束同样由 `tests/integration/test_layer_boundaries.py` 检查：服务模块不引用 `AgentRuntimeV2`；
app 不访问其他对象的私有属性；app 与 api 不直接写 RunState 字段或 data 键（`run_keys.py` 除外）；
装配模块之外不导入 core 叶子模块，且只导入 core 包入口 `__all__` 声明的名称。

| core 包 | 职责 | 不承担什么 |
|---|---|---|
| agents | 装配预置 graph | 不运行主循环 |
| orchestration | Graph / Node / GraphEngine，执行和记录 Step | 不拥有 UI 或独立工具策略 |
| runtime | Run / RunState / Event、中断、rollback、RunState 状态迁移函数 | 不认识终端按键 |
| persistence | 快照、checkpoint、SQLite、journal 与存储 | 不序列化活的 LLM/工具实例或 callable |
| prompts | 静态 catalog、profiles、组装 | 不读取工作区文件 |
| instructions | 环境/项目/记忆指令归一化 | 不把外部指导升级成框架权限 |
| context | history 到 ContextWindow 的投影、估算 | 不执行 LLM 摘要 |
| llm | provider-neutral 消息、适配、路由、共享重试 | 不决定 UI 展示 |
| tools | schema、风险、策略、审批、调用、结果与审计 | 不由各节点再实现一套审批 |
| resources | `austere://` namespace/capability/scope 解析 | 不把 URI 当 shell 路径 |
| artifacts | 产物与引用 | 不等同于聊天展示状态 |
| skills | 发现与按需加载技能 | 不扩大工具权限 |

配置解析集中在 `app/config.py` / `settings_file.py`，CLI 与 headless 的运行时装配在 `app/factory.py`。
格式、优先级和模板见 [setting.json](setting_json/README.md)。

## Run 数据流

```text
用户输入 → AgentSession → HistoryStore → GraphEngine
  → ContextBuilder.build() → Node.run() → NodeResult
  → history / artifacts / Step / events / checkpoint
```

RunState.current_node 是恢复位置；pending_tool_calls 是 LLM 到工具节点的批次契约。
NodeResult.message_metadata 附到现有历史消息，不另造消息系统。
普通最终回答进入 human pause（done=False），等待新输入，不是图完成。
停止是 UI-neutral runtime 状态；瞬态 stop 信号不持久化，取消原因用于恢复闭合 pending calls。
详见[图、状态与回合](agent_reference.md#current-graphs)。

## Prompt 层

PromptAssembler 按有序层输出 LLMMessage，AdaptiveHistoryBuilder 将它与摘要、历史和工具结果投影
为 ContextWindow；wire shape 只在 provider adapter 生成。react/explorer 是常驻 profile，
用户 persona 经 custom_profile 替换主角色但保留框架契约。

项目 AGENTS、memory 和 skills manifest 按来源加入；工具指导随实际列表裁剪。
普通回合保持静态指令前缀，resume/rollback 按当前环境刷新。构造、校验、来源与刷新规则见
[Prompt 与指令](agent_reference.md#prompt-and-instructions)，文案政策见 [Prompt 治理](prompt_governance.md)。

## ReAct graph

```text
gate -> [llm | compact]
llm -> [tools | human | gate]
tools -> [human | gate]
compact -> gate
human -> gate

手动 /compact：compact -> human
```

gate/llm/compact 共用主 builder；自动压缩以校准上下文估算触发，手动压缩立即进入摘要。
SummarizeNode 复用主请求并追加任务，不再淘汰大工具结果或分批摘要；成功后投影最新 summary + tail，
原历史仍保留。正文为空的退化 LLM 回复走有界重试，审批取消回 human。
预算、图片、错误和校准边界见[上下文](agent_reference.md#context-projection-and-compaction)。

## Plan mode

计划是持久 run-state 阶段，不是子图或权限档位。进入/退出不更换 system、工具列表或工具指导，
通过追加真实历史提醒改变当前交付目标。专用工具维护会话指针选定的命名计划文件，
exit_plan_mode 的普通工具审批承担计划审阅；显式退出不等于批准执行。
详细状态、幂等进入、文件门与崩溃恢复见[计划模式](agent_reference.md#plan-mode)。

## LLM 和 tool call 数据流

```text
LLM stream → ToolCall → pending_tool_calls → ToolNode
  → ToolInvocation → ToolExecutor.execute()
  → PolicySet → approval（如需）→ provider.invoke()
  → ToolExecutionOutcome → ToolObservation → history / artifacts
  → 下一次 ContextBuilder 投影
```

LLMNode 不持有 executor，ToolNode 不实现策略；工具层审计适配为 runtime Event。
流重试由共享 helper 唯一决定，provider 只正规化错误；消费者收到 retry_reset 必须清空失败尝试。
模型切换只替换 LLM/router 与相关配置，不重启工具/MCP/registry。
详见 [LLM 契约](agent_reference.md#llm-layer)。

## Tool policy

ToolExecutor 是唯一策略入口。PolicySet 决定 allow/deny/require approval；审批模式属于策略而非 UI。
manual 走人工、auto_edits 可审查执行命令、auto 自动批准；明确 DENY 与用户问题协议不被 auto 绕过。
用户记忆的 bash 前缀是独立 ALLOW 规则，不等同于 reviewer 结果。

工具裁剪在 listing 层，使未选工具不进入模型；计划文件工具有受状态门控的特殊保留，explorer 则结构性省略。
UI-only display_diff/display_metadata 与会投影的 provider_metadata 必须分开。
详见[工具与审批](agent_reference.md#tools--mcp-details)。

## MCP Provider

仅显式配置启用，支持 stdio、streamable-http 与 legacy sse。
CompositeToolProvider 合并第一方、MCP 与应用注册的工具（SDK `Client(tools=)`、Host `session.open.host_tools`，
经 `extra_tool_providers` 装配），工具重名启动失败。外部服务生命周期归 provider，
headless/SDK 同样必须正确 close。配置操作见 [config/README.md](../config/README.md)，
宿主工具契约见[宿主工具](agent_reference.md#sdk-host-tools)。

## First-party Providers

第一方工具按 contracts / flow / providers / implementations / assembly 分工。
文件系统范围由统一 paths resolver 判断；只读 Git 与 filesystem 共用 containment primitives，
explorer 额外限制发现的仓库根。bash/shell 是 OS 进程执行，不能把其沙箱保证套给进程内文件工具。

web_fetch 是独立 reader 对单页问题回答；后台 shell、explore、提醒共用通知 drain，展示只能 peek。
各工具的风险、输出和取消边界见[工具](agent_reference.md#tools--mcp-details)与
[后台工作](agent_reference.md#background-work)，无需在架构总览复制全部 schema。

## Artifacts

Artifact/ArtifactRef 分离大载荷与消息引用。图片在发送时物化，历史字节预算与 token 估算独立；
工具图片和用户附件共享产物链路，但视觉能力门控不同。详见[历史图片](agent_reference.md#historical-images)。

## Resources

AustereResourceResolver 当前支持 tool-output、web、memory、plans、subagent、skills。
handler 按对应 store/registry 条件注册，能力和作用域由各 handler 定义；不保证所有运行时都有全部 namespace。
当前能力表位于[资源章节](agent_reference.md#resources)，不再依赖历史设计笔记解释当前 scope。

## Memory

Markdown 持久记忆经普通文件工具与受控 URI 访问，项目 identity 通常取 Git 根。
启用时只注入索引与指定偏好片段，具体内容按需读取，写入需用户明确要求。
关闭时同时去掉资源与指令。详见 [Memory](agent_reference.md#memory)。

## Skills

name/description 用于发现，正文按需加载。project > global > built-in；资源 URI 解析 live registry，
不从被覆盖版本补文件。脚本另提供真实执行路径，仍走普通执行策略。
研究图是便携 skill 与工作区文件，不是 RunState 的新子系统。
详见 [Skills](agent_reference.md#skills) 与[研究图](research_graph.md)。

## 子 Agent（explore）

app 注入 SubagentExecutor，core 不依赖 CLI。子 runtime 只收 TASK 与 OUTPUT CONTRACT，
以独立只读工具面收集事实；评价/诊断/验收留给主 agent。
后台能力由前端消费能力门控，公共 SDK 默认同步；答案可持久化，活 task 不跨恢复。
详见[探索契约](agent_reference.md#explore)。

## Persistence

SQLite root DB 仅索引，run DB 保存实体、恢复投影和 journal，大产物另存。
node-boundary autosave 与 rollback checkpoint 分开；快照 schema v6，实时事件不持久化，
默认 store 对其他事件也应用 durable 白名单。

journal 是工具崩溃恢复事实源，已 started 的未知调用不能盲重试。
精确文件 rollback 仅限第一方 write_file/update_file 的工作区 mutation，不承诺撤销 shell/网络操作。
详见[持久化](agent_reference.md#persistence-details)。

## TUI event 策略

AgentSession 拥有 sink 的 reset/on_event/flush 生命周期，runner 只接受 raw callback。
TURN_FINISHED 表示本轮结束，不一定已空闲，也不能代替 flush 关流。
事件/交互/view 是前端边界；公共 SDK 是其受控投影，不原样转发内部 Event。

交互式 TTY 使用单个全屏 Application，transcript 只保存可重排的展示源，不是运行历史。
模态共用输入读取者，非 TTY 保留文本输出。
接入与 payload 见[前端文档](frontend_integration.md)，终端专属规则见 [TUI 契约](tui_contract.md)。

## Bash sandbox

Seatbelt/bwrap 约束写入，不隔离网络或全文件系统读取；host 不隔离。
CLI 显式 sandbox 无后端失败；Linux/macOS 隐式默认可提示后降级 host，Windows/SDK 默认 host。
Git metadata 在支持的布局中只读，额外可写根不扩大 filesystem 工具范围。
单次 sandbox=false 是新的 DANGEROUS 调用，不由 harness 偷改参数重试。

### 命令 blocklist

硬拒绝宿主级危险命令及部分根删除模式，不声称完整识别任意 shell 程序。
安全 reviewer 只是减少审批摩擦，不能当机械安全边界。
后端差异、symlink 布局、环境、escape、auto 模式与其他剩余限制见[沙箱契约](agent_reference.md#sandbox)。

## Windows shell toolset

Windows 使用 shell/output/kill 工具族而非 bash。生命周期、策略与审计接口共享，
命令语法和进程清理按平台实现；不能把 macOS/Linux 测试通过写成 Windows 已验证。

## 已知限制

- 当前资源、模板和实验笔记不代表有通用远程资源查询、Web 服务或自主研究调度器。
- OS 写围栏不提供网络、进程资源或秘密读取隔离；auto 模式会省略普通人工审批。
- 后台任务与提醒 timer 不跨进程恢复，持久答案/账本不等于持续运行。
- 真实终端、剪贴板和各平台能力验证边界在 [TUI 契约](tui_contract.md) 记录；模拟测试不能替代实测。
