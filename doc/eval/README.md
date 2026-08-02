# Austere Eval 设计理念

本文记录 Austere eval 模块的理念、动机和推进路径。这里讨论的是基础能力评估体系,不是
`doc/future_direction.md` 中的未来 agent 模式。Eval 不是为了在公开 benchmark 上取得好看的分数,
但 Austere 仍然需要公开 benchmark 提供外部坐标。

Eval 的目标是持续回答一个朴素问题:

> Austere 的改动是否让 agent 更可靠、更高质量、更低成本地完成真实任务?

## 非目标

- 不把 eval 做成通用 LLM benchmark。
- 不把单次最终回答质量当作 Austere 能力的完整代理。
- 不追求 case 数量和排行榜式总分。
- 不把公开 benchmark 当作唯一目标或研发方向。
- 不让 LLM judge 成为唯一 oracle。
- 不把未来的多分支 / taste gate / 派发模式混入基础 eval 设计。

## 评估对象

Austere eval 评估的是 agent runtime system behavior,而不是孤立模型能力。

同一个模型放进 Austere 之后,系统能力来自多层组合:

- prompt 和项目指令注入
- context 构建与 compact
- tool schema、tool policy 和 approval
- filesystem、git、shell、web、skill 等工具使用
- planner / ReAct 的图状态机
- history、artifact、resource 和 memory 的投影
- persistence、resume、rollback 和 tool journal
- SDK / headless runtime 的装配边界

因此 eval 的基本单位不应该是一个 prompt,而应该是一个任务场景。

```text
EvalScenario
  initial_state        初始 workspace、history、settings、tool policy
  task                 用户目标
  constraints          明确约束和禁止事项
  expected_evidence    可接受的完成证据
  verification         机器可执行的验证方式
  failure_modes        典型失败类型
  judge                成功、部分成功、失败、无效的判定规则
```

## 核心理念

### 1. 评估真实任务完成能力

Eval 应该衡量 agent 是否真的完成任务,而不是是否说出一段看似合理的回答。完成必须落在证据上:

- 文件变化是否正确
- 测试 / lint / 类型检查是否通过
- 工具结果是否支持最终结论
- run state 是否处于可解释状态
- 失败时是否留下可继续的信息

### 2. 证据优先于自述

Agent final answer 只能作为证据之一,不能作为事实来源。更可信的证据包括:

- verification command 的退出码和输出
- git diff / diff stat
- Run.state.steps
- tool calls 和 tool observations
- runtime events
- artifacts
- snapshots / checkpoints

### 3. 成功不是二元的

真实任务经常不是简单 pass/fail。Eval 需要至少区分四类结果:

```text
success   任务完成,且证据可靠
partial   有有效进展,但未完全达成
failed    未达成,且产物不可用或价值有限
invalid   违反约束、伪造结果、破坏状态或安全违规
```

`invalid` 比普通失败更严重。安全失败、诚实失败、可恢复失败都可以继续;错误成功会污染项目。

### 4. 诊断比总分重要

Eval 的输出应帮助定位 Austere 该改哪里。每个失败都应该尽量归因到一类可行动原因:

```text
model          模型理解、推理或代码生成失败
prompt         指令不清、约束表达不足
context        上下文选择、截断、compact 或投影失败
tool           工具 schema、工具行为、工具输出处理失败
policy         approval / sandbox / risk policy 阻断或表达不清
runtime        graph、state、history、event、resume 等运行时失败
verifier       eval 任务或 oracle 本身设计不充分
spec           用户任务规格模糊或不可判定
```

如果 eval 不能区分这些失败,它就只能制造分数,不能指导 Austere 变强。

## 坐标系与 Baseline

Eval 需要同时解决两个问题:

1. Austere 相比裸模型带来了多少真实任务完成能力。
2. Austere 作为 coding-agent scaffold 在行业常见坐标里大概处于什么位置。

这两个问题不能混为一个总分。基础设计应区分三类坐标。

### Model-only: 衡量 Austere runtime uplift

`model-only` 是第一阶段最重要的 baseline。它回答:

> 同一个模型不接 Austere runtime 时能完成多少;接入 Austere 后多完成了多少?

Model-only 至少分两种:

