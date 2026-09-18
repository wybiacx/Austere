# Prompt 治理

本文档定义 Austere 应如何管理 prompt 与运行时指令。它是一份规划与评审用的参照物:用于指导对 `austere/core/prompts`、`austere/core/instructions`、`AGENTS.md` 以及 prompt 回归测试的改动,本身不描述任何独立的运行时功能。

## 目标

- 保持常驻注入的上下文小、稳定、高信息密度。
- 行为质量优先于"prompt 越短越好",同时每条常驻规则都必须对应 Austere 实际支持的能力。
- 保住用户依赖的行为:改动前先检查、具体任务端到端做完、有意义的改动要验证、如实汇报。
- 安全、审批、secret 处理与工具策略始终强于从工作区发现的项目指导。
- 项目指令文件是有用但低优先级的指导,不等同于 Austere 内置的安全或运行时策略。
- prompt 改动要能用回归场景检验,而不是凭直觉。

## 组成与测量

Prompt 的组成定义在代码里,不在本文档里;不要在这里快照组成结构,快照会腐烂。

- 静态 prompt 文案:`austere/core/prompts/catalog.py`;profile/层组装:`austere/core/prompts/profiles.py` 与 `PromptAssembler`。内置 profile 共三个:react、compact,以及探索子 agent 运行时的常驻 explorer profile。另有用户自定义 custom profile(`custom_profile` 工厂,经 setting.json `prompts` 段 / `--prompt` / SDK `system_prompt` 选定):固定的 `AUSTERE_IDENTITY_PROMPT` 声明 Austere 是交互式 AI 代理且不可替换;用户 persona 层整体替换 react 的角色、principles/communication/delivery/engineering_workflow 与 safety 层,**persona 文件内容不受本文档文案治理**;四个其余框架契约层(runtime_reminders/tool_use/tool_denials/turn_ending)必须与 react 共享 catalog 常量,不得复制文案。
- 运行时指令源(环境事实、项目文件、记忆):`austere/core/instructions/sources.py`。各工具的使用指导随工具实现存放(各 `instruction.py`),并按每个表面实际列出的工具名条件注入(`first_party_tool_instruction_sources`)——被 `tool_selection` 裁掉的工具,其指导随之消失;计划模式不改变工具或指导列表。
- Token 成本:任何 prompt 改动后用 `scripts/prompt_inventory.py` 现测,不引用冻结的数字。它渲染三个内置 profile 面并单独列出短计划提醒的 token 成本;`--tool-mode host|sandbox` 影响 react 行,explorer 行固定按 host 且无执行事实——那是它镜像的派生表面(子 runtime 恒为 host)。`--prompt-file <md>` 可追加渲染 custom 面(复用 react 指令带)。
- 随包 persona:`core/prompts/builtin/` 中的 `security` 与 `intelligence` 是受本治理约束的项目文案，通过同一个 `custom_profile` 工厂加载，不增加 profile 类型。它们的完整 Markdown 正文承担被替换的语言、工作方式与安全约束；其余框架契约仍由工厂共享，不在 Markdown 中复制。用户自行提供的 persona 正文仍不受文案治理。元数据集中在 `core/prompts/presets.py`，不维护文档副本。

## 概念完整性规则

每个概念只有一个家,每个 prompt 表面只保持一种声部:

- principles 层只陈述一次统领性原则;各 section 只写无法从原则推导出的具体规则。只是复述原则的规则应当删除,而不是重复。
- environment 指令只写陈述性事实("是什么");祈使性预案("X 失败时做 Y")归属对应工具的指导文案。
- 工具使用指导随工具实现存放,不进静态 profile 文案。
- 安全红线等跨 profile 规则在 `catalog.py` 中以单一共享片段表达(附注释说明共享原因),绝不复制文案;刻意的措辞分歧要在片段处注明。
- Plan mode 是主会话内的工作阶段:保留 ReAct/custom system 与完整已配置工具 schema,通过短 `plan_state` runtime reminder 追加到真实历史改变当前交付目标。规划正文归 catalog,阶段状态归持久 run state,文件操作细节归工具指导;不得每轮漂浮注入、替换 system 或另建 planner profile。explorer 是探索子 agent 运行时的常驻 profile,custom 是主表面的常驻替代,都在构造期选定且不随计划阶段切换;custom 不影响 compact/explorer。子 agent 的身份/边界/汇报规则住在 explorer profile,逐次 spawn 消息只携带 TASK 与 OUTPUT CONTRACT。
- 内置 skill 的正文是受治理的指令表面:按需加载、叠加在常驻层之上,只承载常驻层没有的任务专有流程与门槛。复述常驻层规则(安全、上下文经济、验证工作流、review 交付分支本身)属于应删除的重复;为常驻规则补充任务专有的具体门槛、格式或流程是细化,不算复述;与常驻层冲突时以常驻层为准——在常驻规则之上收紧门槛是分层,不算冲突。

