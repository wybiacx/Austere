# 子 agent 角色注册机制提案

> 创建：2026-10-19。最后修改：2026-10-19。
> 状态：提案，未实施。代码位置核对于 2026-10-19 的 master（`e4f27186`）；实施前重新核对，按当时代码调整映射。
> 早先一份本地 RoleSpec 草稿（未入库）已过时，其中的约束不作为本文依据；本文决策来自 2026-10-19 的讨论。

## 背景

`explore` 是目前唯一的子 agent 角色。“只读探索者”这一角色身份没有集中声明，而是以字面量和按名判断分散在各层：

| 层 | 典型位置 | 绑定方式 |
|---|---|---|
| core 契约 | `core/tools/implementations/subagent/contracts.py:16`（`SUBAGENT_TOOL_NAME = "explore"`）、`:19`（`SubagentRequest` 只有 `task`、`expected_output`） | 单一工具名，请求不带角色 |
| core 工具 | `subagent/tool.py:258-265`（注册时固定 `risk=RiskLevel.READS_FS`）、`subagent/instruction.py:9-27`（委托指导只描述探索） | 固定风险与文案 |
| prompt | `core/prompts/profiles.py:25`（保留名含 `explorer`）、`:117`（`explorer_profile`）、`catalog.py:395-445`（`EXPLORER_*`） | 单一 profile |
| app 装配 | `app/subagent.py:95-109`（固定只读 `SUBAGENT_TOOL_SELECTION`）、`:183`（固定 `prompt_profile="explorer"`） | 单一工具面 |
| app 校验 | `app/runtime/options.py:78`（`Literal["react", "explorer"]`）、`:182-230`（`_validate_explorer_surface` 只在 `prompt_profile == "explorer"` 时生效） | 按 profile 名判断 |
| app 其他按名判断 | `app/runtime/tooling.py:107,114`（计划状态、Git 工具）、`turns.py:159`、`reminders.py:396`、`reminders.py:103`（丢失扫描只认工具名 `explore`） | 按 profile 名或工具名 |
| 设置 | `app/settings_file.py:202-217`（`SubagentEntry`）、`app/config.py:615-631`（`resolve_subagent_selection`） | 全角色共用一段 |
| 公共 API | `api/types.py:154`（`BackgroundTaskKind = Literal["shell", "explore"]`）、`api/background.py:21-22,62,72-79,130-138`、`api/config.py:51`（`background_explore`） | 公开类型即角色名 |
| Host | `host/protocol.py:27`（`PROTOCOL_VERSION = 1`）、生成的 `host/protocol.ts:12` | 同上 |
| TUI | `tui/tools/renderers/subagent.py`、`tui/stream/tool_events.py`、`call_blocks.py:187`、`dispatch.py:59-70`、`retained.py:53-61`、`layout/naming.py:72` | 按工具名 `explore` 判断 |
| 脚本 | `scripts/prompt_inventory.py:39,72-82,102` | 固定 explorer 行 |

直接复制一份接线来新增角色，会让这些位置翻倍，而且容易漏掉 fail-closed 校验：新 profile 名不会触发 `_validate_explorer_surface`，从而绕过只读、无嵌套、无 memory/skills 等约束。

