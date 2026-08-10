# 测试套件模块化迁移记录

## 任务说明

当前测试套件大部分集中在 `tests/` 顶层，多个大文件同时覆盖不同源码模块。这种平铺结构使模块归属不清晰，也会在维护单一行为时引入过大的阅读和上下文成本。

本任务将整个测试套件迁移为按主要源码边界组织的目录结构，并拆分混合多个模块的大测试文件。迁移完成后，开发者应能从源码模块直接定位其主要测试，而不需要读取大型综合测试文件。

本文档是迁移过程的长期台账。每个迁移阶段都必须记录范围、文件变化、验证结果、实施偏差和遗留风险。记录只陈述仓库中已经确认或实际完成的事实，不以可能被删除的任务文件作为前提。

## 已决定的目标结构

测试目录镜像源码的主要边界，但不机械复制源码内部每一层目录。

```text
tests/
├── api/
├── app/
├── core/
│   ├── artifacts/
│   ├── context/
│   ├── instructions/
│   ├── llm/
│   ├── orchestration/
│   ├── persistence/
│   ├── prompts/
│   ├── resources/
│   ├── runtime/
│   ├── skills/
│   └── tools/
├── integration/
├── tui/
├── helpers/
└── conftest.py
```

目录规则：

- `tests/core/<模块>/` 对应 `austere/core/<模块>/` 的主要边界。
- `tests/app/`、`tests/api/`、`tests/tui/` 分别对应各自源码包。
- 不继续机械镜像 `flow/`、`implementations/`、`providers/` 等内部层级；通过清晰的测试文件名表达更细的被测对象。
- 测试按主要被测行为归属，而不是按它导入的所有模块归属。
- 真正跨包、端到端或无法合理归入单一主要模块的测试放入 `tests/integration/`。
- `tests/helpers/` 只放被多个测试模块复用、没有跨测试共享可变状态的测试基建。
- 根目录只保留全局 `conftest.py` 以及确有全局意义的测试基础文件；迁移结束后不保留按历史阶段命名的平铺测试文件。

## 迁移范围

最终范围包含当前测试套件中的全部测试，不限于现有大文件。

执行顺序采用“大文件优先、同模块归拢、最终清理平铺文件”的策略：

1. 先拆分同时覆盖多个模块的大文件，将测试放入最终目录，而不是创建新的顶层平铺文件。
2. 每处理一个主要模块时，同时盘点该模块现有的小测试，但是否在同一阶段迁移由阶段计划根据审查规模决定。
3. 大文件拆分稳定后，再迁移剩余平铺小文件。
4. 最后整理跨模块集成测试和真正共享的 helper，并清理空目录、历史命名和重复基础设施。

## 迁移约束

- 只搬移测试、decorator、常量和必要 helper，不修改测试逻辑、断言或参数化数据。
- 不为适应目录变化而改变产品源码行为。
- 不修改全局测试隔离语义；`tests/conftest.py` 继续作为全局环境隔离入口。
- 不引入跨测试共享的可变状态。
- 场景型 fake 随所属测试移动；只有存在多个稳定消费者时才抽取共享 helper。
- 不把测试模块作为其他测试模块的 helper 导入。
- 每次只执行一个经过批准的迁移阶段；完成独立验收后再开始下一阶段。
- 新测试文件以约 800 行作为审查阈值。超过阈值时必须记录保持内聚而不继续拆分的原因。
- 不通过删除、弱化、跳过测试或添加 lint/type suppression 来获得通过结果。

## 等价性与验收协议

固定用例数会随着分支功能演进而变化，因此每个阶段必须在同一 commit、同一环境下建立自己的拆分前基线。

### 阶段开始前

记录：

1. 当前 commit、分支和工作区状态。
2. 待迁移原文件列表。
3. 每个原文件的顶层测试函数数。
4. pytest 展开参数化后的完整 collected node ID manifest。
5. 全仓 pytest collected item 数。
6. 完整 decorated test definition 的源码片段或指纹；范围从最早 decorator 到函数末行。
7. skip、xfail 和平台条件等收集信息。

### 阶段完成后

必须确认：

1. 将模块路径前缀归一化后，新旧 collected node ID manifest 完全一致。
2. 顶层测试函数数守恒。
3. 测试名、fixture 参数、decorator、参数化数据和测试函数内容保持不变。
4. 每个新测试文件可以单独收集和执行。
5. 本阶段全部目标文件联合执行通过。
6. `uv run pytest` 全套通过。
7. `uv run ruff check .` 通过。
8. 新目录仍能继承预期的 `conftest.py` fixture；目录移动没有改变测试隔离语义。
9. `git diff` 中没有未记录的产品源码、配置或测试逻辑变化。
10. 没有遗留临时脚本、manifest、调试文件或重复测试。