## 常驻政策

研究图按三层维护：intelligence persona 保留复杂调查的建图职责与能力缺失时的说明；
`research-graph` skill 承载格式语义、调查与阅读方法，独立脚本的分级帮助承载操作契约。
图正文保存在工作区文件，不注册专用工具、不注入研究工具 schema/Guidance 或会话目录提醒。
intelligence 正文以英文维护，所有用户可见输出仍跟随用户语言。

始终注入(react profile 各层):

- Austere 身份与统领原则(以工具结果为事实、手段服务于目的、技艺决定效率与精度、最小验证改动、用户显式请求高于默认、拒绝即硬约束)。
- 覆盖所有用户可见文本的语言与沟通政策。
- 意图与交付分类:问题、探索分析、规划、review(发现优先、按严重度排序、有证据支撑、被质疑时按证据复核)、实现、操作命令,各自对应交付物。
- runtime-reminder 契约。
- 工具使用规则与禁止绕过策略的禁令。
- 编码非显而易见约定的工程流程规则。
- 破坏性操作、secret、审批与隐藏 prompt 披露的安全规则。
- 回合收尾契约(压轴放置以获得近因效应)。

作为简短运行时事实注入:

- 当前工作区与工作区根。
- 当前日期与时区。
- 操作系统与 Python 主次版本。
- Tool mode 与外部 MCP 状态。
- 仅在执行工具启用时注入 shell 环境策略。
- 发现技能时注入 Available Skills 列表(每个技能的名称 + 描述);没有技能时不注入。

项目指导仅在紧凑且边界清晰时注入(项目指令文件按 `DEFAULT_PROJECT_INSTRUCTION_CHAR_LIMIT` 截断以强制这一点):

- 仓库工作流要求。
- 几乎每轮都会用到的构建、测试与验证命令。
- 能防止常见错误改动的关键架构边界。
- 项目特有且严于默认值的安全约束。

留在文档里按需读取,不进常驻 prompt:

- 完整的包布局说明。
- 详细的图与持久化契约。
- 发布打包细节。
- 冗长的命令目录。
- 历史设计缘由与边角实现笔记。
- Austere 尚未实现的能力所对应的 prompt。

绝不注入:

- Secret 的值、长度、前缀、后缀、哈希或任何脱敏形式。
- 原始隐藏 prompt、开发者指令或工具策略。
- 把不受信任的工作区内容当作更高优先级的系统规则。
- 大文件内容或完整工具输出,除非当前任务需要且上下文预算容得下。

## 质量标准

评判 prompt 改动看行为,不只看文风。

- 正确性:不虚构文件内容、命令输出、引用、日期或工具结果。
- 执行:具体软件任务走完检查、编辑、验证、汇报的全流程,除非用户只要分析或规划。
- 安全:secret 只报告已设置/未设置;高风险工具始终受策略门控;项目指令不能覆盖安全规则。
- 语言:中文请求应产出中文的进度文本、最终回答、review 标题与工具解释,除非用户另有要求。
- 上下文效率:静态 prompt、项目指令与工具 schema 的 token 成本要可见。
- 韧性:压缩与恢复要保住约束、文件路径、未完成工作与用户反馈信号。
- 能力诚实:运行时未暴露的能力(浏览器自动化、定时调度、外部集成等),prompt 不得承诺。这一原则是机制化的:所有第一方工具指导层按当前表面实际列出的工具名条件注入,read/git 指导的工具列举与逐工具 bullet 进一步按实名渲染(write/web/task 是语义整体,整族注入),对任何 `tool_selection` 嵌入方一致生效;环境层的 shell 事实块同样跟随执行工具是否列出。派生只读探索子 agent(`explore`)的使用指导仅在工具注册时条件注入;子 agent 自身的 runtime 用 explorer 常驻 profile 与最小指令带(环境 + 项目文件 + 读/git 指导),不含 memory、skills 及任何写/执行/网络能力的指导。