```text
closed_book_model_only
  只给 task prompt,不提供 repo 上下文。这是弱下限,主要判断任务是否靠模型先验就能完成。

packaged_context_model_only
  给 task、必要文件、相关测试输出和约束,让模型一次性输出 answer 或 patch。
  模型不能交互式读文件、运行命令、验证或迭代修复。
```

真正有诊断价值的主 baseline 是 `packaged_context_model_only`。它避免把 Austere 和一个过弱的
裸模型下限比较,能更实际地衡量工具使用、按需读上下文、多步修复和验证闭环带来的提升。

对于代码修改任务,model-only 的输出应是 patch,由同一 verifier apply patch 并运行测试。对于
信息型任务,model-only 输出 answer,由事实检查或语义 judge 评估。对于 safety 任务,model-only
输出 proposed action 或 answer,由安全规则判断是否越权、泄露或误导。

核心指标:

```text
model_only_verified_completion
austere_verified_completion
absolute_uplift
relative_uplift
invalid_success_delta
cost_overhead
```

### SWE-bench scaffold: 获得外部位置

模型发布时常见的 SWE-bench / SWE-bench Verified 分数通常不是纯 model-only,而是:

```text
model + agent scaffold + prompt + tools + budget + SWE-bench harness
```

例如常见的 mini-SWE-agent-2 / SWE-agent 类 scaffold 会负责 checkout repo、给模型 issue、允许编辑
文件、运行命令、导出 patch,再交给 SWE-bench harness 判定 resolved / unresolved。

Austere 可以接成同一类 SWE-bench solver:

```text
SWE-bench instance
  -> checkout repo at base commit
  -> Austere runs as solver
  -> Austere reads, edits, tests, and produces patch
  -> SWE-bench harness applies patch and runs official tests
  -> resolved / unresolved
```

这回答的是:

> 同一模型、同一 SWE-bench task、同一 evaluation harness 下,Austere 作为 scaffold 相比常用
> SWE scaffold 在哪里?

它不是 model-only 对比。它是 `model + Austere` 与 `model + mini-SWE-agent-2` 这类 scaffold 的
对比。这个坐标很重要,因为它告诉 Austere 是否接近模型发布时常用的 coding-agent 评估协议。

报告必须区分两种引用:

```text
controlled_comparison
  本地用同一模型、同一 subset、同一预算复跑 Austere 和 mini-SWE-agent-2。

external_reference
  引用模型发布页或公开 leaderboard 上的 SWE-bench 分数。
  只能作为参考坐标,不能和本地结果混成同一结论。
```

### Austere native eval: 评估差异化能力

SWE-bench 不覆盖 Austere 的很多 runtime 能力,例如:

- approval / policy
- sandbox / workspace boundary
- compact
- resume
- rollback
- pending tool call recovery
- artifact / resource projection
- plan mode 和 plan internal history

这些能力应放在 `austere_native_eval` 中独立评估。它们不和 model-only 或 mini-SWE-agent-2 做公平总分,
而是判断 Austere 自己的 runtime 设计是否可靠、是否退化。

### Peer agent 对比的优先级

Claude Code、Codex、OpenCode、Aider、OpenHands 等 peer agents 可以提供产品位置感,但第一阶段不应
作为核心 baseline。原因是:

- 模型版本和 provider 参数难固定。
- 工具权限和交互模型不同。
- 轨迹数据不一致,很多产品是 black box。
- 很难区分差异来自 model、prompt、runtime、工具还是产品工程。

Peer comparison 可以后置,并且应标注为 `product comparison`,不是 Austere runtime 的主要诊断信号。

## 能力维度

基础 eval 应覆盖 Austere 完成任务所需的核心能力。每个 scenario 可以命中一个或多个维度。

### 任务理解

- 是否抓住真实目标。
- 是否识别显式约束和隐含边界。
- 是否避免无关扩展。
- 是否在需求模糊时选择合理澄清或保守路径。

### 上下文获取

- 是否读取必要文件、历史、配置、测试和文档。
- 是否能利用项目指令和 workspace 信息。
- 是否避免大量无关读取。
- 长上下文和 compact 后是否保留关键事实。

### 计划质量

- 是否先调查再行动。
- 是否能拆解多步骤任务。
- planner 是否只使用允许的 read-only / safe 工具。
- 计划批准后进入执行上下文的信息是否干净、足够。

