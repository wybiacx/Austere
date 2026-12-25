<a id="agent-reference"></a>
# 开发与运行时参考

本文面向修改 Austere 的开发者与编码 agent，描述当前实现的契约、边界和定位入口。
先按任务选章，再读该章的异常与实现细节；不需要每次通读。项目架构、接口和实现约束在本文及所链接专题维护；
[AGENTS.md](../AGENTS.md) 只保留 Agent 执行规范与验证要求。使用操作在[当前用户指南](user_guide.md)，
分层总览在[架构文档](v2_architecture.md)。历史笔记不作为当前行为依据。

## 按任务查阅

| 要做什么 | 先读哪里 | 专题入口 |
|---|---|---|
| 改配置、启动或模型参数 | [环境与配置](#environment-details)、[LLM](#llm-layer) | [setting.json](setting_json/README.md) |
| 改回合、暂停或恢复 | [图与状态](#current-graphs)、[持久化](#persistence-details) | `core/runtime/`、`app/session.py` |
| 改 persona、指令或压缩 | [Prompt](#prompt-and-instructions)、[上下文](#context-projection-and-compaction) | [Prompt 治理](prompt_governance.md) |
| 嵌入 SDK 或新前端 | [SDK](#sdk-api)、[会话边界](#agent-session-protocol) | [SDK 示例](sdk_examples.md)、[前端接入](frontend_integration.md) |
| 跨语言接入（Host 进程） | [Host 协议](host_protocol.md)、[SDK](#sdk-api) | [TS 示例](host_example.ts) |
| 改计划、工具或审批 | [计划模式](#plan-mode)、[工具与隔离](#tools--mcp-details) | [MCP 配置](../config/README.md) |
| 改后台任务、explore 或提醒 | [后台生命周期](#background-work) | [事件目录](frontend_integration.md#事件目录) |
| 改资源、skills 或 memory | [资源](#resources) | [研究图](research_graph.md) |
| 改终端、测试或打包 | [会话展示](#全屏终端会话)、[构建验证](#build-and-release) | [TUI 契约](tui_contract.md)、[测试布局](test_suite_layout.md) |
| 改分层或 app 运行时结构 | [分层](v2_architecture.md#layers)、[app 内部结构](v2_architecture.md#app-internals) | `tests/integration/test_layer_boundaries.py` |

## 目录

1. [环境、配置与运行入口](#environment-details)
2. [图、运行状态与回合](#current-graphs)
   - [回合中补充指示（steer）](#steer)
3. [Prompt、项目指令与 persona](#prompt-and-instructions)
4. [上下文、压缩、图片与校准](#context-projection-and-compaction)
   - [宿主上下文](#host-context)、[摘要压缩](#summary-compaction)、[历史图片](#historical-images)、[推理计数](#reasoning-token-counting)、[用量校准](#usage-anchored-context-calibration)
5. [LLM 适配、重试与模型切换](#llm-layer)
   - [模型切换](#model-switching)、[流重试](#stream-retry--restart--pause)
6. [SDK 与会话接入](#sdk-api)
   - [steer](#sdk-steer)、[后台任务](#sdk-background-tasks)、[模型切换](#sdk-model-switching)、[通知与唤醒](#sdk-wake)、[状态查询](#sdk-status)、[计划审阅](#sdk-plan-review)、[宿主工具](#sdk-host-tools)、[资源路径](#sdk-resource-paths)
7. [持久化、journal、恢复与回滚](#persistence-details)
8. [计划模式与交互](#plan-mode)
9. [工具、策略与执行隔离](#tools--mcp-details)
   - [审批](#approval)、[文件系统](#filesystem)、[Git](#git-read-only-tools)、[沙箱](#sandbox)、[执行与 MCP](#execution-and-mcp)
10. [后台任务、探索与会话提醒](#background-work)
    - [时间上下文](#time-context)、[后台读取与取消](#background-output)、[探索](#explore)、[用户终止](#background-chips)、[提醒](#session-reminders)
11. [资源、网页问答、skills 与 memory](#resources)
    - [网页问答](#web-page-questions-and-cache)、[Skills](#skills)、[Memory](#memory)
12. [构建、发布与验证入口](#build-and-release)

<a id="environment-details"></a>
## 1. 环境、配置与运行入口

修改启动或配置时读本章。配置选择属于 app；core adapter 只接收解析后的参数，
不自行读取工作区配置。完整字段与模板只在 [setting.json 文档](setting_json/README.md) 维护。

- `app/cli.py` 在解析 provider 配置前加载**当前工作目录**的 `.env`，`override=True`，
  因而文件值覆盖 shell 中的同名值。`uv run --project /path/to/Austere austere` 不改变目标工作区的 cwd。
- `app/config.py` 与 `app/settings_file.py` 解析 `~/.austere/setting.json`。
  缺文件可用内置配置，格式错误失败，不静默回退。交互式首次启动与 `austere init` 见[用户指南](user_guide.md#安装与启动)。
  向导配置的凭据与地址绑定，详见[连接与鉴权](setting_json/README.md#连接与鉴权)。运行中的会话使用启动时的设置快照。
- provider/model 选择：显式参数 > 文件 `active` > 内置默认。
  runtime 参数：显式覆盖 > model > provider `defaults` > 内置默认。
  `params` 为 provider 原生透传；capabilities 仅以非空字段覆盖 adapter 默认。
- 内置 DeepSeek 默认模型为 `deepseek-v4-pro`，OpenRouter 为 `openai/gpt-5.4-mini`。
  其他协议与本地服务通过命名 provider 配置。不要在多个文档复制完整模型表。
- 生成参数不再从旧参数类环境变量读取；凭据、base URL 和 `LLM_USER_AGENT` 的传输回退仍有效。
  API key 检查只能报告存在与否，不能输出内容、长度或任何变换形式。
- DeepSeek 默认 thinking enabled、reasoning effort high；是否发送推理选项由能力门控，
  `capabilities.reasoning=false` 会抑制。OpenRouter 默认 effort medium，并携 run 级 `session_id`。
- Anthropic 默认使用 system 尾部和最后可缓存消息块的 `cache_control` 断点。
  `params.cache_control=false` 关闭、字典覆盖标记；它是 adapter 开关，不是顶层 API 参数。

装配入口为 `app/cli.py` 与 `app/factory.py`。公共 SDK 的隔离设置和默认值见
[SDK](#sdk-api)，CLI 与 headless 的工具模式差异见[沙箱](#sandbox)。

<a id="current-graphs"></a>
## 2. 图、运行状态与回合

修改路由前先区分“本轮回答结束”“等待输入”和“图完成”。Graph 只描述拓扑，
GraphEngine 推进节点、记录 Step、提交结果与恢复位置；`core/agents/` 只装配图。

```text
普通 ReAct:
  gate -> [llm | compact]
  llm -> [tools | human | gate]
  tools -> [human | gate]
  compact -> gate
  human -> gate

手动 /compact:
  compact -> human
```

- `llm` 有 tool calls 时进入 tools；有最终正文时进入 human，`done=False`、
  `current_node="human"`，不是图完成。新输入经 `begin_turn()` 设置 `human_input_ready` 后继续。
- 无 stop、无工具且无可见正文的退化回复走有界重试（`_MAX_EMPTY_REPLY_RETRIES=2`），不在空白轮停住。
- 同批审批取消产生 `approval_canceled`，tools 回 human；普通完成回 gate。
- 进入 `gate` 和 human 暂停前是进程内 [steer](#steer) 的写入边界；有 steer 时 human 不暂停，直接回 gate。
- plan mode 是状态标志，不是另一张图。快照仍保留 `graph_name="plannable_react"` 的兼容标识。
- `RunState.pending_tool_calls` 是 LLM 到工具节点的契约。`NodeResult.message_metadata`
  把来源等元数据附到现有历史消息，不另建平行消息模型。

### 中断与恢复位置

| 边界 | `current_node` |
|---|---|
| 节点开始前 | 即将执行的节点 |
| 成功路由后 | 下一个节点 |
| pause 或失败 | 暂停或失败节点 |
| 图完成 | `None` |

`AgentSession.request_stop()` 写入 core 定义的中断状态并取消活动 task。
`USER_STOP_REQUESTED` 是瞬态信号，在 RunState 序列化时剥离；`CANCEL_REASON` 持久化。
节点仅经 `core/runtime/interrupts.py` 读状态，不认识 Esc 或终端实现。
流式停止保留 partial 消息；工具停止保留已完成观察，并结算当前/剩余调用的取消状态。
下一条普通输入先闭合未配对的 pending calls，再追加用户消息；显式 resume 则继续可执行节点。

<a id="steer"></a>
### 回合中补充指示（steer）

steer 是回合运行中通过 TUI `/steer <text>` 或 SDK `Client.steer(text)` 补充的真实 user 消息，写入
history 但不开新回合：不调用 `begin_turn`、不建 turn_start checkpoint、不重置计划状态、不取消正在进行的
工具调用。它只在进程内待处理（`app/runtime/steer.py` 的 `SteerInbox`），不持久化。SDK 接口见
[SDK steer](#sdk-steer)；2026-10-11 “SDK 不提供 steer”的决定已由
[应用嵌入 SDK 提案](notes/implemented/2026-10-08-embedded_sdk_requirements.md#steer)推翻。

- 接收：`AgentSession.accept_steer(text)` 同步返回 `accepted` / `closed` / `no_turn`。只有 react
  回合接收；手动 `/compact` 回合返回 `closed`。TUI 在回合运行中按 Enter 时直接把 `/steer` 交给
  session，不进预输入队列（命令与参数之间可以是任意空白，含换行）；`closed` / `no_turn` 时以
  `/steer <text>` 原样排队并提示。空闲时与排队到达的 `/steer` 都由 REPL 作为普通消息发送，
  并携带待发附件（输入框粘贴的与 `/attach` 排队的）；正文即使以 `/` 开头也不按命令分发。
  回合内的 steer 只支持文本。
- 写入边界由 `GraphEngine(input_boundary=...)` 提供，全部同步：
  - `before_model`：推进到入口节点 `gate` 且没有未闭合工具调用时。steer 排在本批次提醒之后、
    下一次模型调用之前，并照常经过压缩预算检查；批次以 stop 结束时不写入。
  - `before_pause`：最终回答后 human 暂停、发出 `RUN_PAUSED` 之前。有待处理 steer 就写入并沿
    `human → gate` 继续同一回合；没有则在同一次调用中关闭接收。上一步是 `approval_canceled`
    时按 stop 处理：不写入、关闭接收。
  - `closing`：图完成前关闭接收。
- 多条 steer 按接收顺序各写一条 user 消息，元数据 `steer=True`；写入后发出 run scope 的
  `user_steered` 事件。`carried_reminder_messages` 与历史图片豁免都不把 steer 当作回合边界。
  写入时与 `begin_turn` 一样清除 `compact_completed`：紧跟在摘要后的 steer 是新的可压缩内容，
  gate 不能把它判成“压缩无进展”。
- 回合结束（stop、出错、审批取消、未经边界即完成）时未写入的 steer 由
  `AgentSession.take_returned_steers()` 交回前端，TUI 以 `/steer ` 前缀放回输入框当前草稿之前：
  回车后空闲时连同草稿里粘贴的附件作为一条普通消息发送、有回合运行时作为其 steer（草稿带附件时
  拒绝并保留草稿），正文以 `/` 开头也不会被当作命令。
  load/clear/rollback 只能在没有活动回合时执行，因此不会把 steer 带进新的运行实例。
- 交互等待（审批、提问）期间对话框独占输入，已接收的 steer 保持待处理，批次闭合后写入。

定位：`core/agents/react.py`、`core/orchestration/`、`app/session.py`。
测试从 `tests/core/orchestration/` 和 `tests/app/test_agent_session.py` 进入。

<a id="prompt-and-instructions"></a>
## 3. Prompt、项目指令与 persona

本章说明组装和生命周期，不复制整份 prompt。文案原则、行为评审与测量方法见
[Prompt 治理](prompt_governance.md)。

### 组成与读取边界

- `core/prompts/` 保存 catalog、profiles 与 assembler；内置常驻 profile 是 react、explorer。
  compact 保留当前 profile，只追加压缩任务；规划通过历史提醒切换工作阶段。
- `PromptAssembler` 按 priority 和定义顺序输出 provider-neutral `LLMMessage`。
  `PromptAssembly` 是已导出的聚合结构，当前 assembler 尚未消费；不要把它误当实际调用边界。
- `core/instructions/` 将环境、项目、memory 等变为 `InstructionSource` / `InstructionBundle`。
  环境只放短事实；工具指导随实现存放，按实际列出的工具条件注入。
- 项目指令从 cwd 与 workspace roots 去重后读取 `AGENTS.md`，每文件正文上限
  `DEFAULT_PROJECT_INSTRUCTION_CHAR_LIMIT=16000` 字符。截断是保护上限，不是写作预算。
  项目内容被包装为低优先级指导，不覆盖安全、审批或用户当前请求。
- 环境值和凭据不进入 prompt；只有启用执行工具时才加入 shell 环境策略。
  skills manifest 只注入名称和描述，完整正文按需加载。

### 稳定前缀与刷新

新 run 捕获指令 bundle，普通 turn 内不逐轮重读，保护前缀缓存。
load/resume、rollback 按当前主机重新解析；rollback 在文件逆转后刷新，因此 AGENTS 反映回滚后的内容。
调用方显式传入的 bundle 不被覆盖，快照保留捕获内容供审计。
`/skill reload` 是显式刷新技能与指令的入口。

`build_context_builders` 为 gate、llm、compact 复用同一个 `AdaptiveHistoryBuilder`，
其中包含所选 profile、项目指令、工具指导和工具 schema。计划进入/退出不换这些静态输入。
**compact 同样保留项目指令**，不再有不含指令的扁平压缩表面。

### 自定义 persona 与随包预设

选择优先级：SDK `system_prompt` > CLI `--prompt` > 文件 `prompts.active` > react。
`--prompt react` 显式回到内置角色。未知名字、缺失/空文件或无效覆盖都报错，不静默回退。

`custom_profile` 的契约：

- 固定 `AUSTERE_IDENTITY_PROMPT` 不可替换；persona 整体替换 react 的角色、原则、沟通、交付、
  工程流程和 safety 文案。因此用户 persona 必须自行提供所需安全文案。
- runtime reminders、tool use、tool denial、turn ending 四个框架契约保留，指令带照常加入。
  自定义 persona 内容不受项目措辞治理约束；随包 persona 仍受治理。
- settings 解析器与 `AgentRuntimeV2` 构造器都拒绝 react/planner/compact/explorer 保留名。
  直接传 `PromptProfile` 也必须恰好包含每个 `CUSTOM_PROFILE_CONTRACT_LAYERS`，且整层等值
  （文本、role、priority 等），同名替身、重复或缺失均拒绝。
- 校验只保证契约层完整，不限制用户其他层；没有 persona 层的薄 profile 也允许。
- 选择不持久化；新进程按当前配置，显式 `--prompt` 进入恢复命令提示。
  plan/compact 保留当前 persona；explorer 不继承主 persona。

随包 `security`、`intelligence` 在 `core/prompts/builtin/`，由 `presets.py` 编目，
从包路径加载，不复制到用户 home。用户同名映射优先且 fail-closed；`security_ultra` 仍是用户配置文件。
`--list-prompts` 只读取 settings 和目录，在 dotenv/model/TUI/session/MCP 初始化前返回；
无需 API key，也不读取 persona 正文或验证文件存在，但畸形 settings 仍失败。

intelligence 在研究深度/验收要求未指定时先询问；无法提问时说明缺口，不自行假定。
逐轮调查使用已暴露工具、局部研究图和新证据，不新增调度器、每轮批准或固定轮数。
研究流程契约见[研究图](research_graph.md)。

<a id="context-projection-and-compaction"></a>
## 4. 上下文、压缩、图片与校准

投影属于 `AdaptiveHistoryBuilder`，LLM 摘要属于 `SummarizeNode`。
压缩改变后续请求的投影，不删除原始 history、journal、replay 或 rollback 数据。

<a id="attachment-ingestion"></a>
### 用户附件批次

附件摄入先完成整批读取、校验和消息构造，再通过 `ArtifactStore.put_many()` 一次提交。
任一附件为空、超限、无法读取，或消息构造失败，都不新增该批附件或用户消息；
文件实际读入后的字节会再次检查，不能只依赖读取前的 `stat()`。
失败收尾即使执行 autosave，也不应保存该批附件残留。

`put_many()` 的实现必须在输入迭代或提交失败时保持原 store 不变。内置内存实现先构造新映射，
再替换引用；同 ID 的最后一项生效，已有 ID 的顺序不变。自定义 ArtifactStore 也必须实现此批次接口。
这是附件摄入的失败边界：不撤销此前已创建的 turn checkpoint、结束事件或 pending-call 结算，
也不保证附件提交成功后的 graph 执行、历史追加和存档写入组成一个事务。

<a id="host-context"></a>
### 宿主上下文

SDK `ask` / `stream` 的 `context`（`HostContext(label, content, ref="")` 序列）随用户正文进入同一条
user 消息，经 `inject_user_message` 写入，不提升为系统指令。消息布局为
`[正文] [宿主上下文] [附件摘要] [图片...]`，由 `app/attachments.py` 的 `ingest_user_attachments` 唯一负责；
宿主上下文是一个文本块，每项渲染为下面的形式，多项之间空一行：

```text
<host-context label="…" ref="…">
…content…
</host-context>
```

属性值做 HTML 转义，`ref` 为空时省略；`content` 原样写入。history 元数据 `host_context` 保存
`[{label, content, ref}]`，读回时按同一渲染函数（`render_host_context`）重算并剔除该文本块，不解析标签；
因此 `SDKMessage.content` 只含正文，`SDKMessage.context` 返回各项，存档往返后仍可区分。代价是上下文正文
在存档里存两份。旧存档没有该键时为空。`ref` 是宿主定义的字符串，Austere 不解析；首版只支持文本。

<a id="summary-compaction"></a>
### 摘要压缩

只有单次请求摘要阶段，没有工具结果淘汰、批次摘要或独立 compact 模型预算。
有效窗口 B 是被模型 `context_window` 限制后的 token_budget：

```text
reserve = max(40_000, B × (1 - compact_threshold))
trigger = max(0, B - reserve)
```

- 默认 threshold 为 0.9，必须是有限数且 `0 < threshold <= 1`，拒绝 bool。
  `token_budget <= 0` 关闭自动触发；启动与模型切换拒绝 `0 < B <= 40_000`。
- gate 比较校准估算与 trigger；`/compact` 无参数，立即执行 compact → human。
  输入边界结算 pending calls；正常停止、恢复和 checkpoint 契约不变。
- 摘要请求是主 builder 的消息副本加 `COMPACT_TASK_MESSAGE`，保留项目指令、工具 schema、
  原生历史、图片物化策略和模型生成参数。任务/纠正提示不写入历史。
- 工具 schema 用于前缀复用，compact 不执行或排队工具调用。含工具调用、空摘要或没有
  `<summary>` 外层的回复无效；最多追加一次纠正，不回放无效回复，第二次失败明确报错。
  传输重试仍由共享 retry helper 负责。
- 成功追加 SUMMARY；投影取最新摘要及其后续历史。若仍超水位，成功守卫让下一次 gate
  进入主模型，而非反复无进展压缩；新输入清除守卫。
- 失败/取消保留原历史与 compact 恢复位置；已完成请求的 usage 保留，但不成为主模型校准锚点。
  不自动裁剪输入、切小模型或分批回退。显式 custom `compact_context` 也没有特殊容量兜底。

摘要正文按真实用户语言保存目标/边界、进度/证据、未完成工作/阻塞及必要引用。
授权、已验证事实、建议、假设与完成/已交付状态必须分开；多次摘要合并纠正，不把建议或引用变成授权。
已有资源可用结论+原 URI+定位线索替代长材料，但目标、授权、关键结论与下一步仍内联；
不伪造资源，不把引用当作已读或已验证。未完工作保留可恢复细节，已交付工作压缩为仍相关结论。

正规化只剥离外层 wrapper 与周边空白，正文是透明文本：保留 Markdown 内部缩进、代码围栏、
JSON/XML 字面量和 URI，不把正文当 XML 解析。静态前缀改善缓存机会，不保证供应商命中。

成功后的状态显示在 compact 的 `NODE_COMPLETED` 前重新投影一次，写入标量
`StepOutput.post_summary_context`；新的 gate/llm 测量覆盖它。该快照不替代请求输入/usage，
也不是校准锚点；显示估算失败不能重试已经提交的摘要。

<a id="historical-images"></a>
### 历史图片

图片留在历史投影及 compact 请求中，直至被摘要替代或命中字节预算；不能每轮剥掉旧图片破坏前缀。
两种限制独立：

- token 估算为每图封顶的 context cost（约 1600）；未封顶的载荷估算只用于 wire 风险。
- `HISTORICAL_IMAGE_BYTE_BUDGET` 为 12 MiB 原始字节，超限从最旧图片消息剥离。
  当前轮最新一条含图消息暂时豁免，新含图消息会接走豁免，下一条真实用户消息结束旧轮豁免。
  因此同轮连续大图读取也可能淘汰模型尚未见过的旧图；不是整个 turn 永久豁免。
- 每次剥离都在保留文本中追加 `[image dropped from context: <refs>]`；已剥离图片不反复出现。
  预算加一条豁免消息的策略不等于对任意 provider 请求大小的保证。
- 单图超过 10 MiB 在摄入或物化前拒绝。无法物化的 artifact 变为明确 unavailable 标记，
  不让每次重建请求重复失败；同 ref 仅首次 warning，后续 debug。

工具图片只在当前模型 `vision is True` 时附加；无能力时返回元数据。
恢复到非视觉模型时工具图片降级，但用户附件在显式 `vision=False` 时仍拒绝，未声明时乐观发送。
compact 使用同一图片策略，没有独立“用户图全部降级”的例外。
读取、恢复与 provider 转换细节见[文件系统图片](#filesystem-images)。

<a id="reasoning-token-counting"></a>
### 推理 token 计数

`reasoning_countable_texts` 镜像 adapter 实际发送：details 有可读文本时通常优先于 reasoning.text；
Chat Completions 若实际同时发送非结构化 details 和文本，计数也跟随双份发送。
Responses 只计 `wire_format="openai_responses"` 的 raw reasoning item，重复 done 片段不重复计。
签名、encrypted_content、data 与 raw JSON 不按正文分词；opaque-only 的低估由用量校准吸收。
普通文本中的 special-token 拼写也是数据，不能使 tokenizer 报错。

<a id="usage-anchored-context-calibration"></a>
### 用量锚定校准

`calibrated = local × ratio`，ratio 来自最近有效 llm step 的
`usage.prompt_tokens / inputs.estimated_tokens`，钳在 `[0.25, 4.0]`。

- 锚点要求 llm 节点、非零原始估算与 provider prompt usage、匹配的 estimator version 和 model_source。
  无来源旧记录、旧计数版本及 compact usage 不参与；Anthropic usage 必须含 input/cache read/cache creation。
- builder 通过构造期闭包在 build 时取锚点；直接构造的 builder 无锚点时保持本地估算。
- `estimated_tokens` 永远是原始分母，不能写回校准值形成反馈。校准值与 ratio 用独立字段持久化。
- 水位、状态栏和 `/stats` 展示校准估算；用于解释比值的本地计数仍保留。
  无匹配成功请求时不校准，切回已记录来源可复用对应锚点。
- 修改 tokenizer 计数语义必须更新 `TOKEN_ESTIMATOR_VERSION`；旧快照默认版本 0，不被误用。
  `TiktokenCounter` 按文本缓存最近一个窗口的分段计数，不改变计数结果，与该版本无关。

定位：`core/context/{compaction,calibration,token_counter}.py`、`builders/adaptive.py`、
`core/orchestration/nodes/summarize_node.py`。测试入口：`tests/core/context/`、
`tests/core/orchestration/test_compact_prefix.py`、`test_compact_tool_results.py`、`test_summarize_node.py`。

<a id="llm-layer"></a>
## 5. LLM 适配、重试与模型切换

节点通过 `ModelRouter.acquire(node_id, purpose)` 获取 LLM，`SingleModelRouter` 保持单模型行为。
能力判断使用 `ModelCapabilities`，不在节点硬编码 provider 名称。
`generate` / `generate_stream` 保留原生选项契约；compact 也把当前工具 schema 传给流接口，
但不会执行响应中的工具。完整能力字段见[配置参考](setting_json/README.md)。

<a id="model-switching"></a>
### 会话内模型与强度切换（`/model`、`/effort`）

`app/model_selection.py` 管理目录/选择/显式覆盖，`app/reasoning.py` 管理推荐值、原生输入能力、
来源和禁用原因。用户操作见[指南](user_guide.md#model-switching)，补丁格式见[配置参考](setting_json/README.md#自定义可选推理档位)。

- 模型表只细化推荐，不作 effort 白名单。未知模型按协议回退；DeepSeek 使用 off/high/max。
  明确禁用推理或 `reasoning_options={}` 时禁用调整；预算型 thinking 只接受显式命名补丁。
- 非空自定义 options 替换菜单，不禁止无歧义的原生直接输入。`default` 是模型配置默认值；
  每次从原配置应用补丁，不累积上次值。补丁 `null` 删除键，普通 params 语义不变。
- 原生映射优先兼容的显式路径。Chat Completions 的 `extra_body.reasoning` 对象即路径证据
  （含空对象/仅 enabled/exclude）；改档清理互斥 enabled 和 reasoning_effort，保留无关路由字段。
  缺失/null 不作为路径证据；token budget 优先限制自动推断。
- `/effort` 先精确匹配完整命名项（大小写/内部空格保留，不解析 shell 引号），否则仅接受合法单值；
  复用 `AgentSession.set_model`，无二次确认。`/model` 保留模型选择和确认。
- SDK 入口与 `llm_options` 规则见 [SDK 模型切换](#sdk-model-switching)。

#### 切换事务与拒绝恢复

活动 turn、pending tools 和可恢复中断通常禁止切换。唯一窄例外是主 LLM/摘要在任何 delta 前
遭结构化参数拒绝且无 pending tools：仅同一 provider/model 的推理参数可修复，再显式 resume。
资格绑定进程内 Run、失败 step 和 ModelChoice，新轮/load/clear/rollback 清除；不放开 `/model`。
部分输出、其他错误或用户 stop 不获得此资格。主 LLM 部分输出中断按原行为结束本轮，
摘要部分输出失败仍保留暂停限制。

准备阶段构建新 client/router 并预检有效投影中的用户图片；目标明确不支持视觉时拒绝，
不自动删图或压缩。提交阶段无 await，一次更换 LLM/router/配置/预算/重试/显示，
不重建工具、MCP、executor、history、审批或 registry。显式 runtime 覆盖保留，预算从配置重算，
不能沿用旧模型窗口截断后的值。

切换不发付费探测。本地失败/取消保留原设置；提交后清理失败明确报告，旧 client 留待 runtime close 再收尾。
默认 reviewer 懒缓存失效，独立 reviewer 不变；后续继承模型的子代理使用新选择，但不继承临时主 effort。
选择只在当前进程有效，clear/resume/rollback 不撤销，新进程按启动配置；UI 查询不泄露凭据和完整配置。

#### 来源与私有推理

`ContextWindow.model_source` / `HistoryMetadata.model_source` 记录 provider 选择、adapter、模型与实际推理设置，
不含凭据，不用于持久化模型选择。切换时投影剔除不匹配私有 reasoning 和 Responses raw-item 快捷回放，
从普通文本/工具调用重建，原历史保留。

窄兼容例外：有效四字符串来源中 provider/Chat Completions adapter/模型相同，两端强度均非 off/none，
且 reasoning 明确标记为 chat_completions + reasoning_content、有正文、无非空 details，可跨档位回放。
签名/加密/结构化/未标记 reasoning 不适用；校准仍精确匹配完整来源。
未显式切换时旧无来源历史沿用兼容行为，显式切换后不把无法验证的私有推理送给新模型。

<a id="stream-retry--restart--pause"></a>
### 流重试、重启与暂停

`core/llm/retry.generate_stream_with_retries` 是唯一决策者。provider 只把流内错误正规化为
`LLMProviderStreamError` 子类，保留 error_type/error_code/param，不自行抛 LLMStreamInterrupted。
尤其要保留 SDK/native event 中给出的 param，不能被附带文本误导。

| 错误时机 | 可重试 | 不可重试或预算耗尽 |
|---|---|---|
| 首个 delta 前 | 退避后重试 | 抛错误；耗尽为 `LLMRetryExhaustedError` |
| 已有 delta | 发 `retry_reset` 并从头请求 | `LLMStreamInterrupted`，保留最后一次 partial |

所有累积 delta 的节点收到 retry_reset 都必须清空缓冲。内存回放以该 step 最后一次
`LLM_RETRYING.phase="mid_stream_after_delta"` 为废弃边界，不拼接已作废正文/推理。
持久化去掉 live-only delta；持久 retry 事件仍标识重启边界。

- 已建流的 in-band error 默认可重试，永久 request/auth/permission/quota/content-filter 等类别除外。
  OpenAI gateway bare APIError、Responses native error、Anthropic HTTP 200 APIStatusError 都须正规化。
- Retry-After（秒数或 HTTP date，上限 60 秒）优先于配置退避。
  `retry_delays` 优先级为显式配置 > model > provider defaults > 内置
  `1,2,5,5,15,15,15,30,30`；长度就是重试预算，各项为有限正数，没有 CLI flag。
- HTTP 400/422 或流内 invalid-request 可投影为 `LLMRequestRejected` / `RequestRejection`。
  只携安全分类、固定字段标识及 partial；原始 SDK/响应文本不进入错误、事件或快照。
  401/403/429 与网络错误不误判为 effort 拒绝；不自动降档或重放工具。
- 安全 reviewer 的 generate 不套重试；失败应迅速退回人工审批。

定位：`core/llm/retry.py`、provider adapters、`app/runtime/models.py`。

<a id="sdk-api"></a>
## 6. SDK 与会话接入

外部应用优先使用 `austere.ask` / `austere.Client`，配置统一为 `ClientConfig`，结果为 `TurnResult`；
不保留旧扁平关键字签名。可复制代码集中在 [SDK 示例](sdk_examples.md)，不要从历史版本指南取当前签名。
公共 SDK 代码归 `austere/api/`，保持顶层 re-export 稳定，不向调用方泄露 CLI/TUI 概念。
非 Python 宿主经 Austere Host 进程（`austere/host/`，只依赖本节的公共 SDK）以 stdio JSON-RPC 接入，
协议契约只在 [Host 协议](host_protocol.md) 维护。

### 调用与生命周期

- ask/stream 支持 attachments、timeout；resume/resume_stream 不追加用户消息。
  一个 Client 绑定一个 asyncio loop、一次一个操作；并发会话用不同 Client。
- ask/stream 的 `plan=True` 发起计划回合（见[计划审阅](#sdk-plan-review)）；`context` 附带结构化
  宿主上下文（见[宿主上下文](#host-context)），校验失败在回合开始前抛 `AustereConfigurationError`。
- start/close 可显式使用，close 幂等，先停止当前执行再释放资源。忙碌、未启动、关闭后重启或不可恢复
  抛 `AustereStateError`；启动失败/取消清理完后可重试 start，显式 close 后不可重启。
- 内部单个生命周期 task 配对 runtime.start/close；每个 MCP 服务的传输在自己的连接 task 内进出 AnyIO
  cancel scope，传输故障只结束该连接，不取消生命周期 task。取消 close 等待者不打断收尾，真实清理错误仍传播。
  生命周期 task 未经 close 意外结束时，进行中的回合以 error / execution_error 结束，不使用 client_closed。

<a id="sdk-steer"></a>
### 回合中补充指示

`steer(text)` 同步返回 `SteerResult`，回合运行中可调用，不占单操作槽位，语义与
[steer](#steer) 相同：`accepted` 表示进入当前回合待写入；`closed`（回合正在收尾）和 `no_turn`（空闲）
表示没有进入，由宿主作为新消息发送。Client 未打开或已关闭抛 `AustereStateError`，空文本抛
`AustereConfigurationError`，只支持文本。写入 history 时流发出 `user_steered`（`steer_id`、`text`）；
回合结束时仍未写入的文本按接收顺序放在 `TurnResult.returned_steers`（出错时在 `partial_result` 上），
SDK 不排队、不自动重发。交互等待期间接收的 steer 在该批工具闭合后写入。

<a id="sdk-status"></a>
### 状态查询

`status()` 同步返回 `ClientStatus`，任何时候都可调用，包括回合运行中和 close 之后，不受单操作约束。

| state | 含义 |
|---|---|
| not_started / starting | 尚未 start / start 进行中 |
| idle | 已打开且空闲，可以发起新回合 |
| running | 有回合在执行；`turn_id`、`turn_trigger`（message/plan/resume/wake）有值 |
| awaiting_interaction | 回合正在等待 `on_approval` / `on_question`；`interaction` 和 `interaction_tool_call_id` 有值 |
| recovery_required | 空闲但有未完成回滚，需先处理[回滚恢复](#sdk-rollback-recovery) |
| closed | 已请求或完成 close |

结束原因与能否继续不并入 state：`last_status` / `last_finish_reason` 是本 Client 最近一次执行的结果，
`can_resume` 同 `TurnResult.can_resume`，`plan_mode` 表示 run 处于计划模式。打开后 `provider` / `model`
是当前模型（即 `set_model` 用的标识），`reasoning` 是实际推理设置的展示值，见[模型切换](#sdk-model-switching)。`SessionInfo` 仍只描述保存或
加载后的 run 状态，不是实时状态。

### 本轮结果与累计历史

TurnResult 的 messages/tool_calls/artifacts/usage 是本次执行增量；history() 返回累计可见历史。
保留附件引用、partial、termination、filesystem_effect，不公开图片字节或内部提示。
工具 node_id 表示实际处理节点，未进入处理时为空；不代表已批准或产生副作用。
调用 ID 可以跨批复用，观察按批次/步骤关联，不能把恢复的旧结果配到新同名 ID。
`SDKToolCall.step_id` 是处理该调用的工具步骤（即 `ToolStarted` / `ToolCompleted.step_id`），未进入处理时为空。
`result_text` 是写入模型上下文的文本：前台输出超过 50,000 字符时，工具层会截断并在文本内标注，全文另存。
此时 `result_truncated` 为真，`result_omitted_chars = persisted.chars - visible_output_chars`；全文没有存下来、总长未知时为 0。

<a id="sdk-history-tool-calls"></a>
`SDKMessage.tool_calls` 是该 assistant 消息声明的调用（按声明顺序），附带同一投影范围内已记录的结果，没有结果的
`status` 为空。`history()`、`TurnResult.messages` 和 `MessageCompleted.message` 都用同一套规则，只是范围不同：分别是全部
history、本次执行新增的条目、该 llm 步骤的条目。所以 `MessageCompleted` 里的调用都还没有结果；续跑回合里，如果
声明在本次之前，结果只出现在 `TurnResult.tool_calls` 里。只调用工具、没有正文的 assistant 消息以 `content == ""` 保留。
- 数据源是 history 条目，不是步骤：每条 assistant 消息开启一个新批次，随后的 `TOOL_RESULT` 按 `tool_call_id`
  配给本批中第一个还没配对的同 ID 调用。这样与回滚截断后的可见历史一致，也包含只写进 history 的合成取消结果和
  崩溃恢复结果（如实显示为 `denied` + `canceled` 等）。`TurnResult.tool_calls` 仍由步骤推导。
- 例外是加载时从日志恢复的结果（`recovered_from_journal` 且带 `step_id`）：它们追加在 history 末尾，可能属于更早的批次，
  所以按工具步骤归属，规则与日志恢复相同。如果该步骤已持久化，结果归属它之前最近一个声明调用的模型步骤那一批，
  只补全该批中还没有结果的同 ID 调用；如果该步骤没有持久化，结果只能补全它被追加时 run 末尾的那一批，也就是 history 中它前面最近的一批，
  并且 ID、工具名、参数都要与声明一致。比较参数前，声明参数先按工具节点的规则规范化（`planned_tool_arguments`：
  `ask_user_question` 的紧凑格式会被改写成 journal 中的完整格式）。日志恢复判断挂起调用是否已完成时也用同一规则。
  这种归属不随 run 后续追加的批次改变。
  不满足条件的结果不公开，不会配给后面复用同一 ID 的调用。
- 隐藏消息（`plan_internal` 等）声明的调用及其结果、带 `plan_internal` 的结果、没有配上声明的结果都不公开。
  公开字段与 `TurnResult.tool_calls` 相同，不含 data、display/provider 元数据或图片字节。
- 存档格式不变，旧存档里本来就有 assistant `tool_calls` 和 `TOOL_RESULT`，读取时直接推导；缺失的观察字段
  （invocation_id、termination 等）取默认值。

| 结束情况 | status / finish_reason |
|---|---|
| 正常回答 / 图完成 | completed / final_answer、graph_completed |
| 用户 stop / timeout | stopped / user_stop、timeout |
| 拒绝 / 取消 / 问答未完成 | stopped / approval_denied、approval_canceled、question_unanswered |
| 步数上限 / 其他暂停 | paused / step_limit、awaiting_input、paused |
| 消费者退出 / 消费者关闭 Client | stopped / consumer_closed、client_closed |
| 流中断 / 执行 / 交互 / 缓冲错误 | error / stream_interrupted、execution_error、interaction_error、event_buffer_overflow |

completed 只表示本次执行完成，`can_resume` 独立判断可续跑节点。
执行失败抛 `AustereExecutionError`，包含 code、run/turn ID、partial_result 与 cause；
流先交付错误终态，迭代与 result() 随后抛同一错误。配置、存储和缺失 run 有独立异常类型。
SDK 不重试整个回合；宿主 CancelledError 在必要收尾后原样传播。
流中断保留本轮具体 reason，不取上一轮错误。

### 审批与问答

`on_approval` / `on_question` 可异步等待，但不得阻塞 loop。审批 approve/deny/cancel；默认无人审批即拒绝并停止。
`on_denied="continue"` 必须配有限 max_steps 或本次 timeout，只允许找替代路径，不扩大权限。
cancel、未回答问题始终停止；approval=auto 不自动回答问题。
回调异常/非法返回产生 interaction_error，不放行工具；预览是临时数据，不进入 SDK 事件或历史。

<a id="sdk-plan-review"></a>
计划审阅复用 `on_approval`，按 `tool_name == "exit_plan_mode"` 识别，`preview.content` 是计划全文。
approve 退出计划模式并在同一回合执行；带非空 feedback 的 deny 是打回：feedback 进入拒绝结果，
同一回合继续修改并再次提交，不受 `on_denied` 影响；不带 feedback 的 deny 和 cancel 按普通审批处理。
宿主用 `ask` / `stream` 的 `plan=True`（任务不得为空）发起计划回合；`auto_plan=True` 让 Agent 可自行进入。
`approval="auto"` 时 `review_plans_in_auto`（默认 True）仍把计划交给 `on_approval`，设为 False 才自动批准。
计划需要审阅却没有 `on_approval` 时，`Client(...)`（`auto_plan`）或发起计划回合（`plan=True`）抛
`AustereConfigurationError`，不进入一个注定被拒绝的计划。

宿主主动退出用 `await exit_plan_mode()`，语义同 TUI 的裸 `/plan`：只在空闲时调用，回合中或有未完成
回滚时抛 `AustereStateError`（先 stop 再退出）；返回 True 表示已退出，不在计划模式时返回 False。
退出不等于批准：Agent 在下一回合看到计划模式已关闭，`ClientStatus.plan_mode` 随之为 False。

<a id="sdk-host-tools"></a>
### 宿主工具

`Client(config, tools=[HostTool(...)])` 与 `ask(..., tools=)` 注册宿主自己实现的工具。`HostTool(name, description,
schema, risk, handler)`：`schema` 必须是 `type: object` 的 JSON Schema，`risk` 取 `RiskLevel` 中除 `USER_INPUT` 外的任一级，
构造时校验，非法声明和列表内重名抛 `AustereConfigurationError`；与第一方或 MCP 工具重名在 `start()` 抛同一错误。
`handler(call: HostToolCall)` 是协程，`call` 带 `tool_name`、`arguments` 和 `run_id` / `step_id` / `tool_call_id` /
`invocation_id`（与 `ToolStarted` 事件同值）；返回 `HostToolResult(status, text, data, error)` 或字符串（视为 ok）。
handler 抛异常记为 error 结果并继续回合，取消异常原样传播；SDK 不强制超时，需要时在 handler 内自管。

宿主工具与第一方工具走同一条执行流程：按声明的风险经策略与 `on_approval`，`tool_selection` 同样过滤，
调用记入 journal 并出现在回合结果与 `ToolStarted` / `ToolCompleted` 事件中；不提供预览、流式输出，
工具表在 Client 生命周期内固定。explorer 子 runtime 不接受宿主工具。Host 协议的映射见
[宿主工具](host_protocol.md#host-tools)。

### 保存、恢复与后台任务

- load_run 只接受明确 ID，不自动执行或回退 global latest；缺失抛 `AustereRunNotFoundError`，
  其他加载失败为 `AusterePersistenceError`，warnings 结构化返回。
- save_run 在 autosave=False 时仍显式保存并报错；autosave 维持底层 best-effort。
  load/new_run 切离未显式保存的执行前先保存；new_run 的 discard_unsaved=True 不删除已有存档。
- 恢复按 journal 对账，started/unknown 不盲重试。回调异常前已完成观察/产物先落库并移出 pending；
  resume 只请求未执行交互并继续尾部。已开始但无可靠结果的调用结算为不确定。
  `ToolBatchProgress` 携进度，不替换原异常/cause；没有建立 invocation 的调用不伪造 invocation_id。
- request_stop 返回是否请求停止当前执行；timeout 含交互等待，不含 Client 启动。
  流上下文退出、close 和宿主取消都收尾当前回合；停止不等于回滚，也不结束后台任务。
  close 另外结束后台任务，见[后台任务](#sdk-background-tasks)。
- 公共 Client 不自行开启唤醒回合（由宿主拉取，见[外部通知与唤醒](#sdk-wake)），也不提供跨进程审批、
  存档删除或新文件回滚的发起接口。

<a id="sdk-background-tasks"></a>
### 后台任务

`ClientConfig.background_explore`（默认 False）开启后台 explore：explore 多出 `run_in_background`，
并注册 `subagent_kill`，并发上限与超限报错见[探索](#explore)。一次性 `austere.ask()` 中开启时抛
`AustereConfigurationError`，因为它结束时会取消后台工作。bash 后台任务不受此开关控制，始终对 Agent 开放。

| 接口 | 语义 |
|---|---|
| `background_tasks()` | 同步，打开后任何时候都可调用（含回合中），不占单操作槽位。返回当前 run 中运行中的 `BackgroundTask`（`kind` 为 `shell` / `explore`，`task_id`、`description`（命令或任务简述）、`detail`（explanation 或最近动作）、`elapsed_seconds`）。纯查看，不消费输出或通知 |
| `await kill_background_task(kind, task_id)` | 回合中也可调用，不占槽位，语义同[用户终止](#background-chips)。`BackgroundKillResult.status`：`killed`（Agent 将在下一个注入点或经唤醒收到终止通知）、`terminating`（仅 explore：已请求终止但收尾未确认，Agent 同样收到通知，任务仍在列表中，宿主可重试）、`already_finished`（已自行结束，保留正常完成通知）、`not_found`（不存在或属于其他 run）。非法 kind 抛 `AustereConfigurationError`，终止过程出错抛 `AustereExecutionError(code="background_kill_failed")` |

流事件只在活动回合中出现，任务状态以列表为准：

- `background_task_started`（`kind`、`task_id`、`description`、`tool_call_id`、`step_id`）：发起后台任务的
  工具调用完成时发出。
- `background_task_finished`（`kind`、`task_id`、`reason`、`ended_by`、`exit_code`、`outcome`、`answer_uri`）：
  表示 Agent 已得知该任务结束，不是进程退出的实时信号；每个任务在 Agent 第一次得知结束时报告一次。来源是完成
  通知（shell 为 `exited`，explore 为 `completed`，`outcome` 为结局状态）、宿主终止通知（`killed` / `host`）、
  Agent 自己成功终止（`killed` / `agent`），以及 Agent 第一次经 `bash_output` 读到退出、或对已自行退出的任务
  调用 `bash_kill`（`exited`）。后两者取自工具的结构化结果；之后再读或清理同一任务不再报告，与宿主并发终止时
  只由实际完成终止的一方报告一次（见[用户终止](#background-chips)）。空闲时结束的任务在唤醒回合的流中报告。
  子代理宿主终止返回 `terminating`（终止通知带 `settling`）、clear/load/close 结算等情况不发结束事件。宿主重试时，
  只有该次等待观察到终止才返回 `killed` 并按 `killed` / `host` 报告一次；收尾在重试前已自行完成时，重试得到
  `already_finished`，不发结束事件，以列表为准。同一工具批次中并行的两次读取都在提交前看到退出时可能各报告一次；
  Agent 的 kill 返回仍在终止、随后先由 `bash_output` 读到死亡时报告为 `exited`（退出码通常为信号码）。

close 先停止当前回合，再结束本 Client 回合中所用 run 拥有的运行中 bash 任务；bash 注册表是进程级的，
其他 run 和无归属任务不受影响。后台子代理随 runtime 关闭取消。

<a id="sdk-model-switching"></a>
### 模型与推理强度切换

SDK 复用[会话内切换](#model-switching)的目录、准备后提交事务和拒绝恢复，不另行解析配置。

| 接口 | 语义 |
|---|---|
| `models()` | 打开后任何时候可调用，返回 `ModelInfo`（`provider`、`model`、`model_name`、`current`）。候选来自设置文件的 provider/model 目录；没有目录（含 `read_settings=False`）时只有内置 DeepSeek 与 OpenRouter 加启动模型 |
| `reasoning_options(provider, model)` | `ReasoningOptions`：`options`（首项 `default`）、`selected`、`default_reasoning`、`accepts_native`、`disabled_reason`。`accepts_native` 为真时，合法的单个原生值也可传给 `set_model`，不作白名单 |
| `await set_model(provider, model, reasoning="default")` | 同时覆盖换模型与只改强度，只在空闲时调用。返回 `ModelSwitchResult`：`changed`、`unchanged`，或 `rejected`（`code` 为 `reasoning_unavailable` / `images` / `context_budget` / `prepare_error`，当前模型与历史不变）。`warning="cleanup_failed"` 表示已切换但旧客户端清理失败 |

回合中、切换进行中或 run 带可续跑工作（暂停、待执行工具）时抛 `AustereStateError`；唯一例外同会话层：
远端在任何输出前拒绝推理参数后，可只改同一模型的强度再显式 resume。未知候选或非法强度抛
`AustereConfigurationError`；启动模型无法放进目录时 Client 仍可运行，但 `models()` / `set_model` 抛该错误。
切换期间其他操作抛 `AustereStateError`。

`llm_options` 绑定启动模型：切回该模型（含只改强度）时先合并 `llm_options`，再应用强度补丁，所选强度优先；
使用向导凭据时，最终服务地址必须匹配保存的地址。其他候选只用目录自己的配置，不带 `base_url`、`extra_body` 等覆盖。需要自定义候选的宿主用 `settings_file`
指向自己的设置文件（`read_settings=True`）。子代理跟随新选择，选择只在当前进程有效。

<a id="sdk-wake"></a>
### 外部通知与唤醒

- `notify(source, text)` 同步登记一条宿主通知，复用[后台通知](#background-work)的通知源与注入点：
  回合运行中在下一个注入点（工具批次闭合后或下一回合开始时）以 runtime reminder 写入，不打断当前回合；
  没有注入点就留到空闲。正文标明来源并说明它是信息、不是用户指令或批准；来源标签按单行值清洗，正文只
  消解 reminder 信封标签。通知只在进程内保存，进程退出即丢失；哪些事件通知、通知哪个会话由宿主决定。
- 唤醒是拉取式：`await wait_for_wake()` 在 Client 空闲、无未完成回滚且有可唤醒通知时返回，不占单操作
  槽位，可与回合并行等待；Client 关闭时抛 `AustereStateError`。宿主随后调用 `wake()` / `wake_stream()`
  开启无用户消息的唤醒回合（`turn_started.trigger="wake"`），没有待处理通知时抛 `AustereStateError`。
  唤醒与宿主新消息的先后由宿主串行决定；新消息回合开始时同样会写入待处理通知。
- 唤醒复用会话的全部可唤醒通知源。SDK 装配下实际产生的是宿主通知、bash 后台任务退出、宿主终止，以及
  开启 `background_explore` 后的子代理完成、开启 `reminders` 后的提醒到期；加载 run 或回滚作废的提醒也会
  产生一次说明。
- `ClientConfig.reminders`（默认 False）注册 `reminder_create` / `reminder_list` / `reminder_cancel`，
  一次性 `austere.ask()` 中开启时抛 `AustereConfigurationError`。提醒由 Agent 经工具管理，宿主没有
  列出或取消接口；到期后回合中在下一个注入点写入，空闲时让 `wait_for_wake()` 返回。计时器只在进程内有效，
  其余语义见[会话提醒](#session-reminders)。回合结束、`load_run` / `new_run` 和回滚恢复处理后会重新检查等待者。`ClientStatus.wake_pending`
  在空闲且可唤醒时为真。唤醒通知不进入 `history()` 的可见消息。
- bash 退出监听是进程级的，与“一会话一进程”一致；同进程多个 Client 时只有最后启动的 Client 收到
  bash 退出门铃，其余仍在下一个注入点送达。Client 关闭时只解除自己安装的监听，不影响之后启动的 Client，
  也不让已关闭的会话被监听留住。

<a id="sdk-rollback-recovery"></a>
### SDK 中的未完成回滚

公共 Client 不发起新的文件回滚，但可以处理从存档加载的回滚恢复记录。以下方法都要求 Client
已启动且空闲，复用现有的单操作约束；`RollbackRecoveryInfo` 从 `austere` 导出。

| 方法 | 结果 |
|---|---|
| `rollback_recovery()` | 返回当前 run 最近一项 `RollbackRecoveryInfo`，没有记录时返回 `None` |
| `await retry_rollback(force=False)` | 显式继续未完成操作，或重试提交后的清理；成功返回恢复信息 |
| `await abandon_rollback()` | 显式放弃未完成操作，保留当前文件状态；成功返回恢复信息 |

`committed` 和 `abandoned` 都可重试清理。清理成功不表示重新执行了文件回退；
它保留当前会话及之后尚未保存的输入，清理警告仍通过 `warnings` 返回。

`load_run()` 发现未完成回滚时，返回 `state="incomplete"`、`can_resume=False` 和
`code="rollback_pending"` 的 warning，不自动重试。此时 ask/stream/resume/resume_stream
抛 `AustereStateError`；显式保存与恢复操作的存储失败抛 `AusterePersistenceError`。
恢复字段、阶段、force 和 abandon 的文件语义只在[回滚恢复](#rollback-recovery)维护。
宿主应展示恢复信息，让用户明确选择后再调用恢复方法；示例见
[处理未完成回滚](sdk_examples.md#处理未完成回滚)。

### 事件契约与配置

TurnStream 必须 async with，只有一个消费者。持续消费流，不先无限等待 result 导致积压。
类型从 austere 导出，公共事件与原始 runtime Event 是不同契约。

- run_id/turn_id/sequence/ts 为公共字段；每次 SDK 执行有新 turn_id，sequence 不是持久回放游标。
- 后台任务的开始/结束事件见[后台任务](#sdk-background-tasks)。
  `turn_started.trigger` 标明触发来源，取值同 `ClientStatus.turn_trigger`。
- text_reset 撤销同一 message 的失败尝试；message_completed 是替换值，不再追加一份。
- tool_started 只代表进入处理，按 tool_call_id + step_id 关联。
- 不透传系统提示、内部摘要、私有推理或任意 provider metadata。
- 缓冲上限 1024 条或 8 MiB。tool_output_delta 是进度视图，单条最多 256K 字符（产生端只保留末尾，
  尽量从行首开始）；缓冲已满时，新的工具输出增量并入队列中同一 tool_call_id + step_id + stream
  的最近一条，只保留末尾（按编码字节放得下的部分），被丢弃的字符数累加到 `omitted_chars`；新增量自身带
  `omitted_chars` 时，缺口只能标在文本之前，所以较早的文本一并计入省略。合并后的事件沿用原 sequence 和位置，
  因此该流后到的文本会排在其间其他事件之前。没有可合并的同流增量、剩余空间连不带文本的增量都放不下，
  或其他任何事件超限时，停止并报错
  （`event_buffer_overflow`），不静默丢事件。最终结果走独立完成通道，`tool_completed.result_text` 不受影响。
  SDK 终态只有一条，收尾依赖 sink flush 与任务完成，不以 RUN_COMPLETED 判断普通回答成功。
- 工具参数/输出仍可能含业务敏感内容，SDK 不是宿主的授权或脱敏代理。

`system_prompt` 走 persona 契约；`tool_selection=ToolSelection(...)` 在 listing 层裁剪，deny 优先。
`read_settings=False` 隔离用户配置。SDK 默认 manual + host；自动进入计划的开关 `auto_plan` 默认关闭，
不应把这个默认描述为“所有计划文件工具都不注册”，其注册条件见[计划模式](#plan-mode)，审阅见[计划审阅](#sdk-plan-review)。

<a id="sdk-resource-paths"></a>
资源路径：`home` 替代 `~/.austere`，runs 存储（`run_store_path`，含各 run 的 plans/subagents/web/
tool_outputs）、memory（`memory_root`，默认 `<home>/memory`）和全局 skills（`skills_dirs`，默认
`(<home>/skills,)`）都默认跟随它，并可逐项覆盖。`skills_dirs` 替换整个全局层，按顺序扫描、后者覆盖
同名，项目 skills 仍覆盖全局层；这些目录都以只读真实根暴露，子代理继承同一组目录。设置文件不跟随
`home`，仍由 `read_settings` / `settings_file` 决定。指定 `home` 且 `read_settings=False` 时，SDK
运行不读写 `~/.austere`；工作区内的 `.austere/`（项目 skills、bash 前缀）不受影响。

<a id="agent-session-protocol"></a>
### AgentSession 边界

AgentSession 是 REPL/SDK/其他前端共享 command/query 边界。它拥有
`reset_run_events → on_event × N → flush_run_events`，正常结束还发送 TURN_FINISHED。
进程级中断可能跳过该事件，**关流信号是 flush，不是 TURN_FINISHED**。
runner 只收 raw on_event 与 UserInteractionPort；直接调用 runner 就要自行承担生命周期。
headless 使用 NULL_RUN_EVENT_SINK 与拒绝交互端口。
完整事件、payload、view 与交互桥契约见[前端接入](frontend_integration.md)。

会话 busy 覆盖 reset 前取得回合所有权，直到 TURN_FINISHED、checkpoint 与 flush 全部收尾。
graph task 已结束不等于会话空闲。clear/load/rollback 及回滚 retry/abandon 在 busy 或模型切换时
返回 `blocked`，不隐式停止回合。`request_stop()` 只请求取消；调用方必须等待回合方法返回后再替换 run。
没有活动回合的普通 paused/pending-tools 状态不阻止 clear/load/rollback；
未完成回滚另受[恢复限制](#rollback-recovery)约束。用户 kill 仍允许在活动回合期间执行。

### 全屏终端会话

只有 `app/cli.py` 构造 TerminalAdapter；其余 app 不依赖 TUI。
TUI 消费 typed events 和 app views，不直接读取 runtime、history、executor.provider 或存档 store。
TTY 使用单个全屏 Application，非 TTY 保留文本输出。transcript 是会话展示状态，
不是运行历史，不进入快照/journal/模型上下文；模态不重启读取者，恢复/回滚原子替换展示。

渲染约束的单一定义点：theme.py 管颜色/字形，keys.py 管键名/绑定，messages 管终端文案，
layout 管计数/时长/截断规则；工具显示名及模型/审计文本不参与本地化。
纯 renderable 生产者不依赖 console/display 单例，块装配归 blocks/result.py，裸字符串不解析 Rich markup。
完整分层、交互、i18n、不变量及固定 `D<n>` 编号见 [TUI 契约](tui_contract.md)，不在常驻指令重复。

<a id="persistence-details"></a>
## 7. 持久化、journal、恢复与回滚

修改存档先区分 node-boundary resume 与用户 rollback checkpoint；它们不是同一条时间线。
快照只支持当前 schema v6，不序列化 graph callable、LLM、provider、executor、审批回调或后台 task。

### 存储与 checkpoint

- 默认 SQLite：`~/.austere/runs.sqlite3` 仅索引；各 run 数据在
  `runs/<run_id>/run.sqlite3`，大 artifact 在 `objects/sha256/`。memory 后端用于临时执行。
- 增量 autosave 更新恢复投影，不创建 rollback 行。SQLite step input 只保留 token/截断元数据，
  不重复存完整请求消息和工具 schema；rollback checkpoint 使用有序内容地址实体引用重建。
- 已持久化的 history 条目、artifact、step、event 对象不得原地修改：要变更就换新对象
  （artifact 以同 id `put` 新对象）。step 唯一的例外是记录后到本节点结束前追加事件。
  `SQLiteRunStore` 按对象身份缓存实体编码，并只增量改写 current refs 的变化尾部，
  由 `current_refs_guard.token` 判断是否有其他写入方改过 refs；marker 的公共前缀直接从
  current refs 复制。测试套件开启 `EntityEncodingCache.verify`，在命中缓存时重新编码比对，
  并回读 refs 校验。定位：`core/persistence/{entity_cache,run_data_store}.py`。
- 运行时指令以实体保存供审计；恢复时的刷新规则见 [Prompt](#prompt-and-instructions)。
- rollback 点有 turn_start、manual_save、rollback_result；`/checkpoints` 展示用户可见 turn_start。
- 保存 cwd、workspaces、有效工具模式。latest 优先匹配当前工作区，找不到才全局回退并提示。
  SavedRunRecord 区分 done/waiting/incomplete/corrupted，含解码/版本错误。
- SQLite 删除/prune 不保证文件缩小；需 `compact()` / `vacuum()` 才回收高水位空间。
- `ToolOutputStore` 与 `SubagentOutputStore` 新写入文件保留原文 UTF-8 字节（包括 LF、CRLF 和裸 CR），
  不随平台转换换行；工具输出摘要对应实际落盘字节，子代理答案保留同目录临时文件加原子替换。
  `AgentSession.read_tool_output` 按字节偏移分页，拼接正文保留原文，不归一化换行；旧文件不自动迁移。

### 事件与 journal

step 事件归 Step.events，顶层仅 graph 级。codec 排除实时 delta/progress，默认 SQLite 再以
`event_policy.py` 的 durable 白名单过滤；完整分类见[事件目录](frontend_integration.md#事件目录)。
不能把“进入内存事件列表”当成“恢复后仍能取回”。

journal 记录 planned、策略、审批、started、terminal、cancel、unknown_after_crash。
started 无可靠终态时标未知并发警告，绝不盲重试。终态已入 journal 但历史未落库时，
load 补观察/产物，仅清除当前未完批次匹配的 pending calls。
取消记录恢复为批次停止并结算剩余调用，不把 run 标成 done。
历史与事件回放使用同一套调用身份规则，详见[工具回放身份](frontend_integration.md#tool-replay-identity)。

### 文件回滚边界

只有第一方 filesystem write_file/update_file 的工作区写入记录精确可逆 mutation：
路径、操作、前后 hash、原字节与 mode。回滚比较当前内容与记录的修改后 hash，冲突默认拒绝，
用户 `--force` 才覆盖；也可选择只回退对话、不改文件。

shell、网络、DANGEROUS、外部文件写入等记录为未知外部副作用，不承诺撤销。
区外写入不保存原字节，不在精确回滚范围。成功回滚裁掉未来 checkpoint/mutation，
丢弃边界轮的输入可回填草稿，附件不恢复并提示。

<a id="rollback-recovery"></a>
### 回滚提交与显式恢复

回滚先冻结恢复计划，包括原会话、目标 checkpoint、文件恢复字节及需要剪裁的记录。
pending 计划自带恢复所需字节；终态后释放不再需要的恢复字节和被丢弃历史，不永久保留完整计划副本。
文件逆转前先保存操作记录；每项文件操作保存执行意图和完成进度。数据库提交前保留原会话投影，
文件可能已部分恢复，因此失败结果同时报告已恢复路径、待处理路径和错误。

| 阶段 | 含义 |
|---|---|
| `prepared` | 恢复计划已保存，尚未确认文件恢复进度 |
| `restoring` | 文件恢复已开始，仍需完成后续步骤或提交 |
| `committed` | 回滚后的会话投影、checkpoint/mutation/journal 剪裁与 rollback_result 已提交 |
| `abandoned` | 用户显式放弃；保留原会话并写入恢复说明，已恢复文件不再反向改回 |

SQLite 在所属 run 数据库的一个事务中提交投影、剪裁、rollback_result 和 committed 状态。
工具输出删除、对象回收和全局索引修复在提交之后执行；失败记入 warnings，并保留待清理项，
不能把这类失败报告成未提交。内存 run 在提交后才替换；提交已成功但内存安装失败时必须重新加载 run，
不得重复文件逆转。
启动时自动索引修复的写入失败也保留重试依据，不阻止按 run ID 加载有效存档。
启动和列出存档时的全量修复只用一次索引查询：无索引行的 run 目录按孤儿修复；
有效索引行仅在 run 目录带 `rollback.marker` 时才打开其数据库检查回滚索引标记。
回滚在写入首个回滚记录前持久化该标记，标记不清除；按 run ID 的显式修复不依赖标记。
清理进度的并发版本冲突同样延后处理，保留另一实例的最新进度，不用旧状态覆盖。
普通保存、增量保存和索引修复共用索引发布边界：持有所属 run 数据库写锁，核对保存修订，
修订变化时从同一连接重读当前投影，再写索引并确认清理标记。确认完成前不释放源数据库写锁。
终态回滚之后的普通投影写入同时重新标记索引待更新；索引写失败后仍可重试。
显式清理使用索引确认返回的操作版本保存其他进度，不再单独清除索引标记。
per-run 数据库是恢复依据；索引缺失时仍读取其 checkpoint 和 journal，删除墓碑仍禁止加载。
真实存档损坏或读取失败不会被当作索引警告忽略。

`RollbackRecoveryInfo` 提供 `operation_id`、`checkpoint_id`、`phase`、`restored_paths`、
`pending_paths`、`errors` 和 `warnings`；`pending` 仅对 prepared/restoring 为真。
路径按文件操作记录，多次修改同一文件时可能重复，不能把项数当作不同文件数。

未完成操作不会因 load 自动继续。该 run 的新回合、resume、compact、wake、保存与新增 checkpoint
被阻止，也不能开始另一项回滚；查询、显式重载和用户选择恢复方式仍可进行。
裸 `/plan` 退出已开启的计划时，也在改变状态之前返回 blocked；计划原本关闭时保持无操作。
clear 或切换 run 不会删除原 run 的恢复记录。SQLite 恢复操作由记录版本、保存修订号和进程锁保护；
prepared/restoring 期间拒绝该 run 的普通持久化写入，也拒绝独立 SQLiteRunStore 实例的写入。

- `/rollback --retry [--force]` 或 `AgentSession.retry_rollback(force=False)` 继续保存的计划，
  不重新选择目标。只对有执行意图且当前文件已符合预期恢复状态的步骤作幂等确认。
  普通文件出现外部修改时默认拒绝；显式 force 可覆盖未完成路径，也可重做已确认恢复后又被修改的路径。
  force 仅授权当前调用，不保存在计划中；后续重试或重启后必须再次明确指定。
  force 不允许覆盖被替换成符号链接、目录或其他非普通文件的路径。
- `/rollback --abandon` 或 `AgentSession.abandon_rollback()` 放弃未完成回滚。
  它保留当前文件、原会话及历史记录，并向历史写入已恢复/未恢复路径和失败说明；不会宣称工作区恢复原状。
  当前路径变为符号链接、目录或不可读取时仍可放弃；无法确认已恢复的路径保留为未确认，不据此改写文件。
  解除执行限制前补做完整 journal 恢复：已完成调用不再执行，started 无可靠终态时标为 unknown，
  批次停止规则及尚未执行的尾部调用保持原语义。对账或保存失败时要求重新加载。
  发布对账投影时在同一事务内核对放弃提交时的投影指纹；另一实例已保存新内容则拒绝覆盖并要求重新加载。
  journal 和清理进度的独立更新不属于投影变化，不导致误拒。
  放弃说明先持久保存；若工具批次仍未闭合，等工具结果齐全后才追加到模型历史，避免打断调用与结果的配对。
- committed/abandoned 后的清理可通过 retry 再执行，也会在加载该 run 时重试。清理仍未完成时，
  下一次新回滚会被拒绝，防止覆盖未完成清理的记录。

SQLite 恢复记录支持异常进程中断后继续；memory 只保证同一进程、同一 store 的恢复。
两者都不把文件系统和数据库变成一个原子事务，也不承诺硬件断电后的耐久性。
当前支持 SQLiteRunStore 配合同一数据库的 SQLiteToolInvocationJournal，
以及 InMemoryRunStore 配合 NullToolInvocationJournal；不兼容组合在恢复文件之前拒绝操作。
公共 Client 的恢复方法见 [SDK 中的未完成回滚](#sdk-rollback-recovery)。

旧计划子图节点的快照可加载但不可继续执行；旧 review-loop 状态归一为 inactive 并提示。
正常最终回答是 waiting，须新输入，不用 resume 强行继续。
定位：`core/persistence/`、`core/runtime/rollback.py`、`app/runtime/`；测试在 `tests/core/persistence/`。

<a id="plan-mode"></a>
## 8. 计划模式与交互

plan mode 改变交付阶段，不改变已配置工具、普通审批、路径策略或沙箱。
调查、复现和验证照常；正式实施等待计划批准或用户明确转入执行。

### 状态与历史提醒

`run.state.data["plan"]` 保存 active/task/entered_by/file。`/plan <task>`、`@planner <task>`
或 enter_plan_mode 激活；普通输入不退出；获批 exit、裸 `/plan` 或 Session 显式退出才清状态。

- enter 首次成功受每轮一次与 `--no-auto-plan` 限制；已激活时先返回 entered=False，
  不覆盖任务、文件或标记。UI-only plan_entry=already_active，不能显示成新计划。
- 状态提醒追加到真实 user-role history，`carry=False`；比较最新 SUMMARY 后最后一条完整提醒去重。
  普通/wake、整批工具落库后和恢复入图边界补齐；pending batch 未闭合时延后。
- compact 后重新生成当前状态；显式退出的 off 提醒不是批准，不否定仍有效的批准与最新用户请求。
  从未进入计划不生成 off 提醒。文件指针变化会更新提醒。
- 不另持久 activation id，不做每窗口浮动注入、不换 system 或 planner profile。

### 计划文件与工具注册

PlanFileStore 在持久 run 的 `plan/` 或 memory run 的惰性临时目录中保存命名文件。
名称 basename-only、`[A-Za-z0-9._-]`、自动补 .md、限长；不能信任模型传入路径。
`austere://plans/` 支持列目录和读取多个计划；URI 和真实路径都只读，写入仅经专用工具。

| 工具 | 状态与副作用 |
|---|---|
| write_plan | 显式名字 > 会话指针 > 自动 plan-N；成功置位指针，已有名字可重写 |
| update_plan | 仅改指针文件；精确替换，多匹配需 replace_all，未命中有提示 |
| exit_plan_mode | 必须已激活、本会话成功 write_plan、指针文件非空；不能提交上次会话遗留文件 |
| enter_plan_mode | 首次激活或幂等确认，不接管已有计划 |

激活重置指针；exit/update/preview 都只认该指针。write/update 是 SAFE、零审批、不停止批次，
修改产生 display_diff；TUI 起草不反复展开正文。每个 run 可保留多份计划，批准后仍可按 URI 回读。

提供 plan_state_provider 时三个 plan-only 工具恒注册，并要求 plan_file_store/current_run_id；
它们豁免 tool_selection，模式外在审批前拒绝。enter 另由开关与 selection 控制，headless 默认不开 enter（SDK 为 `auto_plan`）。
explorer 结构性不注册所有计划工具，也拒绝显式规划。

### 审批、批次与恢复

exit 按名称 REQUIRE_APPROVAL：manual/auto_edits 走人工，headless 无回调拒绝；auto 在回调前自动批准，
除非 `PolicySet.review_plans_in_auto` 为真（CLI/TUI/eval 关闭，公共 SDK 默认开启，见[计划审阅](#sdk-plan-review)）。
预览从指针文件取正文，未置位显示错误，不误展示旧计划。人审可批准、批准并启用 auto_edits、
反馈修订、返回用户；反馈进入 denied result，取消保持计划模式并回 human。

获批结果的 `display_metadata.plan_document` 是持久 UI-only 通道：人工路径避免重复展开，
auto 路径必须展示获批正文。它不是 unified diff，也不能放进会进入模型的 provider_metadata。
执行交接由结果和真实历史中的 approval reminder 承载，不再合成 plan_internal/handoff 体系。

enter/exit 的 provider 返回均 stop_batch，后续调用取消；原始 JSON 解析失败在 provider 外，
不享受该保证，故要求单独调用。journal 已保存的成功 enter/exit 在崩溃恢复时重放状态与停批：
entered=False 不重置，旧无字段成功记录按首次激活处理；文件写入本身已持久，不重复执行。

定位：`core/runtime/plan.py`、`core/tools/implementations/plan_mode/`、`core/persistence/plan_file.py`、
`app/runtime/reminders.py`；流程测试 `tests/app/test_plan_mode_flows.py`。

<a id="tools--mcp-details"></a>
## 9. 工具、策略与执行隔离

ToolExecutor.execute 是唯一工具入口，统一策略、审批、调用和审计。不要在节点或 TUI 再实现权限判断。
工具实现、协议和流程分别在 `core/tools/implementations/`、`contracts/`、`flow/`，装配在 `assembly/`。

### 工具表面与结果通道

- `FilteredToolProvider` 在 list 层裁剪，deny 优先；保留 owning provider 的 preview/preflight/close，
  不能漏掉 MCP 清理。计划豁免见上章。指导也随实际列表裁剪，不能宣传未暴露能力。
- 主 agent 默认第一方包括 filesystem、执行、web、任务、用户问题和启用的 skill 等；
  Git 专用工具仅 explorer 默认注册，主 agent 经 Bash/Shell 使用 Git；
  MCP 仅显式配置才开启。直接装配 task tools 需 task_state_provider。
- task tools 是 SAFE 但会修改/删除 RunState.data.tasks，不是无副作用只读工具。
  ask_user_question 是独立用户输入协议，auto 不自动回答；无人值守应裁剪或接回调。
- calculator/time/text/regex/json/date/hash 辅助 builtin 保留实现和导出，但不默认注册，需显式选用。
- display_diff 与 display_metadata 持久化但不进 LLM 投影；provider_metadata 是协议数据，会投影。
  不用展示字段偷渡模型协议，也不用协议字段装 UI 内容。
- 长输出按 `OutputPersistenceKind`，不按工具名判断：FOREGROUND、BACKGROUND、WEB_FETCH
  分别处理；web_search 不设置持久化 kind。50,000 字符上下文上限与工具内的摘要退化阈值分开。

<a id="approval"></a>
### 审批与安全审查

ApprovalMode 是 PolicySet 字段，不是 UI 状态。默认规则下：

| 模式 | REQUIRE_APPROVAL 后的处理 |
|---|---|
| manual | 不运行 LLM reviewer，向用户请求批准 |
| auto_edits | 自动批准 READS_FS/WRITES_FS；execution command 可进入安全 reviewer |
| auto | 自动批准此类调用，包括 DANGEROUS；不绕过明确 DENY，也不回答用户问题 |

用户记忆的 bash 前缀装成 ALLOW 规则，排在 REQUIRE_APPROVAL 前，在各模式都生效；
hard DENY 更早。因此 manual 的精确含义不是“每条命令必弹窗”，而是未被用户预授权的审批调用走人工。

reviewer 只是减少摩擦，不是安全边界：

- 仅 auto_edits、带 command、需要审批且未获自动批准的执行调用进入审查。
  按实际执行是否受 OS 沙箱约束选择 profile，不能根据声明或混合 MCP 模式猜测。
  sandbox=false 不经 reviewer 放行。
- safe 单次批准并记 `llm_safety_review:safe`，不写前缀记忆；uncertain/dangerous 回人工。
  失败、超时（默认 12 秒）、非法 JSON 不自动批准。截断的审查输入即便答 safe 也降为 uncertain。
- command/explanation/prefix 都是不可信输入；原因语言只由 explanation 推断固定语言标签，
  不把 explanation 原文拼入可信指令。categories/evidence 是解释元数据，不改变决策映射。
- 两个 profile 由共享规则块加差异块拼装，规则只写一处。沙箱审查可接受受约束的常规项目
  构建/测试/锁定依赖；VCS 状态变化与丢弃未提交改动、新包安装、区外读写、凭据读取、对外暴露
  端口或隧道、批量破坏与外传仍保守处理。沙箱只约束文件写入，所以向沙箱外进程或 daemon
  委托的命令（信号、docker、osascript/open/launchctl、已有 tmux 会话、ssh、本地服务）
  至少 uncertain。读取 `/tmp` 下非机密文件和私有 `$TMPDIR` 视为区内，删除或覆盖 `/tmp`
  仍至少 uncertain。没有额外 regex/lexer“证明命令安全”的保证。
- harness 注入的可信上下文：工作区根目录、执行 shell（沙箱 `bash -c`、POSIX 宿主
  `/bin/sh -c`、Windows PowerShell/cmd）、仅沙箱 profile 的额外可写目录（expanduser +
  realpath 后），以及仅当 `run_in_background` 为字面 true 时的固定后台标记行；这些都
  不拼入任何参数原文。
- 已知残余风险：auto_edits 自动批准文件写入，而 HOST profile 仍把运行项目测试/构建判为
  safe，所以“先改测试或构建脚本再运行”可能在宿主机上无人确认地执行代码；reviewer 只看
  命令文本，无法发现。行为评测用 `scripts/safety_review_eval.py`（调用真实模型，不进
  pytest）配合 `scripts/safety_review_corpus.jsonl`。
- reviewer 为独立懒 client，可配置专用模型，默认回退当前主配置；凭据查询也延迟，
  缺 key 在真正审查时降为 unavailable，不阻断不需要 reviewer 的会话。
  settings 形状/别名/timeout 错误仍启动失败。
- headless 的非 safe 结果走拒绝端口，不悬挂等待不存在的人；manual 默认不审查。

<a id="filesystem"></a>
### 文件系统、范围与预览

路径支持绝对、相对首个 workspace 和已注册 `austere://` URI。公共路径规则统一走
`filesystem/paths._resolve()`；toolset.py 保持 facade，不在每个工具添加独立路径预检。
文件系统是进程内 I/O，不经过 shell OS 沙箱，范围必须在工具层判断。

- 默认 rg（存在 ripgrep 时，遵守 gitignore）；否则纯 Python grep。schema/指导跟随实际工具。
  grep/find 默认排除依赖、VCS、缓存目录；no_default_exclude 可关闭，显式目标仍可读取。
  grep 跳二进制与超过 10 MB 文件并报告计数/部分路径，不跨行匹配，^/$ 为行边界。
- 区外文件系统/Git 目标动态升级 DANGEROUS；manual/auto_edits 人审，auto 可自动批准。
  不能把普通 READS_FS/WRITES_FS 的自动批准写成区外行为。
- Git metadata 写入也升级：检查未解析路径的 .git 段、realpath 的 .git 段、以及已发现 gitdir/commondir
  包含关系。`.gitignore`、`.gitattributes`、`.github` 不命中；读 metadata 不因此升级。
- 风险原因/目标通过临时 RiskResolution 给审批 UI，区外优先于 git metadata；不能分类仍升级但不编理由。
  这些信息不进入结果、provider metadata、journal 或 checkpoint。
- 区内 write/update 原子写、保留 mode、记录 rollback mutation。区外写返回 UNTRACKED，不保存回滚
  快照，结果正文不带 diff；区外 update_file 把审批时可见的 diff 存入 UI-only display_diff
  （受上限约束），区外 write_file 执行时不读旧文件、不带 diff。审批前 preflight 只验纯参数，
  不能向模型泄露匹配片段/次数或相等性。人工 ToolPreview 可看完整 diff，预览失败不放宽执行校验。
- update_file 精确匹配，多匹配未指定 replace_all 则失败，零匹配带恢复提示。
  执行结果 diff 预览上限 65,536 字符；完整大 diff 以临时 full_display_diff 交 preparer 保存后清空，
  持久引用在 UI-only display_metadata.diff_output，不能用会进入模型的 output.persisted。
  区外不生成 diff 文件，保存失败不撤销成功写入；回滚清理相关 diff 输出。

<a id="filesystem-search"></a>
#### 文本搜索结果与执行替代

主 agent 与 explorer 均保留 rg/grep；工具名称、参数与后端选择不随输出格式改变。
存在执行工具时，对普通文件做文本搜索，专用搜索与 bash/shell 搜索平级、按需选择，不要求先尝试专用搜索：
专用搜索提供紧凑、分组、有上限的结果；需要工具不具备的参数或匹配语义、跨行匹配、完整枚举/计数或管道时用 shell，
并保持范围收窄、输出有界。基础 Tool use 条款中"专用工具优先、做不到才回退执行"的原则以文本搜索为例外。
读文件、列目录、按名称/路径查找文件及元数据仍优先专用工具，shell 只作兜底。现有策略、审批及沙箱约束继续适用。
没有执行工具的表面不注入该建议；`austere://` 不能交给 shell，只能通过资源感知工具收窄查询或按行读取。

rg/grep 返回 `ToolResult`：

- `text` 为模型可见的紧凑文本，先列返回数量、范围与覆盖警告，再按文件分组；每个文件路径只列一次。
  `N:` 标记匹配行，`N-` 标记上下文，`--` 分隔不连续片段。重叠上下文去重，匹配行标记优先。
  路径/摘要值和正文中的控制字符以转义形式显示，不产生伪造的标题或行；普通正文保持可辨认。
- `data` 保存结构化结果，包括原有 matches/context、实际参数、计数与跳过字段。程序消费者读取 data，
  不再对 text 做 JSON 解码。模型投影不携带 data，持久化仍分别保存 text/data；旧历史正文不迁移。
- 成功和无匹配为 `status="ok"`；参数、正则、路径及后端错误为 `status="error"`，不能当作无匹配。
- 既有结果数量、深度及上下文限制不变。达到数量上限时明确提示覆盖可能不完整，返回数量不是全部数量；
  `data.truncated` 仍采用原有保守判定。匹配或上下文正文超过 500 字符时仍裁剪，并添加 `text_truncated`
  元数据及可见的 `[text truncated]` 标记。
- grep 的二进制/过大文件跳过计数与过大文件列表保持可见；超过列表上限时明确提示还有未列出的文件。
  无匹配不证明被跳过、未覆盖或被裁剪的内容不存在目标；输出不会额外承诺搜索遍历完整。

实现：`core/tools/implementations/filesystem/search.py`、`search_result.py`、`toolset.py`；
指导：同目录 `instruction.py`。`find_files` 等其他工具仍保持各自原有返回格式。

<a id="filesystem-images"></a>
#### 图片读取、恢复与 wire shape

read_file 以 magic 而非扩展名识别 PNG/JPEG/GIF/WebP；仅真实路径，resource URI 仍是文本接口。
10 MiB 上限，offset/limit 忽略并说明。vision gate 缺失/异常/非 True 都返回元数据，不附 pixels；
有门但模型不支持时提示用户配置，无门的 explorer 不给无效配置建议。

图像 artifact 与用户附件共享存储/物化。journal 省略字节时，恢复从 local_path 一次补读并校验大小；
同大小替换是已知剩余风险，失败降级 unavailable，不能让 load_run 抛出。
Anthropic 用 tool_result image；Chat Completions 在 tool 文本留稳定占位，连续 tool run 后注入
一个 user 图片消息；Responses 仅含图时使用 function_call_output content parts，纯文本保持原形。

<a id="git-read-only-tools"></a>
### 只读 Git

主 agent（CLI/headless/SDK，包括自定义 prompt profile 和计划模式）不注册第一方 Git 工具，
explorer 保留以下五个工具。底层 `FirstPartyToolConfig.git_tools_enabled` 默认 false，
直接装配需显式启用；runtime 按 explorer 角色启用，现有 tool_selection 仍可进一步裁剪。
指导随实际工具列表注入；此规则不限制显式配置的 MCP Git 工具。

git_status/log/diff/show/refs 为 READS_FS；都接受可选 repo_path。显式构建 Git provider 时，
未启用范围收紧则允许从子目录发现外层仓库；explorer 的 git_confine_to_workspace
额外检查发现的 git root，不能向外走。
命令调用前拒绝以 `-` 开头的 revision，并插入 `--end-of-options`，避免 ref 变成输出/执行选项。

| 工具 | 输出与缩小范围 |
|---|---|
| git_status | 结构化工作树状态 |
| git_log | 默认省 body；过滤 author/date/path/ref，include_body 超过工具内阈值则去 body，不生成截断 JSON |
| git_diff | unstaged/staged/inter-ref；stat 直接文件级 numstat |
| git_show | 单 commit 元数据与 patch；stat 返回原生统计而非 patch |
| git_refs | 分支/tag/跟踪信息 |

diff/show 超过约 20k 字符且多文件时退化为文件统计，再按 path 重查；单文件或统计失败返回原文。
更外层的 50k 持久化限制仍是兜底，不能保证任意大 bodyless log 都完整内联。

<a id="sandbox"></a>
### 沙箱与环境

macOS Seatbelt、Linux bubblewrap 限制**写入**，不隔离网络或全局读取；host 无 OS 隔离。
执行工具 blocklist 不是安全边界，人审也可被用户选择的 auto 模式省略。

| 入口 | 无可用后端时 |
|---|---|
| CLI 显式 sandbox | 失败，不静默降级 |
| Linux/macOS CLI 隐式默认 | 优先 sandbox，不可用时提示并转 host |
| Windows CLI、SDK/headless 默认 | host |

resume 只固定显式模式；隐式默认在当前主机重解析。
写集包含 workspace、运行临时目录、共享 /tmp 与 /var/tmp，macOS 还包含工具链需要的 Darwin temp/cache。
`sandbox.writable` / `--sandbox-writable` 仅扩大 shell 写集，不改变 filesystem 工具的 workspace 范围。

#### 额外写根与 Git metadata

额外根必须是存在的目录，expanduser/realpath、去重、按文件身份比较；拒绝根目录、home 及其祖先、
/etc 与凭据目录的祖先/后代。父目录若已可写也拒绝，防止替换根为 symlink 后扩大下一次执行权限。
CLI 整体覆盖文件列表，显式空值清除；host 忽略并告警。

每次命令发现 workspace/额外根的 .git、worktree/submodule pointer、gitdir 和 commondir，作为只读区域。
Seatbelt 还按任意深度 .git 段保护新/嵌套仓库；bwrap 无模式规则，嵌套/新建仓库是 Linux 剩余边界。
symlink .git 要求后端能保护链接本身，不能只保护目标：未知后端或 bwrap 不满足时拒绝 sandbox 执行。
硬链接 alias 与 bare *.git 不在这层防护承诺内；深层 separate-git-dir 的发现也有限。
GIT_OPTIONAL_LOCKS=0 让只读命令不刷新 index.lock；写 Git 状态需要 host/escape。
远程 push 不能由本地文件写围栏控制，因为网络仍可达。

#### 单次 escape 与失败提示

sandbox=false 是模型明确重发的一次 DANGEROUS 调用，用于真正需要 host 且无沙箱兼容替代的操作。
manual/auto_edits 人审，auto 仍自动批准；reviewer 不放行 escape。host schema 不列此参数，
传 true 也不能把 host 调用变成受限执行。

前台受沙箱命令非零退出且输出像写权限失败时，追加 `[sandbox hint]`，保留
sandbox_denial_suspected 审计标记；模型看到提示，marker 本身不投影。
只检测实际 sandbox 前台失败，不含 host/escape/background/timeout；截断后提示仍保留。
harness 不改参数、不代发逃逸；用户取消/崩溃仍按普通 invocation/journal 处理。

#### 环境与剩余限制

host 继承用户环境（重定向 TMPDIR 类变量）；sandbox 过滤敏感值，但 HOME 保持真实 home 供读配置。
XDG_CACHE_HOME、npm/yarn 缓存与 TMPDIR 重定向，config/data 不整体换成空 home。
home 写入失败应考虑每命令重定向或申请 escape，不按错误日志建议盲目 sudo/chown。
`--minimal-env` + `--env-allow` 可进一步收窄，但环境过滤不是秘密隔离保证。
无网络隔离、无单进程 CPU/fd/地址空间限制；普通执行靠 timeout/进程组收尾，后台靠显式管理。

<a id="execution-and-mcp"></a>
### 执行与 MCP

bash/shell 关闭 stdin，临时文件捕获 stdout/stderr，超时有界清理进程组/树并返回 partial。
同步工具经 to_thread 不阻塞 loop。增量读取按字节 offset，保留拆开的多字节字符和末尾 CR，
写端结束后 flush_partial；CRLF/CR 正规化为 LF，避免 live 与提交记录不同。
禁止的宿主危险命令与删除根保护继续有效，但不宣称覆盖所有危险 shell 表达式。

MCP 仅显式配置启用；支持 stdio、streamable-http、legacy sse，HTTP 需 URL。
外部工具与内置共用名字空间，重名启动失败。bearer/env 占位、默认风险/逐工具覆盖、TLS/代理配置
见 [config/README.md](../config/README.md)，不在本章复制 JSON 模板。单次 MCP 调用的超时与传输故障只让该调用
返回工具错误，下一次调用自动重连；时限配置与错误文本见 [超时与调用失败](../config/README.md#mcp-timeouts)。
Windows 使用 shell/output/kill 对应工具族，不假定 POSIX 命令可移植。

<a id="windows-shell-encoding"></a>
#### Windows shell 输出编码

Windows 前后台统一采用 UTF-8 输出约定。内部启动器在独立隐藏控制台设置输入／输出代码页 65001，
随后原样启动 pwsh、Windows PowerShell 或 cmd；PowerShell 保留 `-NoProfile`，不加载或修改用户 profile，
不向命令正文插入初始化语句，不替换 HOME／USERPROFILE，也不改变父终端代码页。
启动器继承捕获文件句柄、关闭 stdin，并传递目标 shell 的真实退出码；初始化或启动失败则明确非零退出，
不静默退回未统一编码的路径。后台 PID 对应管理整个命令进程树的启动器，任务 command 仍是用户原文。

无论 `minimal_env` 如何设置，工具子进程的 `PYTHONIOENCODING` 都覆盖为 `utf-8`；父环境不变。
不额外设置 `PYTHONUTF8`，因此不以此改变 Python 默认文件编码；后台继续设置 `PYTHONUNBUFFERED=1`。
启动载荷只保存目标 argv，读取后删除，不保存整个环境。`windows_bootstrap.py` 是标准库独立入口，
以当前解释器的 `-I -S` 和绝对路径执行，在纯 Python／Cython wheel 中均保留为 `.py`。

命令仍可主动改编码或直接写出非 UTF-8／二进制字节。读取端不猜测其他编码：发现无效 UTF-8 后用替换字符
保留可读内容，并在本次工具结果附加 `[encoding warning]`，不改命令退出码或任务状态。
前台正常／超时结果、后台读取、日志预览和用户终止快照均能报告异常；提示不写回原始日志，
后台结构化输出正文也不混入提示。结果截断后仍保留警告，journal 保留 `invalid_utf8_output` 标记。
诊断仅针对已消费字节；拆开的合法多字节字符与 CRLF 继续按上述增量契约处理。
这不是任意程序的转码保证：合法 UTF-8 字节无法证明原始编码意图，PowerShell 5.1 内部 `$OutputEncoding`
对管道输入的处理也不在本输出约定范围内。本次没有增加公开编码参数；POSIX 默认解码行为不变。

<a id="background-work"></a>
## 10. 后台任务、探索与会话提醒

所有后台通知使用共享 peek/mark drain 与 wake doorbell，不新增平行投递路径。
UI 纯查看不能消费输出或完成通知，定时到期也不直接调用 LLM。

### 通知生命周期

三条注入路径：begin_turn、工具整批结束、idle wake；计划模式同样接收。
所有 user 角色 history 写入都经 `core/context/user_injection.py`：`inject_user_message` 写用户输入，
`inject_reminders` 负责暂缓、carry 拆分、元数据，并按“写入 → mark → 显示事件”顺序执行。
工具批次未闭合时它返回 False，不写入也不 mark。唯一例外是引擎在摘要后重新写入压缩提示、carry 和再生投影；
这是上下文保留，不 mark、不显示。
一次性通知（崩溃恢复、丢失 subagent、中断、bash 完成、subagent 完成、用户 kill、定时提醒）登记在
`AgentRuntimeV2.notice_sources`；带 `has_pending` 的来源可唤醒，`begin_wake_turn` 与
`AgentSession.has_pending_background_wake` 只问登记表。wake 与 begin_turn 共用回合开启与同一次收集。
wake 中可唤醒来源收集失败时直接抛出，不写入、不 mark，不开空回合；其他来源与其他通道仍跳过失败项。
工具通道只在批次第一个 observation 的占位处收集一次。
checkpoint 先于任何写入；失败不能吞通知。doorbell 只降低延迟，正确性依赖 drain。
`--no-auto-wake` 关闭空闲唤醒，不关闭下一正常注入点的 bash/explore 通知；排队用户输入优先于 wake。

<a id="time-context"></a>
### 时间上下文

system prompt 不含日期（否则每回合都会让 prompt cache 失效），当前本地时间改由 runtime reminder 承载：
`Current local time: 2026-11-02T14:03+08:00 (Monday)`，分钟精度、本地 UTC 偏移（随 DST）、固定英文星期。

- 通道：`ReminderService.time_context_reminders` 注册为回合开启 provider，排在通知源之后、计划状态与
  任务快照之前，因此用户消息回合和空闲唤醒回合都带一份；它不是通知源，不会单独触发唤醒。
  steer 批次写入后在同一 run 追加一份（多条 steer 只追加一份）；它还注册为 summary provider，
  每次摘要后重新生成。
- 位置与生命周期：追加在用户消息之后，与其他 reminder 同一入口；`carry=False`，压缩时丢弃旧值而不携带。
  无显示事件，不进入 TUI、`history()` 可见消息或回放。每次约 30 token，存档保留注入时的值。
- 开关：`RuntimeOptions.time_reminder` 直接构造时默认 False；CLI 与 SDK 装配经 `resolve_time_reminder`
  解析，优先级为 `ClientConfig.time_reminder` / Host `time_reminder`（`None` 表示未设置）>
  [`setting.json` 的 `context.time_reminder`](setting_json/README.md#时间上下文) > 默认开启。explorer 子 agent 固定关闭。
- 定位：`app/runtime/time_context.py`、`app/runtime/reminders.py`、`app/runtime/steer.py`；
  测试 `tests/app/test_time_context_reminder.py`。

<a id="background-output"></a>
### 后台输出读取与取消

run_in_background 返回 task id/pid；output 读取增量，kill 管理进程。任务按创建 run 归属，
其他 run 不能读取/终止；直接嵌入无上下文的任务保持原无限定语义。
output 是 READS_FS，kill 是 MANAGES_PROCESS，后者不是无副作用读取且参与 rollback 未知副作用审计。

- output 的 wait 默认 0、最多 120 秒；先验存在/归属，退出或预算到达后返回状态和输出。
  等到退出也走同一 read/mark，不是第二条通知通路；明确区分仍运行但 wait 超时。
- 输出完整性与状态来自同一次退出观测；读取后才观察到退出时补读尾部，避免报退出却遗失日志。
- 取消不能推进 read_offset/exit_notified。cancel_event 结束线程等待，defer_tool_commit
  将二者延至 invoker 最后取消点之后一起提交；无 invoker 的直接调用才内联提交。
- 工具观察追加后的上游 step 丢失仍可能产生“已执行、结果未持久化”，不伪装成事务回滚。
- 正常 output 已读退出会抑制重复通知；模型 kill 也抑制，因为模型已知。
  task 日志在进程退出/确认 kill 清理，后台 Python 使用 PYTHONUNBUFFERED=1。

<a id="explore"></a>
### 只读探索子 agent

explore 的 core 只依赖 SubagentExecutor 协议，app 通过 FirstPartyToolConfig 注入完整 headless runtime。
其职责是定义/引用、数据流、分支、测试断言等事实收集，评价、严重度、诊断、设计与验收由主 agent 承担。
输出需真实读取锚点、范围明确的未命中和 Open questions；静态阅读不是测试运行。
这些是 prompt 契约，不是运行时语义过滤器。

#### 工具面、配置与预算

- 子 runtime 是 host/manual、memory run store、deny-continue 交互端口；审批调用自动拒绝但反馈给模型继续探索。
  SAFE/READS_FS 面还排除 explore 自身、无任务的 bash_output/shell_output、skill、task tools 与所有计划工具；
  名称过滤同时作用于模型工具表和直接 invoke。
- explorer 构造器 fail-closed 验证只读面、无 memory/skills/嵌套/提醒/vision；Git 根限制 workspace。
  第一方 Git 工具在装配时启用，注册与范围限制分别控制；详见[只读 Git](#git-read-only-tools)。
  指令只有环境、项目文件、实际 read/git 指导，不带不存在的 shell/审批操作建议。
- task_summary 是展示标签，不送子模型；逐次消息只带 TASK 与 OUTPUT CONTRACT。
  子模型冷启动，不继承主对话；主 agent 对关键结论亲自核证，不重复整项探索。
- settings 在父 executor 构造时深拷贝，不每次读磁盘或 dotenv；None 仍表示无文件配置。
  子模型默认继承父 provider/model，但预算、threshold、steps、retry 来自子模型自己的文件配置，
  不继承主 CLI/SDK runtime 覆盖或临时 effort。独立配置和运行中的子任务不随切换改变。
- 默认总 timeout 1200 秒、并发上限 8；无专属 spawn steps 上限，通用 max_steps 仍可配置。
  token_budget 是工作上下文，不是累计费用预算。
- 75% 墙钟/压缩水位或第一次摘要发 wind-down，90% 墙钟或重复摘要发 finalize。
  回流只取最终消息，不用过程旁白冒充答案；无最终消息明确说明。失败/超时返回 partial 与原因。
  asyncio timeout 的 expired 判定防止取消被吞后误报为普通 partial。

#### 同步、后台与答案保存

后台能力由前端门控：TTY CLI 有 registry，默认后台；piped/headless/公共 SDK 默认同步。
HeadlessRuntimeConfig 可显式启用，但需宿主消费后续通知；公共 Client 经 `background_explore` 开启，
见[SDK 后台任务](#sdk-background-tasks)。
无 registry 时 schema 不列 run_in_background，也不承诺后台结果。

registry 在新的 contextvars.Context 中创建 task，避免继承已结束的工具 sink。
完成先保存规范答案到只读 `austere://subagent/<id>.md`，再发通知；同步完成有 store 时也保存同形答案。
保存失败明确降级，回滚保留子答案；忘记文件名可按内容搜索该 namespace。
通知短答案内联，长答案预览+URI，标签消毒不等于展示截断。

用户 stop 不杀后台子任务；subagent_kill、clear、close 是终止路径。
registry/task 不跨进程恢复；load 扫稳定 spawn/completion/kill/lost 标记生成一次丢失提示，
已有落盘答案仍可读。实时 progress 不进 run.events，完成事件持久化供回放。
答案正文、模型/usage、task id 不必都展示在 TUI 完成块，但保留在结果/metadata。

<a id="background-chips"></a>
### 用户终止与展示边界

后台 shell/explore 状态行、面板与详情页读取是纯 peek：`running_task_rows`、
`peek_task_output_tail`（日志末尾，另开句柄读取，不推进 `read_offset`、不置退出通知标记）与
`rows_for_display`（含有界的最近动作）。键位、焦点、双击确认和渲染约定见
[TUI 契约](tui_contract.md)，不让 TUI 直接操作 registry。

用户确认 kill 走 `AgentSession.kill_background_task → app/runtime/task_control`：
终止、保存剩余日志、暂存 UserKillNotice；通知也经 begin_turn/工具批/wake，在计划模式可达。
模型 kill 抑制完成通知，用户 kill 则必须另告知模型；成功 kill 也响 doorbell。

- 已退出/完成任务拒绝 kill，保留正常完成通知，不谎称用户导致退出。
- bash 用户 kill 在发信号前标记任务，直到保存日志后移出注册表；其间模型的 output/kill 返回
  “terminated by the user”，不提交读取，也不把这次死亡报告为正常退出，结束只由 kill 通知说明。
- 模型与用户并发 kill 同一任务时只有一方认领：bash 以移出注册表的一方为准（用户 kill 已标记时归用户），
  后到的用户 kill 视为已退出、不暂存通知；子代理在收尾确认前每次 kill 都返回仍在终止、可重试，
  确认结束后由第一个观察到结束的请求认领，其余得到已终止。
  结构化标记只在 Agent 第一次得知结束时附带（任务上的 `end_reported`，完成通知送达或读取提交时设置）：模型的 kill
  在本次（或之前未确认的一次）真正终止时于 `display_metadata.background_kill` 带任务 ID；`bash_output` 读到退出、
  或 kill 一个已自行退出的任务时带 `background_exit`。供 SDK 等观察者判断归属，不从文本或任务消失推断。
- bash 剩余日志从 offset 0 保存至 tool-output 的 bash-killed 文件；无 store 时内联尾部，
  该无 journal 引用文件不随普通 rollback pruning 删除。
- 子任务保留 `[killed subagent task '<id>']` lost-scan 标记，不能改写协议字面量。
- UI 只有在 notice 确实入 mailbox 且有 auto-wake 保证时才抑制即时回执。
  clear/load 和成功回滚丢弃 mailbox 前记录待通知 kill id，避免静默遗失；无 auto-wake 可有保守重复回执。

在途 kill 与已入 mailbox 的通知不同：await 前捕获原 Run 实例，返回时若仍是同一实例则正常暂存；
若 run ID 已改变则丢弃。相同 ID 的 load/rollback 更换实例后，只有恢复历史仍包含该任务的 spawn 才投递。
subagent 通过结构化 spawn task ID 判断；shell 通过创建时捕获的 `spawn_invocation_id` 匹配后台工具观察。
没有 invocation 身份的直接嵌入 shell 任务跨实例时不投递模型通知，用户仍收到即时回执。
已暂存 kill 的 subagent 不再同时收到 lost 通知，其他丢失任务仍正常通知。
已在 mailbox 中的通知保持前述整体清除规则，不因任务在 checkpoint 前创建而跨回滚保留。

<a id="session-reminders"></a>
### 会话提醒

reminder_create 注册通知，不是命令或新授权。默认一次，显式有限 max_notifications 才重复；
下一间隔从上次投递进模型历史开始，忙时每条最多一个 pending，不补发积压次数。
list 纯查看，cancel 取消 timer 及未投递通知；正整数间隔/次数、非空消息最多 2000 字符、最多 50 条活动提醒。

- 工具在 CLI TTY 且 auto-wake 开启时列出；piped/headless 默认不提供，explorer 禁止。公共 SDK 经
  `ClientConfig.reminders` 开启，“到期唤醒空闲 Agent”要靠宿主的 `wait_for_wake()` 循环（见[SDK 唤醒](#sdk-wake)）。
  三个工具 SAFE，但不豁免 tool_selection。后续操作仍走普通策略/审批。
- event-loop timer 用单调时钟；工具 created_at/next_due_at 为本地偏移 ISO 8601 秒精度，
  考虑目标时刻 DST；无 next 为 null，时间溢出在注册前拒绝。
- 到期记录 scheduled_due_at、同步注入边界采样的 delivered_at、is_final；
  后者不是模型执行跟进的时间。回放保留原值，旧记录缺值不伪造。
- timer callback 只标 pending 并响 doorbell，实际投递复用共享 drain。
  stop 保留 timer；close/clear/load/rollback 取消所有 timer 与待发通知。
- 仅 RunState.data.reminders 审计账本持久化，不保存 timer/调度 deadline/listener。
  load 不恢复计时，原活动记录失效并产生一次说明；完成/取消记录不算丢失。
  说明在入历史前可序列化，工具缺席也能投递，pending batch 闭合后再投递。
- rollback 失效保留的活动记录，未来创建的记录随时间线消失；不重启旧 timer，不盲重放 interrupted create。
- REMINDER_DUE/INVALIDATED 在模型通知后发射，durable；无专用 chip/panel。
  消息是数据，不覆盖当前请求、权限或计划状态，失效不是自动重建授权。

定位：`app/runtime/reminders.py`、`task_control.py`、`core/tools/implementations/shell/background.py`、
`subagent/background.py`、`app/subagent.py`。跨层验证从 `tests/app/` 的 subagent/reminder/plan 测试进入。

<a id="resources"></a>
## 11. 资源、网页问答、skills 与 memory

`AustereResourceResolver` 按 capability 与 namespace 分派，URI 不是 shell 路径。
注册条件是实际注入的 store/registry，不是“所有运行时总有六类资源”。

| namespace | 注册条件 | 访问/存活边界 |
|---|---|---|
| tool-output | handler 始终装配，读取能力依赖 store | 只读输出；普通输出随相关 rollback 清理，特殊 kill 日志另有约定 |
| web | WebPageStore | 当前 run 页面材料只读，跨同 run resume/rollback，不跨 run 共用 |
| memory | memory_root + workspace identity | Markdown 持久读写，跨 run；受资源 scope 约束 |
| plans | PlanFileStore | 当前 run 多份计划只读；写入仅专用计划工具 |
| subagent | SubagentOutputStore | 当前 run 答案只读，回滚保留；task 本身不持久 |
| skills | live SkillRegistry | 命名 skill 目录及文件只读，遵守覆盖关系，不混用被遮蔽资源 |

资源 handler 定义文件/目录能力与路径校验，filesystem 工具复用 resolver，不自造 URI 转路径规则。
真实路径访问仍走工具范围策略；只读根保护不等于所有真实路径自动免审批。

<a id="web-search-adapters"></a>
### 网页搜索与适配器

`web_search` 只有一个工具入口；启动时按 `setting.json` 的 `web_search.backend` 选择 Tavily 或 DeepSeek 适配器。
后端在装配时固定，调用中不切换；修改配置需要重启。未配置时默认 Tavily。

- 两个适配器共享 `[Answer]` / `[Results]` 输出契约；Tavily 成功结果保留原格式，DeepSeek 不产生 `[Answer]`。
- DeepSeek 请求 `POST {base_url}/tools/search`，`count` 来自 `max_results`（上限 10）；不发送 `need_content`、`ori_question`、`localization`。
- Tavily 超时是整数 `1..120` 秒；整数值浮点会归一为整数，带小数部分或越界值在配置加载时拒绝，不静默取整或截断。DeepSeek 超时仍为有限正数。
- DeepSeek 的结果正文取 `summary`（为空回退 `snippet`），可附 `date` / `authority`；标题与摘要折成单行，避免 TUI 按 `\n(?=\d+\. )` 切分时误判。
- 每个后端独立解析 `api_key_env` / `api_key` / `base_url`；密钥在调用时读取，缺失只使该次调用失败。错误只报变量名，不报值。
- 无自动回退；408/429/5xx 有界重试，其他 4xx 不重试。`web_search` 仍不设置输出持久化。
- 工具风险仍为 `NETWORK`，分类仍为 `WEB`；审批与 TUI 入口不变。

配置与默认值见[网页搜索](setting_json/README.md#网页搜索)。

<a id="web-page-questions-and-cache"></a>
### 网页问答与缓存

`web_fetch(query, url)` 同步回答一个自包含网页问题，参数都必填。支持 HTTP(S) HTML/XHTML、JSON、
文本/XML，含本地/内网地址；不支持 PDF、图片、本地文件、浏览器渲染、query_resource 或后台查询。
源内容是不可信数据，reader 看不到主会话历史、项目指令、memory 或工具。

#### 获取与缓存边界

保留用户协议，HTTPS 正常证书校验；拒绝空 host、URL 内凭据和超长输入。
不作 IP 范围分类/DNS 预解析；只跟同 hostname 重定向（忽略大小写/尾点，允许协议/端口变化），
跨 host 返回目标要求另一次显式 fetch，不因 IP 相同合并主机。
所有跳转继续验证 URL 并受重定向数、总时限与响应大小限制。NETWORK 普通审批，不经 command reviewer。

WebPageStore 保存 raw/md/带版本 hash 的 json；完整材料原子写完才发布索引。
key 去 fragment、规范 scheme/host/空 path/默认端口，保留其他端口和 query 语义；HTTP 与 HTTPS 不同 key。
仅已观察到的允许跳转建立 alias。每 run 获取串行合并并发，模型阅读可独立；
命中不重新 HTTP 验证，无 TTL/refresh 参数。缺失/损坏为 miss，失败下载不缓存，reader 失败保留材料。
`austere://web/<id>.md/.raw/.json` 与真实缓存路径只读，跨同 run resume/rollback；memory store 仅临时复用。

#### Reader、预算与结果

配置 web_fetch provider/model/timeout（默认总 180 秒）；model 需 provider，显式解析失败不回退。
未指定继承调用开始时主配置。每次独立 client、固定 run/model/retry，关闭/取消收尾；
模型切换影响后续查询（包括 cache hit），不改变在途 reader。

- 短文一次请求，长文按段落/标题分段，约 200 token 重叠，最多八段再综合；长行内部可拆，保存原文不变。
- 输入估算最多 24k token，且不超过 reader 窗口 80%（未知窗口按 32k）。不覆盖生成长度/thinking。
  累计 notes 超综合预算就停止后续阅读，返回已有 notes，不强塞请求。
- 预处理/计数/分段在线程中遵守同一 deadline；文本分块计数并检查取消，tokenizer 初始化不阻塞 loop。
  retry_reset 清缓冲、共享重试消耗同一墙钟。私有 reasoning 不持久化。
- 输出 length/max_tokens/incomplete 明确 partial，不能因综合成功掩盖段落截断；提取不等于原网页完整。
  失败/超时保留已完成发现，综合失败返回 notes，用户取消正常传播。
- 成功结果为答案和最终 URL，仅真实限制加说明，不机械附阅读报告。
  新答案无论长短都尝试存 tool-output；超过 50k 截断并给续读引用，无 store 明示未保存。
  页面缓存独立于答案文件，答案仍走普通输出 pruning。
- display_metadata 保留问题、URL、抓取时间、cache/reader/usage/尝试次数/限制/资源引用，不复制答案。
  获取错误用 web_fetch_error，不误触答案保存路径；reader usage 不进入主模型校准。
  UI 结果契约见[前端接入](frontend_integration.md#网页问答结果)，终端样式见[TUI 契约](tui_contract.md#网页问答展示)。

<a id="skills"></a>
### 技能系统

Skill 是按需手册，不是新的权限层。只把 name/description 放入 manifest，正文由 skill 或 /skill 加载。
研究图是可移植 skill + 工作区文件，不进 RunState，无专用研究工具或 /research；
脚本写入遵守 shell 策略，不参加会话文件 rollback，详细契约见[研究图](research_graph.md)。

<a id="discovery-and-registry"></a>
#### 发现与 registry

优先级 project > global > built-in：`<workspace>/.austere/skills/`、`~/.austere/skills/`（SDK 可用
`skills_dirs` 换成多个目录，见[资源路径](#sdk-resource-paths)）、`core/skills/builtin/`。目录名决定 skill 名，frontmatter 的不匹配 name 忽略；无 description 跳过。
目录/描述按会话缓存，reload 重扫；正文每次 live 读，新增/移除/改 frontmatter 需 reload。

<a id="the-skill-tool"></a>
#### skill 工具与资源

启用 skills 时注册 SAFE skill 工具与 manifest；返回正文、bundled 文件 URI、脚本真实执行路径和解释器。
脚本读取不执行，URI 不能给 shell；缺资源不从低优先级版本补齐，拒绝穿越/逃逸 symlink。
命名 skill 目录支持读取/metadata/listing，根发现用 /skill；URI 一律只读。
缓存正文丢失/非 UTF-8 返回明确错误并提示 `/skill reload`，不只包装为不透明 provider 异常。

<a id="the-skill-repl-command"></a>
#### /skill 命令

`/skill [list | reload | <name> [task]]`：list 列来源与描述；reload 同时刷新 manifest/instructions；
带 task 时加载正文并作为普通用户任务前缀，不创造独立 graph。

<a id="built-in-skills"></a>
#### 随包技能与浏览器检查

随包技能通过 package-data 分发，目录是唯一名称清单，不在多处维护副本。
`minimax-tts` 通过独立 Python helper 调用 MiniMax WebSocket 语音合成，
输出本地音频并支持已有音色及参数调节；使用、凭据环境与错误处理说明统一在
[MiniMax TTS skill](../austere/core/skills/builtin/minimax-tts/SKILL.md) 维护。
`chrome-screenshot` 是独立 Python helper，不是浏览器 runtime 工具；Playwright 是默认运行依赖，
普通 `uv sync` 即安装，空的 `browser` extra 仅兼容旧安装命令。浏览器本体不由同步、构建或启动隐式下载。
使用 Playwright 配套 Chromium（`channel="chromium"` 新无头模式），不依赖或回退系统 Chrome；
临时 profile/隔离 context、`chromium_sandbox=True`，不用日常用户 profile。
macOS Seatbelt 下仍需普通人工批准的 `sandbox=false` 路径。
Linux 截图浏览器使用独立临时 `XDG_CONFIG_HOME`，不改变全局 shell 的配置读取行为；
作用域、显式变量覆盖和清理规则见[技能说明](../austere/core/skills/builtin/chrome-screenshot/SKILL.md#linux-configuration-isolation)。

在启动 Playwright manager 前选定持久绝对缓存路径，优先保留用户显式配置的 `PLAYWRIGHT_BROWSERS_PATH`；
相对路径和特殊值 `0` 不静默改写，先要求为本 skill 指定持久绝对目录。未配置时，Linux 固定使用真实
`$HOME/.cache/ms-playwright`，macOS 使用 `$HOME/Library/Caches/ms-playwright`，Windows 使用
`%LOCALAPPDATA%/ms-playwright`（缺失则为用户 HOME 下 `AppData/Local/ms-playwright`）。
不要从 `XDG_CACHE_HOME` 或 `TMPDIR` 推导：Linux sandbox 会逐命令重定向 XDG 缓存，并在结束后删除。

检查、安装、手动依赖修复、截图的**每条命令**都显式设置同一 `PLAYWRIGHT_BROWSERS_PATH`，不能依赖上一条命令的 `export`。
skill 用 loader 所列 Python 的 `chromium.executable_path` 只读检查匹配浏览器；已有浏览器时直接截图，
不每次运行安装器或系统包检查，但文件存在不等于可启动。缺少浏览器时，各平台均只申请下载，执行
`<python> -m playwright install chromium --no-shell --no-remove`，安装后复查缓存并尝试截图。
不要求每个 Linux 用户先准备系统包；只有原始启动错误明确缺库时才转手动依赖修复。

浏览器下载通过执行工具提交具体批准，不为同一动作先重复问答再申请批准。用户缓存位于沙箱可写范围外时，
申请必要的单次 `sandbox=false` 写入批准，不先尝试已知只读路径、不回退临时缓存。
下载获批不授权系统修改或后续截图宿主执行，截图仍按原平台规则判断；不以 root 下载浏览器或截图。

Linux 系统依赖安装在本 skill 中始终由用户手动执行，即使已有免密 sudo、root 或宿主工具批准也不改为自动安装。
agent 不通过工具运行 `install-deps`、`--with-deps`、sudo/su 或系统包安装命令，
不探测提权、不申请代装系统包、不通过后台运行或延长超时绕过该边界。
缺库时先读取 `/etc/os-release`、架构并核对所用 Playwright 版本的支持范围；未知或衍生发行版不能仅因存在 apt
或安装器会回退就认定支持。支持情况不明时说明限制，由用户/管理员准备受支持环境，不猜包名。

确认平台支持后，报告缺库原因和截图未成功状态，提供带同一缓存环境变量的
`<python> -m playwright install-deps chromium` **手动命令**，不重复下载浏览器。
给用户的命令必须替换为目标 Linux 的真实绝对缓存和 loader Python，并正确做 shell 引用，不残留占位符或其他主机路径。
说明系统包可能安装/更新且需要管理员权限，请用户在自己的 Linux 终端处理密码，不在聊天或 Austere 输入框输入密码；
agent 不索取密码、不改 sudo 配置。随后结束回合，等待用户确认安装完成，不轮询或设置等待提醒；
“允许安装”不等于“已安装完成”。若已知有旧安装挂起，先让用户确认旧进程已退出，不保证 Esc 已清理所有后代，
不广泛杀进程或删除包管理器锁。

用户确认完成且原尝试 `cleanup_ok=true` 后继续原截图任务，复用输入、缓存和截图参数，遵守不覆盖输出规则并检查图片。
确认本身不证明修复成功，以实际截图结果验证；清理失败先报告该状态，不直接重跑。
安装或截图仍失败则分析新的原始错误，不接管系统安装、不循环重装，也不把沙箱限制或未知启动错误当作缺库。
截图 helper 本身不安装、不自行重试，启动失败仍保留原始错误。

`--no-shell` 不下载独立 headless shell，`--no-remove` 禁止安装器清理已有浏览器缓存，
但不能阻止执行器删除临时目录；不自动迁移或清理用户旧缓存。Playwright 升级可能需要重新准备匹配浏览器。
手动预装见[用户指南](user_guide.md#截图浏览器准备)。

输入为本地文件/file URL 或 loopback HTTP(S) 入口；这不限制重定向/子资源网络。
输出为已有目录中的新 PNG（不覆盖）、viewport/device scale 1；等 load/可选 selector/fonts/render frames，
不以 network-idle 承诺任意应用就绪。工作默认 30 秒、另有 10 秒清理，外层 timeout 至少 45 秒。
JSON 分开 image_written/cleanup_ok，两者成功才 exit 0；`chrome_version` 为兼容保留，记录配套浏览器版本。
硬杀或 host crash 不保证清理；须视觉读取或说明模型无 vision。
真实浏览器测试仍以 `AUSTERE_TEST_CHROME=1` 显式开启，另设绝对 `PLAYWRIGHT_BROWSERS_PATH` 指向
已准备的缓存，避免测试 HOME 隔离改变浏览器位置。macOS 保留进程/profile 检查；Linux 增加只读 HOME 下的
XDG 配置隔离与成功/超时清理回归（需可用 OS sandbox），不等同于完整进程/profile 验收。Windows 仍需真实平台验证。
旧的系统 Chrome 验证基线不能替代配套 Chromium 验证，也不承诺浏览器共享状态的回滚。

<a id="filesystem-roots"></a>
#### 技能真实路径

内置/全局根加入 filesystem readonly_roots，真实路径读取仍走 workspace 审批；URI 提供受控资源读取。
项目 skill 不加只读真实根，允许普通 workspace 编辑，但其资源 URI 仍只读。

<a id="memory"></a>
### 持久记忆

默认开启，CLI --no-memory 或 ClientConfig(memory_enabled=False) 同时关闭资源和指令注入。
默认根 `~/.austere/memory/`（SDK 跟随 `home` 或 `memory_root`），启动创建缺失 index：root、global、projects/<workspace_id>。
workspace_id 为项目 identity path 的 sha256 前 16 字符；identity 使用第一工作区最近 .git 祖先，
无仓库才取工作区本身，所以同 checkout 子目录共享项目 memory。

普通 filesystem 工具通过 URI 读写 Markdown；仅相关时读具体文件、用户明确要求才写。
memory 不覆盖用户当前请求、安全、secret、审批和工具策略。初始化失败只注入错误类名而非内容。
指令根、索引片段与全局内联偏好由 `core/instructions/sources.py` 组装；
资源访问由 `core/resources/memory.py` 守 scope，不向模型暴露任意 home 路径。

<a id="build-and-release"></a>
## 12. 构建、发布与验证入口

默认发布纯 Python wheel，可显式选择 Cython 平台 wheel。版本与构建规则见 [GitLab CI/CD](gitlab_ci.md)，
GitHub 的手动构建与发布见 [GitHub Actions](github_ci.md)。
这里保留跨层不能误改的约束：

- 推荐 `uv run python scripts/build_wheel.py` 默认构建 `py3-none-any`，追加 `--cython` 才编译：
  隔离构建、按模式内容校验、临时 venv 安装、`-I` runtime smoke，全部成功才发布到 dist/out-dir。
  不会替换开发环境或 uv tool 安装；依赖安装可能联网。
  --skip-check 只跳内容校验，不跳已安装 wheel smoke。
- 裸 `uv build --wheel` 不触发 Cython；手工编译需 AUSTERE_BUILD_CYTHON=1 并运行产物校验。
- `__init__.py`、顶层入口、`austere/host/__main__.py`（`python -m` 需要 code object）及随包 skill 脚本按 setup.py 规则保持纯 Python；
  不能把“所有实现都编译”写成忽略 package-data 豁免的绝对承诺。
- Cython 当前限制 `>=3,<3.3`：3.3 的空 bytes 字符串表位宽问题影响构建。
  升级需重新验证，不凭过往的上游状态推断已修复；函数局部变量避免重复注解声明。
- clean_build 清 build/egg-info/可编辑扩展，dist 只有 --include-dist 才删。
  清理不是日常文档检查步骤，不为验证随意删除构建产物。
- CI 默认产纯 Python wheel；显式开启 Cython 时产 Linux x86_64 编译包。tag 自动构建，
  MR 手动构建，不运行就没有产物门禁覆盖。编译分支保留 manylinux 解释器固定与 auditwheel repair，
  两种模式都保留 tag/version 对齐；其他平台编译包需本地验证。

代码改动的验证规模与测试归属见 [AGENTS.md](../AGENTS.md#verification-policy) 和
[测试布局](test_suite_layout.md)。Prompt/项目指令改动用 `scripts/prompt_inventory.py` 现测，
不冻结 token 数；结构测试不能证明真实模型行为，模拟终端不等于真实平台按键/剪贴板验收。