## 已确认的初始基线

以下数据记录于 2026-08-10，仅描述当时的分析环境；实际迁移阶段开始时必须重新生成基线。

- 分支：`feat/sub_agent`。
- 分析开始和结束时工作区均为干净状态。
- 全仓 pytest 收集结果：2309 个 items。
- 最大的综合工具测试文件：4194 行、132 个顶层测试函数、177 个 pytest items。
- 当前可收集测试模块主要平铺在 `tests/` 顶层，只有 TUI 测试已经形成独立目录。
- 本阶段尚未修改、移动或拆分任何测试。

## 总体阶段

状态只使用：`待规划`、`待开始`、`进行中`、`受阻`、`已完成`。

| 阶段 | 范围 | 状态 | 完成条件摘要 |
|---:|---|---|---|
| 0 | 建立目标目录决策、迁移规则和长期台账 | 已完成 | 目标结构、归属规则和记录模板明确 |
| 1 | 拆分综合工具测试，迁入 `tests/core/tools/`、`resources/`、`artifacts/`、`persistence/`、`integration/` 等最终目录 | 已完成 | 177 个 items 守恒，定向、全套和 Ruff 通过 |
| 2 | 拆分综合 runtime 测试，迁入 `tests/app/`、`tests/core/runtime/`、`orchestration/` 等目录 | 已完成 | 101 个 items 守恒，定向、全套和 Ruff 通过 |
| 3 | 拆分 runtime reminder 测试，迁入 `tests/app/` 与 `tests/core/context/` 等目录 | 已完成 | 85 个 items 守恒，定向、全套和 Ruff 通过 |
| 4 | 拆分 TUI events 和 tool renderer 大文件，保持在 `tests/tui/` 下形成内聚文件 | 待开始 | TUI fixture 语义不变，TUI 与全套验证通过 |
| 5 | 拆分 REPL/command 大文件，迁入 `tests/app/` | 待开始 | 本阶段 manifest 守恒并完成完整验收 |
| 6 | 拆分 provider adapter 大文件，迁入 `tests/core/llm/` | 待开始 | 本阶段 manifest 守恒并完成完整验收 |
| 7 | 拆分 SQLite/persistence 大文件，迁入 `tests/core/persistence/` | 待开始 | 本阶段 manifest 守恒并完成完整验收 |
| 8 | 拆分 context 大文件，迁入 `tests/core/context/` | 待开始 | 本阶段 manifest 守恒并完成完整验收 |
| 9 | 拆分 bash server 和 sandbox 大文件，迁入 `tests/core/tools/` | 待开始 | 平台条件保持，定向和全套验证通过 |
| 10 | 将剩余平铺小测试按主要模块迁入最终目录 | 待开始 | `tests/` 顶层不再保留模块归属明确的测试 |
| 11 | 整理跨模块 integration 测试和共享 helper | 待开始 | 无不必要抽象或共享可变状态 |
| 12 | 最终结构、命名、收集结果和文档收尾 | 待开始 | 全套和 Ruff 通过，迁移记录完整 |

阶段边界可以在后续计划中细化，但任何调整都必须追加记录原因，不能覆盖已经发生的历史。

## 阶段记录

### 阶段 0：目标结构与迁移规则

- 日期：2026-08-10。
- 状态：已完成。
- 范围：分析现有测试平铺结构和源码主要模块边界，确定最终迁移方向。
- 修改文件：新增本迁移记录。
- 已确认决策：
  - 测试目录镜像 `core/app/api/tui` 等主要边界，不机械复制源码全部内部目录。
  - 最终迁移全部测试，大文件优先。
  - 混合测试按主要被测行为归属，真正跨包端到端测试进入 `tests/integration/`。
- 验证：确认写入前工作区干净；文档写入后检查 git 状态和文档内容。
- 偏差：最初考虑继续在 `tests/` 顶层创建拆分文件，已根据目标架构放弃；后续拆分直接进入最终模块目录。
- 遗留风险：阶段 1 中部分综合工具测试同时涉及 executor、resource resolver、persistence 和 orchestration，必须在计划中逐项确定主要归属。
- 下一阶段：进入计划模式，制定阶段 1 的精确符号映射、目录归属、helper 所有权、迁移顺序和自动验证方案。

### 阶段 1：综合工具测试模块化迁移

