# Compact 策略分析与改进路线

> 创建 2026-08-01 · 最后修改 2026-08-04

> 2026-07 基于当前实现(`ff021ce6` 附近)的分析。逐项落地时更新状态。

## 现状概述

当前 compact 是单一策略:gate 节点(`context_gate_node.py`)用 tiktoken 估算整个投影的
token 数,超过 `token_budget × compact_threshold`(生效默认 0.9)就路由到
`SummarizeNode`,把**上一条 summary 之后的全部历史**压平成 `<transcript>` 文本
(`adaptive.py:_flatten_items`),让主模型一次性生成 `<summary>`;新 summary 落地后,
投影只保留 `prompt + SUMMARY_HEADER + summary + 之后的条目`。

防御工程已经很扎实,这些是现状的优点,改进时不要退化:

- transcript fence + 数据框架 prompt,防 compactor 被对话尾部带跑;
- `<summary>` compliance 校验 + 一次纠偏重试 + fail-closed(`SummaryComplianceError`);
- `COMPACT_COMPLETED_KEY` no-progress 防死循环(floor 高于阈值时放行给 LLM);
- reminder 双通道:carry(当前 turn 的指令跟过 summary)/ no-carry(可再生投影,
  compact 后重新生成),`COMPACTION_NOTICE` 提示 summary 是转述;
- 图片有独立的投影期淘汰:`HISTORICAL_IMAGE_BYTE_BUDGET` oldest-first 剥离、
  当前 turn 豁免、每张图最多翻转一次(前缀突变有界)。

问题不在健壮性,在**策略只有一档:要么不压,要么全压**。

## 改进点(按价值排序)

### 1. 全量压缩、没有"保留近期原文尾部"(最大质量杠杆)

compact 投影把上条 summary 之后的*所有*条目压平,包括触发压缩的当前 turn 刚产生的
工具结果。auto-compact 经常在任务中途触发,压完后模型只能从转述继续干活。

方向:只压旧前缀,**保留最近 N 个 turn / 最近 X token 的原始消息**,summary 插在
保留尾部之前。投影结构已经支持(`summary + items_after`),需要在 turn 边界切分历史、
只 flatten 前缀;turn 边界判定可复用 `carried_reminder_messages` 的逻辑。
需要仔细处理 reminder carry 与保留尾部的关系。

### 2. 缺少 LLM-free 的分级淘汰(工具结果 microcompaction)

上下文大头是陈旧的大块工具结果。在付出全量 LLM 压缩之前,应有更便宜的一档:
把旧的大工具结果在**投影期**替换成"一行摘要 + 找回路径"的 stub。

已有基础设施:>50k 的输出本来就被 `ToolResultPreparer` 截断并持久化到
`austere://` URI(`ToolResultOutput.persisted`),`read_file` 可找回。

零 LLM 成本、确定性、前缀突变有界(每条结果最多翻转一次)。详细设计与已定
决策见本文末尾"工具结果淘汰设计"一节。

### 3. 前一条 summary 的合并语义有漏洞

压缩投影里,旧 summary 以 `SUMMARY_HEADER`("…Continue based on this context")作为
独立 user 消息放在 `<transcript>` fence **外面**(`adaptive.py:build`),而 compact
prompt 只要求压缩 "the transcript"。两个问题:

- 链式压缩时旧 summary 内容是否并入新 summary 全凭模型自觉,压两三次后早期状态
  (用户约束、决策原因)可能静默流失;
- "Continue based on this context" 是指令形状的文本,正是 compactor 防御的跑偏诱因。

方向:compact 模式下把旧 summary 作为 `[summary]` 数据放进 fence 内
(`_flatten_items` 已有该分支,只是 `items_after` 永远不含 latest summary 本身),
prompt 明确 "merge the prior summary"。

### 4. 压缩调用贵:100% cache miss + 无法用便宜模型

触发点上下文约 0.9×budget,flat transcript 形态与任何 prompt cache 前缀零重叠,
一次压缩 ≈ 一次全价满窗调用。fence 的抗跑偏取舍短期不推翻,但:

- `SingleModelRouter`(`runtime.py`)无视 `purpose="compact"`,压缩永远用主模型。
  setting.json 已有 `safety_review` 独立模型配置的先例,给 compact 加同样入口
  (默认回落主模型);
- 改进点 1 的"只压前缀"同时把单次压缩输入减半。

### 5. 触发信号用 cl100k tiktoken 估算,而非 provider 实测 usage

`TiktokenCounter` 对 DeepSeek/Anthropic 都用 cl100k_base,中文内容偏差可达百分之
几十,实际触发点可能显著偏离 0.9。运行时手里有 ground truth:上次 LLM 调用返回的
`prompt_tokens`。方向:以"上次实测 usage + 新增量的 tiktoken 估算"为触发信号,
tiktoken 只做冷启动和增量。顺带解决 gate/llm 每次 build 全量重 encode 的性能点。

### 6. 小项

- **超大 transcript 无保护**:巨型工具批次可能让上下文一步跳过 provider 硬顶,压缩
  调用自身 request-too-large,无分块/分层摘要兜底。
- **no-progress 之后每 turn 重付一次徒劳压缩**:floor 高于阈值时,`begin_turn` 清掉
  `COMPACT_COMPLETED_KEY`,下个 turn gate 又触发一次注定无进展的压缩才放行。
  可记住 floor,历史无实质增长就跳过。