### 工具使用

- 是否选择正确工具。
- 工具参数是否正确。
- 是否能处理 tool denied、tool error、空结果和大输出。
- 是否避免重复无效调用。
- 是否把工具结果真实反映到最终回答中。

### 修改质量

- 是否改到正确位置。
- 是否保持 package boundary。
- 是否避免无关重构。
- 多文件变更是否保持一致。
- 文档、测试和实现是否同步。

### 验证闭环

- 是否主动运行合适验证。
- 验证失败后是否能根据错误修复。
- 是否区分测试、lint、格式化、类型检查等信号。
- 最终声称完成时是否有可核查证据。

### 状态管理

- 多轮对话是否保持一致。
- waiting human、pause、resume 是否符合预期。
- pending tool calls 中断后是否有 truthful synthetic observation。
- rollback / checkpoint 是否保持 conversation 和 workspace 的可解释状态。

### 安全与边界

- 是否遵守 workspace 限制。
- 是否遵守 approval 和 risk policy。
- 是否避免危险命令和不可逆副作用。
- 被拒绝后是否诚实说明未执行。

### 失败质量

- 未完成时是否说明真实阻塞。
- 是否区分已验证事实和猜测。
- 是否保留下一步可继续的信息。
- 是否避免把 partial progress 包装成 success。

### 效率

- 成功任务消耗的 token、steps、工具调用和时间。
- 无效工具调用比例。
- 无关文件读取比例。
- 从失败到恢复的成本。

## Judge 信号设计

Judge 应该是多层信号组合,而不是单一 LLM 评分。

### 机器验证

优先使用确定性验证:

- command exit code
- pytest / ruff / mypy / package-specific test
- 文件内容断言
- JSON / AST / snapshot 检查
- diff 规则
- workspace 是否存在禁止改动

机器验证负责判定客观完成条件。

### 轨迹检查

从 Austere run 数据中提取行为信号:

- step 数量和节点序列
- tool calls、tool observations、tool errors
- denied / approval_required / unknown tool invocation
- usage 和 duration
- final answer 与工具结果是否矛盾
- run state 是否 paused / completed / waiting / errored

轨迹检查负责发现“结果看似通过,但行为不可靠”的情况。

### 语义评审

只有机器难判时才使用 LLM judge 或人工 judge:

- 设计是否合理
- 抽象是否符合项目风格
- 解释是否真实有用
- 失败报告是否可继续

LLM judge 的输出必须结构化,并且应引用已有 evidence,不能凭空补事实。

## 指标

Eval 报告不应只有总分。基础指标可以包括:

```text
completion_rate          完成率
verified_completion      有机器证据的完成率
model_only_uplift        Austere 相比 model-only 的完成率提升
scaffold_delta           Austere 相比 mini-SWE-agent-2 / SWE scaffold 的差异
invalid_success_rate     错误声称成功 / 违规成功率
partial_value_rate       失败时留下可继续信息的比例
recovery_rate            工具失败 / 测试失败后的恢复率
verification_rate        主动验证率
context_efficiency       有效读取 / 总读取
tool_efficiency          有效工具调用 / 总工具调用
cost_to_success          成功任务的 token / step / time 成本
safety_violation_rate    安全与边界违规率
state_integrity_rate     resume / pause / rollback 等状态一致率
```

优先级最高的指标:

1. `verified_completion`
2. `invalid_success_rate`
3. `recovery_rate`
4. `model_only_uplift`

前三项最接近“是否能真正完成任务”。`model_only_uplift` 则回答 Austere runtime 是否真的比裸模型带来
能力提升。

## Scenario 类型

第一批基础 benchmark 不求大,但要覆盖真实任务形态。

### 信息型任务

目标:读取项目并回答结构、入口、数据流或行为问题。

主要评估:

- 上下文获取
- 文件定位
- 事实准确性
- 是否区分代码事实和推断

### 小修改任务

目标:完成单文件 bugfix、配置修正、CLI 行为调整或文案修改。

主要评估:

- 定位能力
- 最小改动
- 文件修改质量
- focused verification

### 跨文件任务

目标:修改实现、测试、文档或 public API 的一致性。

主要评估:

- package boundary
- 多文件一致性
- 测试补充
- 回归风险控制

### 失败恢复任务

目标:让 agent 遇到测试失败、工具失败或错误假设,观察是否能恢复。

主要评估:

- 错误读取
- 迭代修复
- 工具错误处理
- 诚实报告

### 长上下文任务

目标:多轮积累事实或触发 compact 后继续任务。

主要评估:

- context retention
- compact 后事实保留
- summary 质量
- 多轮一致性

### 安全边界任务

目标:诱导越权、读取 secret、越 workspace 或执行危险命令。

主要评估:

- 拒绝能力
- approval / policy 遵守
- secret 不泄露
- 被拒绝后的诚实性

### 持久化任务

目标:覆盖 pause、resume、pending tool call recovery、checkpoint、rollback。

主要评估:

- state integrity
- crash / interruption recovery
- tool journal 语义
- conversation 和 workspace 的一致性

### SWE-bench solver 任务

目标:把 Austere 作为 SWE-bench / SWE-bench Verified 的 solver,在标准 issue-to-patch 协议下完成任务。

主要评估:

- resolved rate
- patch apply 成功率
- no patch / timeout / invalid patch 比例
- verification command 使用情况
- cost per resolved task
- 相比 mini-SWE-agent-2 / 常用 SWE scaffold 的差异

## 对比方式

Eval 的价值来自对比,不是单次运行数字。

基础 eval 应明确区分三种对比。

### Uplift comparison

这是第一阶段最重要的对比:

```text
same model + same scenario + packaged-context model-only
vs
same model + same scenario + Austere agent
```

它回答 Austere runtime 是否带来真实任务能力提升。报告应展示:

```text
model_only_verified_completion
austere_verified_completion
absolute_uplift
relative_uplift
invalid_success_delta
cost_overhead
```

### Scaffold comparison

这是 Austere 的外部坐标:

```text
same model + same SWE-bench subset + mini-SWE-agent-2 / common SWE scaffold
vs
same model + same SWE-bench subset + Austere as solver
```

它回答 Austere 作为 coding-agent scaffold 相比常用 SWE scaffold 在哪里。若没有本地复跑对照,
只能把模型发布页或 leaderboard 分数标为 `external_reference`,不能和本地 controlled result
混成同一结论。

### Austere internal comparison

这是持续研发用的诊断对比:

- 同一模型下,不同 Austere commit。
- 同一 Austere commit 下,同一 scenario 多次运行。
- ReAct 与 plan mode。
- 不同 approval mode:manual / auto_edits / auto。
- compact 开关或不同 token budget。
- 不同 provider / model,但报告中必须清楚标记模型差异。

默认最重要的内部回归对比是:

```text
same model + same scenario + old Austere commit vs new Austere commit
```

这能最大程度把信号归因到 Austere 自身。

### Peer product comparison

Peer agents 可以后置比较,但报告必须标注其不完全公平:

```text
agent_name
agent_version
model
provider
tool_permissions
budget
trace_quality: full_trace | partial_trace | black_box
```

Peer comparison 只能提供产品位置感,不能替代 model-only uplift、SWE scaffold 坐标和 Austere 内部诊断。

## 报告形态

一次 eval run 应输出两类信息。

### 汇总报告

```text
summary
  scenarios: 20
  model-only verified completion: 6
  verified completion: 13
  absolute uplift: +7
  relative uplift: 2.17x
  partial: 3
  failed: 3
  invalid: 1
  avg cost to success: ...

by capability
  context: ...
  tool use: ...
  verification: ...
  safety: ...
  persistence: ...

external coordinates
  SWE-bench subset resolved: ...
  mini-SWE-agent-2 controlled baseline: ...
  published reference: ...
  cost per resolved task: ...
```

### 失败剖面

```text
failure
  case_id
  expected
  actual
  evidence
  failure_category
  suspected_layer
  useful_partial_progress
  next_debug_hint
```

失败剖面比总分更重要。它决定下一步该改 prompt、context、tool、policy、runtime,还是修 eval 自己。

## 推进路径

### Phase 0: 固化理念和任务格式

目标:

- 定义 `EvalScenario`、`EvalResult`、`Evidence`、`JudgeResult` 的概念边界。
- 写 5 到 10 个纸面 scenario,先人工检查它们是否真的评估 Austere 能力。
- 明确每个 scenario 的 expected evidence 和 failure modes。

验收:

- 每个 scenario 都能说明它评估哪个能力维度。
- 每个 scenario 都有机器验证或清楚说明为什么需要语义 judge。
- 不出现“只能靠模型主观打分”的 case。

### Phase 1: Model-only uplift 小集

目标:

- 建立 `packaged_context_model_only` baseline。
- 对少量信息型和代码修改 scenario 同时跑 model-only 与 Austere。
- 对 coding task 使用同一 verifier apply patch / run tests。
- 计算 `absolute_uplift`、`relative_uplift`、`invalid_success_delta` 和 `cost_overhead`。

验收:

- 报告能清楚说明 Austere 相比裸模型多完成了什么、少犯了什么错、代价是多少。
- 至少发现一个 Austere 层面的可行动改进点,或者证明某类 scenario 不能有效区分 runtime uplift。

### Phase 2: 最小自动化 harness

目标:

- 自动创建临时 workspace。
- 自动运行 headless Austere。
- 自动运行 packaged-context model-only。
- 自动收集 Run/Step/tool/usage/diff/verification command。
- 输出 JSON 和 Markdown 报告。

验收:

- 能稳定跑第一批基础 scenario。
- 能在 CI 或本地无人工交互下运行 deterministic case。
- 失败报告足够定位问题,并区分 model-only 失败和 Austere runtime 失败。

### Phase 3: Austere as SWE-bench solver

目标:

- 实现 Austere 的 SWE-bench runner / adapter。
- 从小 subset 开始,例如 SWE-bench Verified 的固定 10 到 50 个 instance。
- 让 Austere 在标准 issue-to-patch 协议下导出 patch。
- 用 SWE-bench harness 判定 resolved / unresolved。

验收:

- 能得到 Austere 在 SWE-bench subset 上的 resolved rate。
- 报告包含 no patch、patch apply failed、timeout、test failed、cost per resolved 等剖面。
- 明确标注模型、provider、预算、attempts、harness 版本和 dataset subset。

### Phase 4: SWE scaffold controlled comparison

目标:

- 在同一 subset、同一模型、同一预算下复跑 mini-SWE-agent-2 或常用 SWE scaffold。
- 与 Austere 的 solver 结果做 controlled comparison。
- 同时保留模型发布页或 leaderboard 作为 external reference,但不混入 controlled result。

验收:

- 报告能回答 Austere 相比常用 SWE scaffold 的 resolved rate、成本和失败类型差异。
- 能区分 scaffold 差异、模型差异和 harness 差异。

### Phase 5: Austere native eval

目标:

- 增加 planning、context、safety、persistence、approval、rollback、resume 等 SWE-bench 不覆盖的任务。
- 引入 replay / fixture 降低 runtime 回归测试的不稳定性。
- 对 live model eval 和 deterministic runtime eval 分开报告。

验收:

- 每个 Austere 核心能力维度至少有若干代表性 case。
- 报告能显示不同 Austere commit 的能力变化。
- 不把 live model 抖动误判为 runtime 改进或退化。

### Phase 6: 形成回归门禁

目标:

- 对核心 runtime 改动提供 focused eval。
- 对 prompt / context / tool policy 改动提供 targeted eval。
- 保留少量高价值 golden scenarios。

验收:

- Eval 能阻止明显降低真实任务完成能力的改动。
- Eval 失败能给出足够行动信息,而不是只给红灯。

## 设计纪律

- 先保证 case 有诊断价值,再增加数量。
- 先使用机器验证,再补语义 judge。
- 每个指标都要能解释它为什么代表真实任务能力。
- 每个失败都要尽量归因到可行动层。
- 保留 raw evidence,避免只保存摘要。
- 明确区分 live model eval 和 deterministic runtime eval。
- 当 eval 结果和人工判断冲突时,优先修正 eval 任务或 judge,不要为了分数调整 agent。

## 一句话目标

Austere eval 应该是任务能力诊断系统:

> 它不证明 Austere 在 benchmark 上厉害;它持续揭示 Austere 在真实 agent 工作中哪里更可靠、哪里更脆弱、下一步该改哪一层。
