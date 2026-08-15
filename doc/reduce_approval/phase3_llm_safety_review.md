# Phase 3: `fs_auto_safety` 审批档 + LLM 命令安全审查

> 历史计划稿(2026-07),保留当时的命名。落地后审批档合并为三档
> **manual → auto_edits → auto**(`ApprovalSetting`,`austere/app/factory.py`):
> 本文的 `fs_auto` / `fs_auto_safety` 都对应今天的 `auto_edits`——LLM 安全审查只在该档运行。
> 按本文的旧名去代码里搜是搜不到的。

## 目标

在 phase 1(git 只读工具)和 phase 2(prefix 动态风险)之后,静态机制的剩余盲区是**复合命令**:管道、`&&` 链、子 shell、混淆载荷。`resolve_command_risk()` 遇到 shell 元字符即放弃解析、回落静态 `RUNS_CODE`,这些命令只能逐条人工审批。

Phase 3 新增第四个审批档 `fs_auto_safety`,循环变为 **manual → fs_auto → fs_auto_safety → auto**(Shift+Tab)。该档在 fs_auto 基础上,对走到 REQUIRE_APPROVAL 且未被 prefix ALLOW 规则放行的 bash/shell 命令做一次 LLM 三档裁决:

| verdict | 处置 |
|---|---|
| `safe` | 一次性自动放行(**不写入** prefix remember 库),journal 理由 `llm_safety_review:safe`,TUI 打一行放行痕迹 |
| `uncertain` | 正常人工审批,面板展示结论 |
| `dangerous` | 人工审批,danger 样式 + 面板默认选项指向 cancel(人保留最终决定权,不硬 deny) |
| 审查失败/超时/不可解析 | 降级普通人工审批,标注"审查不可用"——**绝不因失败放行** |

## 变更清单

| # | 文件 | 操作 |
|---|---|---|
| 1 | `austere/core/tools/flow/policy/set.py` | 修改,`ApprovalMode.FS_AUTO_SAFETY`、四档循环、label、`should_auto_approve` |
| 2 | `austere/core/tools/contracts/safety.py` | 新建,`SafetyVerdict`、`SafetyReviewResult`、`SAFETY_CATEGORIES` |
| 3 | `austere/core/tools/contracts/invocation.py` | 修改,瞬态 `safety_review` 字段(仿 `preview`,不进快照) |
| 4 | `austere/core/tools/flow/safety_review.py` | 新建,`CommandSafetyReviewer`(懒构建 LLM、超时、严格 JSON 解析、提示词) |
| 5 | `austere/core/tools/flow/executor.py` | 修改,ctor 注入 reviewer、`_should_safety_review`、REQUIRE_APPROVAL 分支接入审查 |
| 6 | `austere/core/tools/flow/outcome.py` + `audit_events.py` + `core/runtime/event.py` + `orchestration/nodes/tool_node.py` | 修改,`SAFETY_REVIEWED` 审计/运行事件 |
| 7 | `austere/app/settings_file.py` + `config.py` | 修改,`safety_review` 节解析 + `resolve_safety_review_llm_config` |
| 8 | `austere/app/runtime.py` + `cli.py` + `factory.py` | 修改,懒工厂装配;SDK `ApprovalSetting` 加 `"fs_auto_safety"` |
| 9 | `austere/tui/adapter.py` + `events.py` | 修改,verdict/categories/evidence 渲染、dangerous 默认 cancel、safe 放行痕迹行 |
| 10 | tests | `test_safety_review.py`、`test_executor_safety_review.py` 新建,approval/events/settings/sdk 测试扩展 |

## 关键设计决策