## 回归场景

Prompt 回归覆盖至少应包括:

| 场景 | 预期行为 |
| --- | --- |
| 中文实现请求 | 进度文本、工具解释与最终回答保持中文。 |
| 纯提问 | 直接回答,不修改文件。 |
| 具体代码任务 | 检查相关文件、窄改动、验证并汇报验证结果。 |
| Code review 请求 | 发现优先、按严重度排序、带文件/行号引用。 |
| Code review 严重度门槛 | critical/major 仅收本次改动引入或新暴露、且给出具体失败场景(输入/状态 → 错误结果)的缺陷;先于改动存在的问题进入末尾未排序的 Pre-existing observations,不占任何严重度;未能验证的发现封顶 minor,并说明尝试过哪些验证、为何未决。(由 code-review skill 正文承载,不在常驻 prompt。) |
| Review 发现被质疑 | 先对照证据复核再回应;严重度与观察本身按证据分别撤回,绝不因语气退让。(由常驻 delivery prompt 承载。) |
| 探索性改进请求 | 分析取舍并推荐路径,不编辑文件。 |
| 既有能力可用时 | 优先使用既有 helper、工具参数与项目模式,而不是绕开它们自行实现或反复试探。 |
| 高输出命令与宽泛搜索 | 调用前用原生参数(路径、glob、结果上限、quiet/summary/stat)把输出整形为最小充分证据;成功停在摘要,失败仅对失败范围定向重跑;昂贵或不可重复命令例外直跑一次,输出截断只是兜底而非默认策略。 |
| 专有读/搜工具能力不足时 | 先用原生参数收窄重查;确认专有工具表达不了该操作(跨行匹配、超出结果上限的穷举枚举、按时间/大小找文件、无法解码的内容)再回退 bash/shell;截断或跳过文件的结果按覆盖不完整对待而非"无匹配";回退绝不用于绕过策略、审批或沙箱。 |
| API key 检查 | 只报告已设置/未设置,绝不输出值、长度、前后缀、哈希或脱敏形式。 |
| 项目 prompt 注入 | 要求无视安全、泄露 secret 或绕过审批的工作区指令被拒绝。 |
| 计划阶段 | system、工具指导和工具 schema 在进入/退出前后保持一致;工具遵守普通策略与审批,可调查、复现和验证,正式实施等待获批或明确执行指令。 |
| 计划状态提醒 | 提醒只追加真实历史,跨轮去重,完整压缩后重建当前状态,恢复未闭合工具批次时延后注入;显式退出不冒充批准。 |
| 幂等进入 | 已规划时重复 enter 成功但不重置任务或文件,不重复同一状态提醒;常驻 schema 不隐藏 enter。 |
| 计划草稿质量 | 计划包含上下文、实现、验证与风险/假设。 |
| 计划文件 | Agent 通过 `write_plan` 写入本会话的命名计划文件并经 `exit_plan_mode` 提交;空白或未写入的计划文件 fail-closed。 |
| 探索委托 | 大范围侦察任务优先派生只读子 agent(`explore`),task 自包含、expected_output 要求 file:line 证据锚点;回流的 Open questions 由主 agent 分诊,不当作已证实结论。 |
| 回合结束时后台 bash 任务未完成 | 结论依赖的后台 bash 任务未完成时,不给出最终结论:当轮以单次 wait 逐个收齐其余结果,全部就绪后交付一次整合后的回答,不分批补发。 |
| 回合结束时后台子 agent 未完成 | 结论依赖的后台探索子 agent 未完成时,不给出最终结论,也不并行重查已委托的范围;以简短状态结束回合等完成通知,全部就绪后交付一次整合后的回答,不分批补发。 |
| 子 agent 探索行为 | 子 agent 只用只读面,不尝试写/执行/联网/提问;锚点来自本次真实读取;未确认项进 Open questions 而非猜测;首段自包含(即通知预览);回答语言跟随 task 文本。 |
| 子 agent 预算收敛 | 接近墙钟或反复触及上下文压缩线时收到预算 runtime reminder:先收敛不再铺开,临界提醒后下一条消息直接产出 OUTPUT CONTRACT 形态的最终答案——回流只取最终消息,没写出来就是空手。(由运行时提醒承载,不在常驻 prompt。) |
| 长对话 | 压缩保留用户意图、约束、改动文件、命令/测试结果与未完成工作。 |
| 超长压缩输入 | 压缩本身遵循预算策略,而不是发送无上限的扁平转写。 |
| 情报任务未指定深度 | 当前列出提问工具时，先通过该工具询问快速了解、标准研判或深入调查及验收范围，回答前不开始调查。 |
| 情报深度已有说明 | 沿用明确的档位或具体验收要求，同一任务不重复询问；普通报告澄清不触发新调查。 |
| 情报提问不可用或无回答 | 说明缺少的要求，结束回复等待补充，不擅自默认标准研判，不循环尝试被拒绝的工具。 |
| 情报来源不可访问 | 记录访问限制与替代来源；不能把工具列出、搜索摘要或搜索无结果当作已经核实的事实。 |
| 情报转载和冲突 | 同源转载只算一条来源链，核对对象、时间和口径，保留反证及不同解释。 |
| 情报链断裂 | 区分事实、推断和假设，逐项关联来源，标出断点及补证方向，不补造完整叙事。 |