本提案先建立角色注册机制，把 `explore` 迁移为第一个注册条目，之后新增角色只需要“一份声明 + 一个 prompt profile + 测试”。驱动本机制的第一个新角色是 reviewer，它另起提案，见[后续：reviewer](#reviewer-followup)。

## 目标与非目标

目标：

- 在代码中集中声明角色：名称、风险集合、prompt profile、委托说明和工具面细节；工具面、校验、指导、设置、公共类型和展示都从声明推导。
- 角色可以声明高于只读的风险集合（例如在沙箱中执行命令）。机制负责一致性校验、无人值守审批策略和父会话的副作用审计。
- `explore` 迁移后，除对外命名的变化外，可观测行为保持不变。

非目标：

- 用户或项目自定义角色（配置文件、目录加载、信任分层）。
- 常驻成员、成员间消息、Team 拓扑；嵌套仍然封顶一层。
- 子 run 的文件写入并入父 run journal、git worktree 隔离、并行写入合并。
- 按角色定制参数 schema。所有角色共用同一组参数。
- 按会话的角色白名单。需要禁用时，仍可通过 `tool_selection` 整体裁掉 `subagent` 工具。
- reviewer 角色本身。
- 同进程多会话的全局状态问题（例如 `core/tools/implementations/shell/background.py:155` 的进程级退出监听器），另行处理。

## 已确定的决策

| 编号 | 决策 |
|---|---|
| D1 | 角色只在代码中注册，内置角色随版本发布；不支持用户自定义，也不预留加载器。 |
| D2 | 角色可以声明除 `USER_INPUT` 以外的任意风险集合；机制只做声明与工具面的一致性校验（见[校验](#validation)）。 |
| D3 | 对模型只提供一个派生工具 `subagent`，用 `role` 参数选择角色；`subagent_kill` 保持不变。 |
| D4 | 公共后台任务类型统一为 `kind="subagent"`，另加 `role` 字段。这是破坏性变更：Host 协议升到 2 并只支持 2；SDK 的 `background_explore` 改名为 `background_subagents`，不保留旧名。 |
| D5 | 默认启用全部内置角色。需要沙箱的角色在沙箱不可用时仍出现在 `role` 枚举中，派生时返回错误结果。 |
| D6 | 父会话中一次 `subagent` 调用的风险，按所选角色声明的最高风险解析，走父会话的普通审批（manual 模式下会请求用户批准）。 |
| D7 | 子 run 的副作用记为父调用的未知外部副作用，父会话回滚时明确提示无法撤销。允许声明 `WRITES_FS`，但本期内置角色都不使用。 |
| D8 | 能执行命令的角色接受现有沙箱写围栏，也就是可以写工作区；由角色 prompt 约束只运行验证类命令，并把子 run 的执行记录回流给父会话审计。 |
| D9 | 能执行命令的子 run 在沙箱中以 `auto_edits` 运行，执行调用经现有 LLM 安全审查，结果不是 safe 时拒绝并把拒绝反馈给模型。沙箱不可用时派生失败，不降级到 host。 |
| D10 | 设置沿用顶层 `subagent` 段作为所有角色的共享默认值，新增 `subagent.roles.<name>` 按角色覆盖 `provider`、`model`、`timeout_seconds`；`max_concurrent` 保持全局。（这是讨论中提出的默认方案，未有异议。） |
| D11 | 不再注册 `explore` 工具。旧 run 中名为 `explore` 的调用在回放、渲染、恢复和丢失扫描中仍要能识别，并视为 `role="explore"`。 |

## 设计

### 角色声明与注册表

候选形态如下，字段名可以在实施时调整：

```python
@dataclass(frozen=True)
class SubagentRole:
    name: str                      # role 参数取值、设置键、公共 role 字段，如 "explore"
    profile: str                   # 常驻 prompt profile 名，如 "explorer"
    risks: frozenset[RiskLevel]    # 子 run 允许的风险集合，不得含 USER_INPUT
    summary: str                   # 写进工具描述与委托指导的“何时用”说明
    guidance: str                  # 该角色专属的委托与结果处置规则
    git_tools: bool = False        # 是否注册第一方 Git 工具
    extra_deny_names: frozenset[str] = frozenset()
```

- 声明和注册表放在 core，例如 `core/tools/implementations/subagent/roles.py`，prompt 正文仍按治理规则放在 `core/prompts/catalog.py`。如何用声明构建子 runtime，由 app 负责解释。
- `explore` 声明为 `risks={SAFE, READS_FS}`、`git_tools=True`、`profile="explorer"`。现有探索专属的委托规则（只收集事实，不委托评审和判断）移到它的 `guidance` 中。
- 测试可以注册仅用于测试的角色，这些角色不进入产品注册表。

### 机制红线

以下约束是机制常量，任何角色都不能声明豁免：

- 子 runtime 不带派生执行器，嵌套封顶一层。
- 没有人类信道，交互端口始终是“拒绝但把结果反馈给模型”。
- 使用内存 run store；关闭 memory、skills、计划工具、提醒和 vision；Git 范围限定在工作区内。
- 子 run 内不提供后台 shell，也就没有通知的消费方。

### 工具面合成

子 run 的 `ToolSelection` 由声明推导：

- `allow_risks` 等于角色声明的 `risks`。
- `deny_names` 至少包含：`subagent`、`subagent_kill`、`bash_output`、`shell_output`、`skill`、四个 task 工具，以及 `extra_deny_names`。
- 声明了 `RUNS_CODE` 时，子 run 的 shell 只开放前台执行。

<a id="validation"></a>
### 一致性校验

把 `_validate_explorer_surface` 泛化为按角色校验：只要 `prompt_profile` 属于任一注册角色，就要求 runtime 字段与该角色的声明、机制红线完全一致，否则在构造时报错。和现在一样，直接构造 runtime 也不能绕过。

- `RESERVED_PROFILE_NAMES` 和 `prompt_profile` 的取值改为从注册表推导，不再写成 `Literal["react", "explorer"]`。
- 现在按 `== "explorer"` 判断的位置（`tooling.py:107,114`、`turns.py:159`、`reminders.py:396`、`app/factory.py` 对 `system_prompt` 的守卫、`app/config.py` 对 `--prompt explorer` 的拒绝）改为判断“是否为子 agent profile”，或读取角色声明里的对应字段。
- 声明中出现 `USER_INPUT` 时，注册阶段直接报错。

### 派生工具 `subagent`

- 参数：`role`（注册角色的枚举，必填）、`task`、`expected_output`、`task_summary`，有后台任务表时再加 `run_in_background`。`SubagentRequest` 增加 `role`。
- 描述：共享的调用约定，加上每个角色一行 `summary`。同步和后台两种变体的拼装逻辑保持现状。
- 风险：用参数解析风险（`RiskResolution`，Git 和文件系统工具已在使用），按所选角色的最高风险取值（D6）。为此需要在机制里明确定义一个风险高低顺序。未知角色在执行前就被拒绝。
- 主 agent 的指导分为两部分：所有角色共享的处置规则（核实关键锚点、分诊 Open questions、批量并行、重读 `austere://subagent/`、kill 的使用限制），以及每个角色各自的 `guidance`。仍然只在 `subagent` 实际列出时注入。

### 子 runtime 构建

执行器按 `request.role` 查找声明，组装 `HeadlessRuntimeConfig`：

| 项 | 只读角色（无执行风险） | 声明了 `RUNS_CODE` 的角色 |
|---|---|---|
| `tool_mode` | `host`（同现状） | `sandbox`；派生时先检查后端，不可用就返回 `status="error"` 的结果（D5、D9） |
| `approval` | `manual`（同现状，审批请求都会被拒绝并反馈） | `auto_edits` 加 LLM 安全审查；不是 safe 就拒绝并反馈 |
| 写入范围 | 不适用 | 默认沙箱写集合（工作区与临时目录） |
| `prompt_profile`、Git 工具、`tool_selection` | 来自声明 | 来自声明 |

需要注意，按[现行审批规则](../../agent_reference.md#approval)，`auto_edits` 不会自动批准 `NETWORK` 和 `DANGEROUS` 类调用，在无人值守的子 run 中它们都会被拒绝。D2 允许声明这些风险，但本期运行时实际上用不了；等第一个真正需要它们的角色出现时，再定审批策略。

### 父会话审批、回滚与执行审计

- 审批：父会话对 `subagent` 调用按 D6 解析出的风险走普通策略。派生只读角色仍是 `READS_FS`，和现在一样不需要审批。
- 回滚：`app/runtime/rollback.py:548-555` 已经把 `RUNS_CODE`、`NETWORK`、`DANGEROUS` 级别的调用记为未知副作用，所以执行型角色的派生会自动出现在回滚预览里。但 `:556` 只统计非第一方的 `WRITES_FS`，而 `subagent` 是第一方工具，所以 D7 需要显式补上：凡是角色风险超出只读的派生，都记为未知副作用。回滚提示中应带上角色名。
- 执行审计（D8）：`SubagentOutcome` 增加执行记录，至少包含命令、退出码和审批结论。它独立于现有的 `explored` 轨迹（上限 20 行），和答案一起保存到 `austere://subagent/<id>.md` 与工具结果元数据中。

### 设置（D10）

```json
{
  "subagent": {
    "provider": "...", "model": "...", "timeout_seconds": 1200, "max_concurrent": 8,
    "roles": { "explore": { "provider": "...", "model": "...", "timeout_seconds": 600 } }
  }
}
```

- 选择顺序：先看角色段，角色段设置了 provider 时整对使用；再看共享段；最后继承父会话的模型。这与现在 `resolve_subagent_selection` 的“整对使用”语义一致。
- `roles` 里出现未注册的角色名时，启动报错，和现有设置的严格校验一致。

### 公共 API 与 Host（D4，破坏性）

- SDK：`BackgroundTaskKind = Literal["shell", "subagent"]`；`BackgroundTask` 和后台任务开始、结束事件增加 `role`（shell 任务为 `None`）；`ClientConfig.background_explore` 改名为 `background_subagents`；`kill_background_task` 的 kind 取值相应更改。
- Host：`PROTOCOL_VERSION = 2`，只支持 2。版本不一致时沿用现有的 `unsupported_protocol_version` 错误（`host/session.py:185-189`）。会话配置字段同步改名；重新生成 `protocol.ts`，更新 `doc/host_example.ts`，按 [Host TypeScript 检查](../../host_protocol.md#host-typescript)验证。
- 旧的持久化数据（名为 `explore` 的工具结果、`SUBAGENT_TASK_NOTIFIED` 事件）在投影时输出 `kind="subagent"`、`role="explore"`。
- 在 release note 中说明破坏性变更和迁移方法。

### TUI

- 渲染器按工具名 `subagent` 注册，同时把旧名 `explore` 映射到同一个渲染器。标题、后台面板行和完成块显示角色名。
- `TURN_FINISHED` 中的 `background_explorations` 改为按子 agent 统计，回放时兼容读取旧字段。
- 按工具名判断的位置（`tool_events.py`、`call_blocks.py:187`、`dispatch.py:59-70`、`retained.py:53-61`、`live/tool_tail.py`）改为判断“是否为子 agent 派生工具”。

### 旧数据兼容（D11）

- `history_spawned_subagent_ids`（`reminders.py:103`）和 `api/background.py` 的派生投影要同时接受 `subagent` 和 `explore` 两个工具名。
- 丢失和终止标记的文本（`subagent task '<id>' ...`、`[killed subagent task '<id>']`）本来就不含角色名，保持不变。
- 恢复旧 run 时，历史里有 `explore` 调用，但当前工具列表里已经没有这个工具。需要逐个 provider 适配器验证回放能被接受。

## 实施阶段

每个阶段都可以独立合入：

1. **内部泛化，对外不变。** 建立注册表，把 `explore` 迁移为第一个条目；工具面、校验、profile 选择、委托指导和 prompt inventory 都改为从声明推导；加入设置里的 `roles` 段。对外仍然叫 `explore`，现有测试的断言不变。
2. **对外改名与协议升级。** 工具改为 `subagent` 加 `role`，实现 D11 的旧数据兼容；SDK 字段改名，Host 协议升到 2；TUI 改为按派生工具判断。
3. **执行能力路径。** 实现沙箱、`auto_edits` 和安全审查的子 runtime 构建，D6 的风险解析，D7 的回滚统计，以及 D8 的执行审计。用仅测试的执行型角色验证，本期不加入真实的执行型角色。

## 风险

- **执行型角色可以写工作区（D8）。** 沙箱只限制写入范围，而工作区就在范围内，“只跑验证命令”只能靠 prompt 约束，事后靠执行审计发现。沙箱也不隔离网络和全局读取；安全审查对外传和越界读写比较保守，但它[不是安全边界](../../agent_reference.md#approval)。
- **多个执行型子 run 并行**，可能在同一工作区争用缓存和构建目录。本期不提供执行互斥。
- **改名对模型行为的影响**：工具名和描述变了，委托的频率和质量可能变化，需要用 prompt inventory 和实际使用观察。
- **SDK 与 Host 的破坏性变更**会影响已经接入的宿主（例如 Trader）。
- **成本**：执行型角色会同时调用子模型和安全审查模型。

## 成功标准

- `explore` 除对外命名外，可观测行为不变。现有子 agent、API、TUI 相关测试中，只有因改名而必须修改的断言可以改动，并逐条说明原因。
- 能用一个仅测试的只读角色和一个仅测试的执行型角色证明：新增角色只需要声明、profile 和测试，不改机制代码。
- 直接构造一个 profile 属于某注册角色、但工具面不一致的 runtime，必须报错。
- 执行型测试角色：沙箱不可用时派生返回错误；不是 safe 的命令被拒绝并反馈给模型；父会话在 manual 模式下会请求审批；回滚预览列出这次派生；答案文件里有执行记录。
- 含 `explore` 调用的旧 run 能加载、回放、渲染，丢失扫描结果正确。
- Host 以版本 1 打开会话会得到 `unsupported_protocol_version`；TS 类型已重新生成并通过严格检查。
- 通过 `uv run pytest`、`uv run ruff check .`，并对比 `prompt_inventory.py` 的前后结果。

<a id="reviewer-followup"></a>
## 后续：reviewer

reviewer 是本机制要支持的第一个新角色。讨论中涉及过它的能力面、和内置 `code-review` skill 的关系、调用时机、多角度并行审查，以及结论返回后主 agent 如何处置。这些决策都已撤回，留待单独的提案决定。本机制不为 reviewer 预设任何字段或行为；reviewer 提案应只在本机制之上做声明级的增量。

## 实施时确认

- 用于 D6 的风险高低顺序如何定义，特别是 `NETWORK` 与 `RUNS_CODE` 之间。
- 如果声明的风险在本期没有可用工具（例如 `MANAGES_PROCESS`，因为子 run 不提供后台 shell），校验是直接拒绝还是只给提示。
- 怎样只关闭子 run shell 的 `run_in_background`，同时保留前台执行。
- 执行型子 run 是否继承父会话的 `sandbox_writable` 额外写根。建议不继承，只用默认写集合。
- 执行记录的具体形态和长度上限。
- 旧 run 的历史中有 `explore` 调用时，各 provider 能否接受回放。

## 实施时需同步的文档

[探索契约](../../agent_reference.md#explore)（改写为子 agent 角色契约）、[SDK 后台任务](../../agent_reference.md#sdk-background-tasks)、[Host 协议](../../host_protocol.md#host-envelope)、`doc/prompt_governance.md`、`doc/tui_contract.md`、`doc/user_guide.md`，以及对应版本的 release note。