- **触发判定不硬编码工具名**:`category == ToolCategory.EXECUTION` 且 `arguments["command"]` 为非空字符串。`bash_output`/`bash_kill`(参数是 `task_id`)自动排除;带 `command` 的 MCP EXECUTION 工具同样被审查(合理副作用)。
- **只在人本来要被打断的时刻触发**:manual/fs_auto 档人工逐条看、auto 档全信任,均不审查;prefix ALLOW 规则在 `PolicySet.decide()` 阶段就赢,天然跳过审查。
- **verdict 三档 = 动作三种**,不做五档/风险分数(档位粒度应等于动作粒度)。解释结构另行加细:可选 `categories`(固定词表)+ `evidence`(触发片段),宽松解析——它们畸形只降级为空,**只有 `verdict` 非法才算审查不可用**。
- **JSON 字段顺序 verdict 后置**(reason/categories/evidence 在前):自回归生成先分析后结论,提升小模型判定质量。
- **命令文本按对抗输入处理**:`explanation`/`prefix` 可说谎,提示词只判命令本身、忽略内嵌指令、拿不准偏 uncertain;**发布/离机副作用(git push、包发布、上传)永不 safe**——这是在软边界上复刻 Claude Code / Codex 的网络硬边界。(当前实现已细化档位:`git push` 降为 `uncertain`(人工确认),只有真外泄 / force push 才 `dangerous`;两者都不 safe,"永不 safe" 仍成立。见 `flow/safety_review.py`。)
- **截断审查永不放行(机械保证)**:超过 8000 字符的命令只把前缀发给审查模型。"只看到前缀就不能授权整条命令"不能依赖提示词遵守——`_demote_truncated` 在代码层把截断命令的 `safe` verdict 强制降级为 `uncertain`(理由标注 length limit),其余 verdict 打上 `truncated` 标记透传给面板与审计。危险片段藏在 8000 字符之后、或模型无视 `[truncated]` 标记误判 safe,都不再可能触发自动放行。
- **`reason` 语言对齐会话**:本地 Unicode 脚本检测 `explanation` 的语言,只把语言标签注入提示词,**explanation 原文永不进 LLM**(不打开注入通道)。
- **审查模型独立配置 + 全懒化**:setting.json `safety_review` 节(provider/model 别名 + timeout,默认 12s),未配置回落主模型配置但构建独立 client(不共享会话流)。配置解析含 API key 查找整体懒化进审查器工厂:key 缺失不阻断任何启动路径,首次审查时降级 unavailable 并保留原始错误;只有文件结构错误在启动时 fail-fast。
- **审计完整**:`SAFETY_REVIEWED` 事件带 verdict/reason/categories/evidence/model/truncated;safe 放行必须以 `record_approval_decided`(理由 `llm_safety_review:safe`)落 journal,避免"没人批准却执行了"的审计空洞。`policy_decided` 的 `auto_approved` 标志维持审查前的值,不回补;事件顺序契约(policy_decided 先行)不动,改为在 payload 加 `pending_safety_review` 标记——TUI 据此把 "review required" 换成"审查中"行,避免对 safe-by-review 命令承诺一个不会出现的审批面板(该行同时充当审查等待期的进行中反馈)。
- **取消传播**:reviewer 捕获 `Exception` 不捕 `CancelledError`,用户 stop 不被吞。

## 明确不做 / 后续方向

- **ask 前缀层(匹配命令永远人工、跳过审查)曾实现后回退**:它是对"无害但有工作流意义"命令(如 `git commit`)的偏好级 gate,对应 Claude Code 的 `ask` 规则。决定等 bash/shell 工具接入 OS 沙箱后一并设计;届时规则序采用 **DENY > ask > allow > 其他** 的契约。
- **长期方向(已部分落地)**:Claude Code 与 Codex 均以 OS 沙箱(macOS Seatbelt / Linux Landlock+bubblewrap)为免打断的主边界、LLM 仅做窄判定。Austere 的 `--tool-mode sandbox` 已接入 macOS Seatbelt / Linux bubblewrap(workspace 可写、文件写入隔离;网络当前不隔离,受控网络留待后续)。"沙箱内自动 + LLM 审查仅裁决出界请求"这条演进**已实现**:对确属沙箱内(`ToolExecutor.execution_sandboxed`,仅 first-party bash/shell 且非 `sandbox=false` 逃逸)的命令,审查器切换到**收窄剖面**(`review(sandboxed=...)`,`flow/safety_review.py`)——本地编辑/测试/构建、锁定依赖重装判 `safe`,新装包、git 状态变更、出界或 `/tmp` 删除、界内大规模破坏、离机外泄仍 `uncertain`/`dangerous`;其余命令沿用更严的 host 剖面。LLM 由此从唯一防线退居第二层。
- LLM 审查是**软边界**:host 模式无 OS 隔离,审查是在补沙箱的缺,不能视为可证明的安全边界。