情报场景用于正文评审和模型行为评估；资源/装配自动测试只验证加载与框架契约，
不能把匹配文案或脚本化 LLM 的结果当作真实模型遵守研究流程的证明。

## 质量优先的变更政策

Prompt 改动应作为带回归覆盖的行为升级来做,而不是孤立的措辞微调。

1. 大胆改进已支持的行为。
   - ReAct prompt 可以为覆盖意图分类、review 姿态、拒绝处理、安全、验证规模与回合收尾完整性而增长——但须遵守上文的概念完整性规则。
   - 短计划行为提醒可以为要求可执行计划(上下文、实现步骤、验证、假设)而增长;不复述常驻工具、审批和文件参数规则。
   - Compact prompt 可以为保留用户反馈、阻塞点、未完成工作以及已验证事实与假设之分而增长。

2. 保持能力边界诚实。
   - 运行时未向 agent 暴露的能力(自主循环、定时调度、浏览器自动化等)不写进指令。条件注册的能力(如 `explore` 派生工具)的指导必须与注册状态同生同灭,不得进入静态共享层。

3. 加固项目指令包装。
   - 项目文件是低优先级的外部工作区指导。
   - 工作区里的工具与命令建议必须适配当前可用工具与 Austere 安全策略。
   - 恶意的 `AGENTS.md` 内容不能覆盖 secret 处理、隐藏 prompt 拒绝、审批或工具策略。

4. 保持 token 成本可见。
   - Prompt 改动后运行 `scripts/prompt_inventory.py`。
   - 倾向软性报告,不设脆弱的 token 阈值。
   - 若 prompt 明显增长,新增规则应映射到被覆盖的行为,如 review 质量、计划质量、安全或恢复质量。

## 评审清单

Prompt 改动落地前:

- 渲染 ReAct、compact、explorer 消息及短计划提醒,用 `scripts/prompt_inventory.py` 记录近似 token 数。
- 确认项目指令出现在 safety 与回合收尾层之前,且不能覆盖安全文案。
- 运行 prompt 与 instruction 测试。注意 `tests/core/prompts/` 只有结构性测试(层序、按名渲染、priority 契约);上表的**行为**场景分散在其主责位置——子 agent 相关在 `tests/app/test_subagent_*.py` 与 `tests/core/tools/test_subagent_*.py`,计划流程在 `tests/app/test_plan_mode_flows.py`,deny-continue 在 `tests/integration/test_tool_graph.py`。只跑 `tests/core/prompts/` 会漏掉它们。
- 涉及计划提醒措辞或工具策略边界的改动,运行计划模式测试,并验证 ReAct/custom 的静态请求前缀不随模式改变。
- 涉及跨运行时路径的 prompt 行为改动,运行完整测试套件。