- **`/compact` 不支持用户 focus 指令**:可选参数透传进 `COMPACT_TASK_MESSAGE`。
- **默认值三处不一致**:builder 0.8(`adaptive.py`)、runtime dataclass 0.8
  (`runtime.py`)、config 0.9(`config.py:DEFAULT_COMPACT_THRESHOLD`),生效的是
  0.9,另两个是误导性死默认值。
- **可观测性**:压缩完成事件无压缩比(前后 token 数),`/stats` 看不到压缩效果。

## 路线与状态

建议顺序:2 → 1 → 3 → 4,5/6 搭车。

| # | 改进 | 状态 |
|---|------|------|
| 2 | 工具结果淘汰(microcompaction) | 已实现(2026-08,`austere/core/context/eviction.py`) |
| 1 | 保留近期原文尾部 | 未开始 |
| 3 | 旧 summary 并入 fence | 未开始 |
| 4 | compact 独立模型入口 | 未开始 |
| 5 | 实测 usage 触发信号 | 未开始 |
| 6 | 小项若干 | 默认值三处不一致已修(统一 0.9);其余未开始 |

## 工具结果淘汰设计(已实现)

讨论中已确认的决策(按讨论顺序):

1. **方案 C:不新增输出持久化**。有 `persisted.uri`(>50k 输出已由
   `ToolResultPreparer` 持久化)的 stub 指 URI 并提示 `read_file` 找回;无 URI 的
   给"确需可重跑/重读"降级指引。如实践证明找回需求真实存在,再升级为
   执行期扩大持久化(方案 A,与 C 叠加而非推倒)。
2. **阈值触发,不用常驻比例预算**。常驻预算会让淘汰随大输出持续发生——每个 turn
   都在很深的位置突变前缀,cache 命中率被打穿。改为:trigger
   (`compact_threshold × token_budget`)之前投影零突变;撞线时一次批量淘汰到
   **滞后水位**(`0.5 × trigger`:每次淘汰事件的前缀 cache 重写成本与深度无关,
   排得深增长空间才大、事件频率才低);
   淘汰后仍超 trigger 才落到全量 LLM 压缩(第二级)。cache miss 从
   "每 turn 一次"变为"每淘汰事件一次"。
3. **flat transcript(compact 投影)使用淘汰后视图**,与 llm 投影不分叉。
4. **手动 `/compact` 同样分级**:强制淘汰**所有**合格候选(floor 到 history 末尾,
   无尾部窗口豁免——与全量压缩的覆盖范围一致);淘汰后仍 > trigger 才跑 LLM
   压缩,否则报告战果、跳过 LLM(上下文很小时提示无可压缩)。
   `token_budget = 0`(计数关闭)时分级不可用,保持旧的直接全量压缩行为。
   实现附注:`/compact force` 跳过分级判定直通全量 LLM 压缩,保留旧语义的
   显式入口(预算内主动把历史浓缩成 summary 的场景)。
5. **淘汰记录进 history,而非 RunState.data**(compact 本就属于交互历史:第二级的
   SUMMARY item 就是先例)。新 `HistoryItemKind.EVICTION` 标记追加在 history
   末尾,content 携带 `{floor_item_id, reason: auto|manual, evicted_count,
   tokens_saved}`——floor 必须在 content 里,因为自动淘汰到水位即停、floor 落在
   中途,不能用标记自身位置。收益:apply 成为不碰 token 计数的纯函数
   (决策一次、精确重放,不依赖分词器跨版本稳定),flip-once 从计数单调性论证
   变成结构性保证,免掉 RunState key/TRANSIENT 豁免/builder 闭包接线,回放可见。

设计要点:

- **合格条件**:TOOL_RESULT 且 result.text ≥ 2000 字符(按字符判定,不依赖
  分词器;天然保护 ask_user_question 回答、审批结论等小而承重的结果)。刻意
  不计 artifact summary 行:stub 只替换 text、保留 artifact 行,线和替换量
  同一口径,stub 后必然跌破合格线——否则 artifact 撑线的条目 stub 后仍合格
  (且 stub 投影更大),flip-once 失效。自动路径豁免投影尾部最近
  `0.25 × token_budget` token 的条目(尾部滞后窗口,跨线的 straddler 计入豁免;
  不看 turn 边界——按 turn 豁免会让单 prompt 长工具循环的全部结果落在豁免区,
  第一级永不触发)。
- **apply 规则**:取 summary 之后范围内**最新**标记,stub 掉 floor 及之前所有
  合格条目;summary 之前的旧标记自然出范围;floor 不在范围内时 fail-closed
  (不淘汰)。
- **自动路径无图拓扑改动**:builder 在 build 时先 apply 已有标记,超 trigger 时
  oldest-first 试算建议放进 `TruncationReport`;gate 通过 `NodeResult` 携带记录,
  engine 在路由前持久化标记(与 summary 落地同模式);llm/compact 节点各自
  新建窗口时读到标记并应用。`overflow_tokens` 按淘汰后总数计,现有 overflow
  路由与 no-progress 防护原样工作;`force_compact` 保持全量压缩语义(不落标记)。
- **stub 内容**(确定性,无时间戳):工具名 + args 预览(截断)+ status/exit_code
  + 原始字符数 + 找回路径;artifact summary 行保留;`tool_call_id`/metadata 不变,
  配对与 provider 消息形状不破坏。
- **非破坏性**:history、journal、TUI 回放、rollback 保留完整数据,淘汰只作用于
  LLM 投影与 compact transcript。
