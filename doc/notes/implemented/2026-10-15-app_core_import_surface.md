# 收窄 app 对 core 的依赖面

> 创建 2026-10-15 · 最后修改 2026-10-15

> 实施说明（2026-10-15）：已在 `refactor/layer-boundaries` 分支实施，并与 app 运行时服务化一起完成。与下文提议的差异：
> 规则细化为“app 的普通模块只从 core 的**包入口**导入、不导入叶子模块”（不限于 `austere.core.<子包>` 这一层），
> 且只导入入口 `__all__` 声明的名称（入口可以把子模块声明为命名空间，如 `core.runtime.rollback`），
> 具体工具留在各自的 `tools.implementations.<tool>` 包入口；装配模块名单为 `app/cli.py`、`app/factory.py`、
> `app/runtime/core.py`、`models.py`、`tooling.py`；`app/frontend.py` 不设例外；api→core 不收窄；未使用延迟导出。
> 下文“状态：提议”是提议时的记录。当前规则见[app 内部结构](../../v2_architecture.md#app-internals)。

状态：提议，未实施。文中数据测于 2026-10-15 的 `refactor/layer-boundaries` 分支（已完成层级方向测试、
结果推导下沉 app、TUI 经 `app/frontend.py` 访问 core）。实施前重新测量，按当时的代码调整方案。

## 问题背景

层级方向已由 `tests/integration/test_layer_boundaries.py` 约束：core 不导入上层，TUI 只导入 app，
app→api 的反向依赖已消除，当前分层见[架构](../../v2_architecture.md#layers)。剩下的问题是 **app 依赖 core
的“面”太宽**：方向正确，但 app 绑定了 core 的内部模块布局。

用语法树统计（包括函数内延迟导入）：

| 指标 | app | api |
|---|---|---|
| 导入 core 的语句 | 237（31 个文件） | 30（10 个文件） |
| 涉及的不同 core 模块 | 77 | 25 |
| 经子包入口（`austere.core.<子包>`）导入 | 32 | 1 |
| 直接导入深层模块 | 205 | 29 |

按子包分布（app）：tools 81、runtime 45、context 36、persistence 24、llm 21、prompts 13、orchestration 8，
其余个位数。最集中的文件是 `app/runtime/core.py`（38 条），其后是 `runtime/recovery.py`、`session.py`、
`app/frontend.py`、`runtime/reminders.py`、`views.py`。

core 的 12 个子包都已有 `__init__.py` 并定义了 `__all__`，但入口与 app 的实际需求不匹配：
app 以深路径导入的不同名称共 159 个（按“子包 + 名称”去重），43 个已在对应子包的 `__all__` 中，116 个没有。

| 子包 | 已导出 | 未导出 |
|---|---|---|
| tools | 15 | 60 |
| runtime | 5 | 19 |
| context | 6 | 11 |
| llm | 3 | 8 |
| persistence | 6 | 7 |
| prompts | 6 | 6 |
| orchestration | 2 | 5 |

入口现状：

- 入口导出的范围很不均匀：`core/runtime/__init__.py` 只导出 7 个名称，`core/tools/__init__.py` 导出 30 个。
- `core/tools/__init__.py` 已经在导入时直接加载具体实现（`implementations.builtins` 的
  `build_local_provider`、`ALL_BUILTIN_TOOL_NAMES`，`implementations.user_question` 的
  `AskUserQuestionResult`）。全仓库经该入口导入的名称只有 `ToolApprovalResult`，且只出现在测试中，
  没有调用方经入口使用这些具体实现。
- 没有任何子包入口使用模块级 `__getattr__` 做延迟导出。

后果：core 内部挪动一个模块，app 就要跟着改；评审时也无法从 core 一侧看出哪些名称被上层依赖、
哪些可以自由修改。

收益的实际规模：2026-07-15 至 2026-10-15，core 内只有一次模块改名
（`5cacfd49`，system reminders 改名为 runtime reminders），而且同时改了类名，即使 app 经入口导入也要跟着改。
也就是说，这段时间里本提案能挡住的“只挪位置、不改名称”的变动为零。当前的主要收益是让上层依赖在 core 一侧可见，
而不是减少已经发生的连带修改。

## 需求范围

要做：

- 为每个 core 子包确定“对上层公开”的名称集合，作为该子包 `__init__.py` 的 `__all__`。
- app 的普通模块只经子包入口导入 core。
- 深路径导入只允许出现在装配模块中，候选为 `app/factory.py`、`app/runtime/assembly.py`、
  `app/runtime/core.py`；它们需要接触具体工具实现与 provider。实施时按实际需要确认名单，名单越短越好。
- 扩展边界测试，把上面的规则写进去。

待决（实施前由维护者决定）：

- api→core 是否同样收窄。api 是公共 SDK，直接使用 `Run`、`Step`、`HistoryItem`、`ToolSelection` 等
  core 类型；收窄可以减少 core 内部变化对 SDK 的冲击，但 api 的需求和 app 不同，可能需要单独的公开集合。
  倾向：本提案不处理。api 只有 30 条 core 导入，且 SDK 本来就把这些 core 类型交给使用者；
  等 app 的公开集合稳定后再单独评估。
- `app/frontend.py` 是否改为从子包入口转出。它本身就是转出模块，可以视为另一类装配点。
  倾向：不设例外，同样经子包入口导入。它转出的名称多为供 TUI 使用的契约类型，正好用来检验公开集合是否合理；
  确属实现细节的名称再逐个评估（尚未逐个核对）。

不做：

- 不搬移或拆分 core 的目录结构；本提案只改“从哪里导入”，不改“定义在哪里”。
- 不复制类型或在 app 中包装 core 类型。
- 不处理 app 内部对 `AgentRuntimeV2` 私有属性的访问（如 `rt._llm`），那是 app 内部的结构问题。

## 设计理由

- 子包入口已经存在，补齐 `__all__` 是最小的结构变化，不需要新的模块或包。
- 公开集合的定义权在 core 一侧：改 core 的人看 `__all__` 就知道哪些名称有上层使用者。
- 装配模块天然需要接触具体实现（选择哪些工具、构造哪个 provider），强行经入口只会把实现细节塞进入口。
  把例外限定在少数装配模块，比把所有名称都导出更能体现真实边界。

## 候选规则与测试扩展

在现有的 `test_layer_imports_follow_dependency_direction` 之外增加一条测试：

- 对 `austere/app/**/*.py`，凡是导入 `austere.core.<子包>.<更深>` 的语句都算违规，
  除非文件在装配模块名单内。
- 违规报告格式与现有测试一致：`相对路径:行号 模块名`。
- 可选：对每个子包的 `__all__` 加一条检查，确保列出的名称都能从入口取到（防止 `__all__` 写错）。

迁移期间可以先用“只减不增”的例外名单记录尚未迁移的文件，每迁完一个子包就删掉对应条目；
全部完成后删掉例外名单。

## 推进顺序

先只做 tools 作为试点，根据试点的改动量、合并冲突和启动加载变化，决定是否继续后面的子包。
按子包逐个推进，每个子包是一次可单独评审和回退的改动：

1. **tools**：依赖最多（81 条导入语句，60 个名称未导出），也是 core 内部最常调整的子包
   （2026-07-15 至 2026-10-15 的提交中涉及 tools 的文件改动 210 次，其次是 context 和 skills，各 68 次）。
   先区分“契约”（contracts、flow 中的策略与执行入口）和“具体实现”（implementations、providers），
   入口只导出契约；具体实现留给装配模块深路径导入。这意味着要把现有入口中的 `build_local_provider`、
   `ALL_BUILTIN_TOOL_NAMES`、`AskUserQuestionResult` 移出（目前没有调用方经入口使用它们），
   入口也就不再加载 `implementations`。试点前后记录 `import austere` 加载的模块集合和 CLI 启动时间。
2. **runtime**、**context**：依赖次多，且大部分是数据类型，导出风险低。
3. **llm**、**persistence**、**prompts**、**orchestration** 及其余子包。

每一步：补齐 `__all__` → 改写 app 导入 → 跑相关测试与启动加载测试 → 缩小例外名单。

## 风险与取舍

- **启动加载变重**：子包入口导出越多，`import austere.core.<子包>` 时加载的模块越多。
  这可能破坏 `test_import_austere_defers_provider_and_mcp_sdks`（provider SDK 与 MCP 延迟加载）和
  “headless 模块不加载 TUI”的测试，也可能拖慢 CLI 启动。对重的名称（如带第三方 SDK 的 provider），
  入口应使用延迟导出（模块级 `__getattr__`），或干脆不导出，留在装配模块深路径导入。
- **循环导入**：入口模块汇集更多子模块后，core 内部原本互相深路径导入的模块可能经入口形成环。
  core 内部互相导入时应继续使用深路径，不要改用本子包的入口。
- **改动量大、冲突面广**：约 200 条导入要改，会和并行开发冲突。按子包分批合入，每批只改导入。
- **公开集合的维护成本**：`__all__` 成为需要维护的契约。新增上层依赖时要同时改 core 入口，
  这是有意的摩擦，但会让小改动多碰一个文件。
- **Cython 编译后的行为**：`setup.py` 编译 `austere/**`，模块级 `__getattr__` 与重新导出在编译后的行为
  需要按[安装后 wheel 验证流程](../../gitlab_ci.md)实测，源码测试不能证明。

## 成功标准

- app 中深路径导入 core 只出现在装配模块名单内，由测试强制。
- 每个 core 子包的 `__all__` 与 app 的实际需求一致，没有为凑数而导出的名称。
- `import austere` 与 headless 模块的加载范围不变：现有的延迟加载与不加载 TUI 的测试全部通过，
  CLI 启动时间没有可测量的退化。
- 全量测试与 `ruff check` 通过；如果使用了延迟导出，安装后的 wheel 验证通过。