- 日期：2026-08-10。
- 状态：已完成。
- 范围：将综合工具测试中的全部测试按主要被测行为迁入 `tests/core/` 与 `tests/integration/` 的最终模块目录；未顺带迁移其他平铺小测试。
- 执行基线：提交 `556ecc44`，开始时工作区干净；132 个顶层测试函数、177 个 pytest items，全仓 2309 个 pytest items。
- 修改文件：删除原 4194 行综合测试文件；新增 22 个模块化测试文件、3 个共享 helper 模块和 9 个 package 初始化文件；更新本台账。
- 目标归属：tools 96 个顶层测试，resources 20 个，persistence 2 个，orchestration 2 个，artifacts 2 个，integration 10 个，合计 132 个。
- Helper 结果：23 个原顶层 helper 全部有唯一归属；其中 7 个进入 `tests/helpers/` 的 3 个窄模块，其余 16 个随单一测试文件移动。场景型 LLM、MCP、clock 和 recorder fake 均保持测试本地，没有新增共享可变状态。
- 等价性检查：132 个完整 decorated test definitions 和 23 个 helper definitions 与迁移前源码逐字节一致；归一化后的 177 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏或重复。
- 文件规模：最大新测试文件为 MCP provider 测试，共 482 行；全部 22 个测试文件低于 800 行。
- 独立验证：22 个新测试文件均单独执行通过；参数化展开后合计 177 项。
- 联合验证：阶段目录 `177 passed`。
- 全仓验证：`2289 passed, 20 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；未新增 `@pytest.mark.integration`，目录归属没有改变现有 marker 语义。
- 已处理问题：
  - 首次运行原文件时，tiktoken 下载 `cl100k_base` 缓存经本地代理发生瞬时 SSL EOF，结果为 176 passed、1 failed；未修改文件时单独重跑失败项通过，缓存就绪后完整原文件为 `177 passed`。
  - 初次生成时每个新文件继承了综合 import 块；Ruff 自动删除和排序 1920 个冗余 import 项后，发现 output-persistence 文件缺少原有 `web_fetch_module` module import。只补齐文件头 import 后，定向和全套验证均通过，测试定义未改变。
- 偏差：无范围或归属偏差；实现过程中只补齐了生成器遗漏的文件头 import。
- 遗留风险：新增 `tests/__init__.py` 将 tests namespace package 固化为普通 package，当前全套测试已覆盖本仓库导入行为，但外部只加载单个测试文件的非标准调用方式未单独验证。
- 下一阶段：规划综合 runtime 测试的模块归属和拆分边界。

### 阶段 2：综合 runtime 测试模块化迁移

- 日期：2026-08-10。
- 状态：已完成。
- 范围：只拆分 `tests/test_runtime_v2.py`；未触碰 runtime reminder、REPL command 或其他平铺测试。
- 执行基线：提交 `4d9938a7`，分支 `feat/sub_agent`，开始时工作区干净；原文件 3761 行、100 个顶层测试函数、24 个顶层 helper/fake、101 个 pytest items，全仓 2309 个 pytest items。
- 修改文件：删除原综合测试文件；新增 `tests/app/__init__.py`、`tests/app/` 下 10 个 runtime/runner 测试文件、`tests/core/orchestration/` 下 2 个 node 测试文件，以及 `tests/helpers/` 下 3 个共享 helper 模块；更新本台账。
- 目标归属：app runtime 与 runner 迁入 10 个文件、共 67 个顶层测试；core orchestration 迁入 2 个文件、共 33 个顶层测试。主要被测行为均在 app runtime/runner 或 orchestration node，因此没有为满足目录名称而强行迁入 `tests/core/runtime/`。
- Helper 结果：24 个原顶层 helper/fake 全部有唯一归属；`FinalOnlyLLM`、`_make_runtime`、两个 reasoning fake 及两个 recovery helper 共 6 个定义进入 3 个窄共享模块，其余 18 个场景型 fake/helper 随唯一消费文件移动，没有共享可变状态。
- 等价性检查：100 个完整 decorated test definitions 和 24 个 helper/fake definitions 与迁移前源码逐字节一致；归一化后的 101 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏或重复。
- 收集条件：39 个 async 测试均保留 asyncio marker；唯一参数化测试仍按两个 `restore_workspace` 值展开；本阶段没有 skip、xfail 或收集期平台条件。
- 文件规模：最大新测试文件为 recovery batch controls 测试，共 736 行；全部 12 个测试文件低于 800 行。
- 独立验证：12 个新测试文件均单独收集和执行通过；参数化展开后合计 101 项。
- 联合验证：阶段文件 `101 passed`。
- 全仓验证：`2289 passed, 20 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 在生成后只删除和排序从原综合 import 块继承的冗余 import，没有修改测试定义。
- 偏差：无。目标测试直接位于 `tests/app/`，没有机械复制 `austere/app/runtime/` 内部目录层级。
- 遗留风险：本阶段测试在 macOS 上完成；阶段测试本身无平台 skip，全仓 20 个既有平台 skip 未在其他平台补跑。
- 下一阶段：规划并拆分 `tests/test_runtime_reminders.py`，迁入 `tests/app/` 与 `tests/core/context/` 等主要归属目录。

### 阶段 3：runtime reminder 测试模块化迁移

- 日期：2026-08-10。
- 状态：已完成。
- 范围：只拆分 `tests/test_runtime_reminders.py`；未触碰 TUI events、REPL command 或其他平铺测试，未修改产品源码行为。
- 执行基线：提交 `caea4ba1`，分支 `feat/sub_agent`，开始时工作区干净；原文件 2258 行、85 个顶层测试函数、24 个顶层 helper/fake/常量、85 个 pytest items，全仓 2309 个 pytest items。
- 修改文件：删除原综合测试文件；新增 13 个模块化测试文件、4 个窄共享 helper 模块，以及 `tests/core/context/`、`tests/core/llm/`、`tests/core/prompts/` 的 3 个 package 初始化文件；更新本台账。
- 目标归属：app runtime、replay、recovery、task、background 与 subagent 行为迁入 `tests/app/` 下 9 个文件、共 65 个顶层测试；context 迁入 1 个文件、12 个测试；orchestration 迁入 1 个文件、6 个测试；LLM adapter 与 prompt contract 各迁入 1 个文件、各 1 个测试。单个 persistence codec 往返测试保留在 context reminder 文件，因为其主要断言是 reminder 历史语义。
- Helper 结果：24 个原顶层 helper/fake/常量全部有唯一归属；其中 16 个进入 `tests/helpers/` 的 4 个窄模块，其余 8 个场景型 fake/helper 随唯一消费文件移动，没有共享可变状态或测试模块互相导入。
- 等价性检查：85 个完整 decorated test definitions 和 24 个 helper/fake/常量 definitions 与迁移前源码逐字节一致；归一化后的 85 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏或重复。
- 收集条件：10 个 async 测试均保留 asyncio marker；本阶段没有参数化、skip、xfail 或收集期平台条件。`os.name` 运行期断言分支保持原样。
- 文件规模：最大新测试文件为 recovery reminder 测试，共 297 行；全部 13 个测试文件和 4 个 helper 文件均低于 800 行。
- 独立验证：13 个新测试文件均单独收集和执行通过；合计 85 项。
- 联合验证：阶段文件 `85 passed`。
- 全仓验证：`2289 passed, 20 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 在生成后只删除和排序从原综合 import 块继承的 858 个冗余 import，没有修改测试或 helper 定义。
- 偏差：批准计划最初将 `_append_user_text` 归为 subagent recovery 文件本地 helper；实施前引用检查确认 rollback 测试也消费该 helper，因此将其与其他跨 subagent 文件 helper 一并迁入 `tests/helpers/runtime_subagent_reminders.py`，避免重复定义或测试模块互相导入。测试归属和阶段范围无其他偏差。
- 遗留风险：本阶段在 macOS 上完成；阶段测试没有平台 skip，但 `os.name` 的 Windows 运行期分支未在 Windows 上补跑，全仓 20 个既有平台 skip 未在其他平台验证。
- 下一阶段：规划并拆分 TUI events 和 tool renderer 大文件，在 `tests/tui/` 下形成内聚测试文件。

## 后续阶段记录模板

每完成一个可独立验证的阶段，在本节后追加记录，不覆盖历史：

```markdown
### 阶段 N：名称

- 日期：YYYY-MM-DD。
- 状态：进行中 / 受阻 / 已完成。
- 范围：本阶段迁移的原文件、测试簇和 helper。
- 目标目录：测试迁入的模块目录及归属理由。
- 修改文件：新增、删除和修改的文件。
- 基线：顶层测试函数数、pytest items、manifest 或指纹位置。
- 实施结果：实际完成内容。
- 验证：执行的命令及通过、失败、skip、xfail 摘要。
- 等价性检查：node ID、decorated definition、行数和 diff 检查结果。
- 偏差：与批准计划不同之处及原因；无则写“无”。
- 遗留风险：尚未验证的平台、依赖或后续事项；无则写“无”。
- 下一阶段：下一步的明确范围。
```

失败或受阻的尝试也要简要记录原因、诊断和处理方式，不能只保留最终成功结果。