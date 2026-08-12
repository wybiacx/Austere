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
- `tests/core/runtime/` 最终没有建立：阶段 2 判定原 runtime 测试的主要被测行为全部落在 app runtime/runner 或 core orchestration，不为凑目录名强行迁入（理由见阶段 2 记录）。本树按实际落地结果列出。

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
| 4 | 拆分 TUI events 和 tool renderer 大文件，保持在 `tests/tui/` 下形成内聚文件 | 已完成 | 233 个 items 守恒，定向、全套和 Ruff 通过 |
| 4B | 拆分 TUI approval 和 input app 大文件，保持在 `tests/tui/` 下形成内聚文件 | 已完成 | 133 个 items 守恒，定向、全套和 Ruff 通过 |
| 5 | 拆分 REPL/command 大文件，迁入 `tests/app/` | 已完成 | 127 个 items 守恒，定向、全套和 Ruff 通过 |
| 6 | 拆分 provider adapter 大文件，迁入 `tests/core/llm/` | 已完成 | 99 个 items 守恒，定向、全套和 Ruff 通过 |
| 7 | 拆分 SQLite/persistence 大文件，迁入 `tests/core/persistence/` | 已完成 | 74 个 items 守恒，定向、全套和 Ruff 通过 |
| 8 | 拆分 context 大文件，迁入 `tests/core/context/` | 已完成 | 84 个 items 守恒，定向、全套和 Ruff 通过 |
| 9 | 拆分 bash server 和 sandbox 大文件，迁入 `tests/core/tools/` | 已完成 | 152 个 items 与全部平台条件守恒，定向、全套和 Ruff 通过 |
| 10A | 将 filesystem 工具测试迁入 `tests/core/tools/` | 已完成 | 109 个 items 守恒，定向、全套和 Ruff 通过 |
| 10B | 将 shell / git 工具测试迁入 `tests/core/tools/`，拆分 `test_git_tools.py` | 已完成 | 169 个 items 守恒，定向、全套和 Ruff 通过 |
| 10C | 将 executor / safety / provider / task / subagent 工具测试迁入 `tests/core/tools/` | 已完成 | 145 个 items 守恒，定向、全套和 Ruff 通过 |
| 10D | 将 core 其余平铺小文件迁入 context/llm/persistence/orchestration/prompts/instructions/skills/resources | 已完成 | 133 个 items 守恒，历史阶段命名文件清零 |
| 10E | 将 app 平铺测试迁入 `tests/app/`，拆分 `test_settings_file.py` | 已完成 | 177 个 items 守恒，定向、全套和 Ruff 通过 |
| 10F | 拆分 `test_plan_mode.py` / `test_rollback.py` / `test_sdk_api.py`，新建 `tests/api/` | 已完成 | 98 个 items 守恒，`tests/` 顶层不再保留模块归属明确的测试 |
| 11 | 整理跨模块 integration 测试和共享 helper | 已完成 | node ID 零变化，helper 全部多消费者且无共享可变状态 |
| 12 | 最终结构、命名、收集结果和文档收尾 | 已完成 | 全仓无超阈值测试文件，全套和 Ruff 通过，迁移记录完整 |

阶段边界可以在后续计划中细化，但任何调整都必须追加记录原因，不能覆盖已经发生的历史。

阶段 10 在其计划期间被拆分为 10A–10F 六个子阶段，原文的单行「阶段 10」被这六行取代，
原因记录如下：盘点 `tests/` 顶层确认剩余 39 个平铺测试文件共 831 个 pytest items，是阶段
1–9 单阶段规模（74–233 items）的 3.6 倍，一次执行会明显偏离台账已建立的规模节奏，削弱独立
验收和回归定位能力。子阶段边界按目标模块目录切分，规模落在 98–177 items，与既有阶段可比。
其中只有 5 个文件超过 800 行阈值（`test_plan_mode.py` 1236、`test_sdk_api.py` 1032、
`test_settings_file.py` 1012、`test_rollback.py` 943、`test_git_tools.py` 844），按批准全部
拆分而不是原样平移；其余 34 个文件以平移归位为主。`tests/llm_helpers.py`（被 75 个测试模块
导入）与 `react_playground.py` / `subagent_prototype.py` 两个非测试脚本按批准留给阶段 11 的
共享 helper 整理，不在阶段 10 任何子阶段的范围内。阶段 11–12 的编号和范围保持不变。

阶段 4B 是在阶段 4 计划期间追加的新行，原因记录如下：盘点 `tests/tui/` 时确认
`test_approval.py`（1235 行、52 items）和 `test_input_app.py`（1239 行、81 items）
同样超过 800 行审查阈值，需要拆分；但把它们并入阶段 4 会让单个阶段达到 366 items，
明显偏离阶段 1–3（177/101/85 items）的规模节奏，削弱独立验收和回归定位能力。因此
新增编号 4B 单独执行，阶段 5–12 的编号和范围保持不变。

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

### 阶段 4：TUI events 与 tool renderer 测试模块化拆分

- 日期：2026-08-10。
- 状态：已完成。
- 范围：只拆分 `tests/tui/test_events.py` 与 `tests/tui/test_tool_renderers.py`；未触碰 `test_approval.py`、`test_input_app.py` 或其他 TUI 测试，未改变任何测试逻辑。
- 执行基线：提交 `78db7aa9`，分支 `feat/sub_agent`，开始时工作区干净；`test_events.py` 2301 行、109 个顶层测试、8 个顶层 helper/常量、115 个 pytest items（3 处 parametrize 各 3 例）；`test_tool_renderers.py` 1815 行、118 个顶层测试、4 个顶层 helper/常量、118 个 items；阶段合计 233 items，全仓 2309 个 items。
- 修改文件：删除 2 个原综合测试文件；新增 `tests/tui/` 下 11 个 `test_events_*.py` 与 12 个 `test_tool_renderers_*.py`、`tests/helpers/` 下 2 个共享 helper 模块；修改 `austere/tui/layout.py` 1 处注释；更新本台账。
- 目标归属：events 的 109 个测试按流式与运行生命周期、工具调用与输出流、提交块与 bullet、只读批次、调用行标签与路径显示、完成结果与抑制、策略与安全审查、合并块、后台与 explore 块、通知、间距共 11 个文件；tool_renderers 的 118 个测试按注册表与通用回退、文件读取、write_file、update_file、review diff、bash 审批、bash 结果、工具类小工具、web、plan/skill、task 与 ask_user_question、explore 共 12 个文件。全部留在 `tests/tui/`，`tests/tui/conftest.py` 的 fixture 与 Windows skip 名单未改动。
- 两处按“主要被测行为”而非原文件顺序的归属判断：`test_plan_phase_reads_fold_into_one_2b_line` 虽位于原文件 `plan phase spacing` 分节，但断言的是只读批次折叠为一行 2b，归入 read-only batch 文件；`test_pre_background_run_replay_keeps_merged_block_and_bullet` 断言 explore 回放仍是合并块加 bullet，归入 background blocks 文件。两个原分节 banner 注释因所辖测试被拆散而未随迁。
- Helper 结果：12 个原顶层 helper/常量定义全部有唯一归属。`_event`、`_bullet_triplet` 进 `tests/helpers/tui_events.py`，`_render_to_text`、`_syntax_blocks` 进 `tests/helpers/tui_tool_renderers.py`，四者都是无状态纯函数；`_complete_bash`、`_stream_then_complete_bash`、`_background_notified_event`、`_explore_ctx` 随唯一消费文件移动；`_UPDATE_SUMMARY`/`_UPDATE_DIFF`（含其上方 3 行说明注释）随 result suppression 文件；`_MARGIN` 按 `tests/tui/` 既有惯例在需要它的 2 个文件内各自定义。没有共享可变状态，没有测试模块互相导入。
- 等价性检查：227 个完整 decorated test definitions 与 12 个 helper/常量 definitions（合计 239 个定义）与迁移前源码逐字节一致；归一化模块前缀后的 233 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏或重复。
- 收集条件：3 处 parametrize（policy deny 显示名 ×3、safety verdict ×3、turn outcome ×3）原样保留，展开后阶段仍为 233 items；本阶段测试无 async、skip、xfail 或收集期平台条件。
- 文件规模：最大新测试文件为 read-only batch 测试，共 356 行；23 个测试文件和 2 个 helper 文件全部低于 800 行。
- 独立验证：23 个新测试文件均单独收集和执行通过，单独运行合计 233 项。
- 联合验证：阶段文件 `233 passed`；`tests/tui` 目录 `576 passed, 3 skipped`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。为排除 skip 数与阶段 1–3 记录（20 skipped）的差异来自本次改动，同日在 `78db7aa9` 上用临时 worktree 复跑基线，同样是 `2306 passed, 3 skipped`；差异属于早期运行的环境漂移，与本阶段无关。临时 worktree 已删除。
- 静态检查：`uv run ruff check .` 通过。Ruff 在生成后删除和排序了从原综合 import 块继承的 332 处冗余 import 项。
- 产品源码改动：仅 `austere/tui/layout.py` 中指向被删除测试文件的 1 处注释改为指向 `tests/tui/test_tool_renderers_registry.py`，无行为变化。测试内作为命令字符串出现的 `"tests/tui/test_events.py "` 属于测试数据，保持原样。
- 已处理问题：Ruff 的 F811 自动修复删除了 `test_web_search_shows_and_clears_live_shimmer` 与 `test_web_fetch_live_shimmer_shows_domain` 函数内的 `import austere.tui.display as v2_display`（新文件继承的模块级同名导入使其成为重复定义）。为保持测试定义逐字节不变且不引入 lint suppression，改为删除该文件不再需要的模块级 `v2_display` 导入并还原两处函数内导入，随后指纹比对全部一致。
- 偏差：无归属或范围偏差。按批准在总体阶段表中追加阶段 4B 行（原因见“总体阶段”节），阶段 5–12 编号不变。
- 遗留风险：本阶段在 macOS 上完成，`test_shorten_display_path_relativizes_windows_*` 等测试的 Windows 运行期分支未在 Windows 上补跑；`test_display_tool_name_*` 的被测符号在 `austere/tui/layout.py`，本阶段随渲染器注册表文件归属，是否与既有 `tests/tui/test_layout.py` 合并留待阶段 10/11 决定。
- 下一阶段：阶段 4B，拆分 `tests/tui/test_approval.py`（52 items）与 `tests/tui/test_input_app.py`（81 items）；计划必须显式验收 `tests/tui/conftest.py::pytest_collection_modifyitems` 的 Windows skip 名单（17 个测试名全部来自 `test_input_app.py`，按测试名而非文件匹配）语义不变。

### 阶段 4B：TUI approval 与 input app 测试模块化拆分

- 日期：2026-08-10。
- 状态：已完成。
- 范围：只拆分 `tests/tui/test_approval.py` 与 `tests/tui/test_input_app.py`；未触碰其他 TUI 测试，未改测试逻辑，未改 `tests/tui/conftest.py`。
- 执行基线：提交 `897a8aa7`，分支 `feat/sub_agent`，开始时工作区干净；`test_approval.py` 1235 行、49 个顶层测试、5 个 helper、52 个 items（1 处 parametrize ×4）、44 个 async；`test_input_app.py` 1239 行、79 个顶层测试、9 个 helper、81 个 items（1 处 parametrize ×3）、34 个 async；阶段合计 133 items，全仓 2309 个 items。
- 修改文件：删除 2 个原综合测试文件；新增 `tests/tui/` 下 9 个 `test_approval_*.py` 与 7 个 `test_input_app_*.py`、`tests/helpers/` 下 2 个共享 helper 模块；更新本台账。无任何产品源码改动（`austere/` 下没有引用这两个文件）。
- 目标归属：approval 的 49 个测试按决策与审批模式、bash 前缀审批、选择屏、exit_plan_mode、user question、面板内容、安全审查、决策记录、tty 面板共 9 个文件；input_app 的 79 个测试按按键与 ESC、粘贴与附件、草稿与提交、执行区与 tick、turn 结束标记、中断与退出确认、后台唤醒共 7 个文件。全部留在 `tests/tui/`。
- 三处按“主要被测行为”而非原文件顺序的归属判断：`test_approval_decision_record_carries_safety_verdict` 归入 safety review 文件（断言决策记录里的审查结论，并消费 `_invocation_with_safety_review`）；`test_ctrl_c_during_turn_requests_stop_instead_of_interrupt` 与 `test_ctrl_d_during_turn_keeps_eof_semantics` 归入 interrupts 文件；`test_failed_paste_still_disarms_the_exit_confirmation` 断言退出确认被解除，归 interrupts 而非 paste。原文件 `background wake display surface` 分节 banner 未随迁，文件名已承载该语义。
- Helper 结果：14 个原顶层 helper 全部有唯一归属。`_frontend`、`_invocation`、`_TtyStdin` 进 `tests/helpers/tui_approval.py`，`_controller`、`_patch_clipboard`、`_bindings` 进 `tests/helpers/tui_input_app.py`；`_decision_bullet_triplet`、`_invocation_with_safety_review`、`_gated_clipboard`、`_tail_command_text`、`_run_one_tick`、`_turn_finished_event`、`_ctrl_c_event` 以及 `test_input_app.py` 自带的 `_TtyStdin` 副本随唯一消费文件移动。没有共享可变状态或测试模块互相导入。
- `_TtyStdin` 在两个原文件中本来就是两份逐字节相同的定义：approval 的那份跨 3 个新文件消费而进共享模块，input_app 的那份只有 1 个消费文件因而保持本地。保留既有重复，不跨 approval/input_app 去重，避免两个 helper 模块互相耦合。
- 等价性检查：128 个完整 decorated test definitions 与 14 个 helper definitions（合计 142 个定义）与迁移前源码逐字节一致；归一化模块前缀后的 133 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致。
- 收集条件：78 个 `@pytest.mark.asyncio`（approval 44、input_app 34）原样保留；2 处 parametrize（rollback scope ×4、退出确认按键 ×3）原样保留，展开后阶段仍为 133 items；本阶段没有新增 skip 或 xfail。
- 文件规模：最大新测试文件为 exec region 测试，共 292 行；16 个测试文件和 2 个 helper 文件全部低于 800 行。
- 独立验证：16 个新测试文件均单独收集和执行通过，单独运行合计 133 项。
- 联合验证：阶段文件 `133 passed`；`tests/tui` 目录 `576 passed, 3 skipped`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 在生成后只删除和排序从原 import 块继承的 195 处冗余 import，本阶段没有出现阶段 4 那种函数内 import 被 F811 误删的情况（两个原文件的函数内 import 与模块级导入无重名）。
- 测试基建观察（本阶段未改）：`tests/tui/conftest.py::pytest_collection_modifyitems` 的 Windows 控制台 skip 名单中 `test_ctrl_c_signals_interrupt_and_clears_line` 在当前测试中已不存在（对应测试早已改名为 `test_second_ctrl_c_signals_interrupt_and_restores_status_row`），按名匹配下属于无效条目。名单其余 16 个名字在拆分后仍全部位于 `tests/tui/` 下，conftest 依然作用于它们，收集期语义未变。该无效条目留给阶段 11/12 处理。
- 偏差：无。规划时未标注 `test_input_app.py` 的参数化，实施中确认为 1 处 ×3（退出确认按键），与 81 items 的基线一致，不影响任何归属。
- 遗留风险：本阶段在 macOS 上完成，`tests/tui/conftest.py` 的 Windows 控制台 skip 路径未在 Windows 上复验。`tests/tui/` 仍有 `test_prompt.py`（894 行）与 `test_renderer.py`（847 行）略高于 800 行阈值，是否拆分留待阶段 10 盘点剩余平铺文件时决定。
- 下一阶段：阶段 5，拆分 `tests/test_repl_v2_commands.py`（2132 行）等 REPL/command 大文件，迁入 `tests/app/`。

### 阶段 5：REPL/command 大文件模块化迁移

- 日期：2026-08-10。
- 状态：已完成。
- 范围：拆分 `tests/test_repl_v2_commands.py` 与 `tests/test_app_views.py`；未触碰 `tests/test_cli_v2.py`、`tests/test_agent_session.py` 或其他平铺测试，未改测试逻辑，未改任何 `conftest.py`。
- 执行基线：提交 `dd0d82d5`，分支 `feat/sub_agent`，开始时工作区干净；`test_repl_v2_commands.py` 2132 行、86 个顶层测试、31 个顶层 helper/fake、86 个 items；`test_app_views.py` 1308 行、41 个顶层测试、2 个顶层 helper、41 个 items；阶段合计 127 items，全仓 2309 个 items。
- 修改文件：删除 2 个原综合测试文件；新增 `tests/app/` 下 11 个 `test_repl_*.py` 与 6 个 `test_views_*.py`、`tests/integration/test_layer_boundaries.py`、`tests/helpers/` 下 2 个共享 helper 模块；修改 `doc/v2_current_structure.md` 1 处测试路径引用；更新本台账。`tests/app/`、`tests/helpers/`、`tests/integration/` 的 `__init__.py` 均已存在，无需新增。无任何产品源码改动。
- 目标归属：repl 的 86 个测试按 session 基础、`/attach` 参数解析、attachment 流转、`/compact` 分级、compact skip 路径、`/compact` 命令生命周期、`/checkpoints` 与 `/rollback`、stop、`/resume`、`/delete-run` 与 `/prune-runs`、后台唤醒竞态共 11 个文件；views 的 40 个测试按投影、runs/resume candidates、event-backed replay、语义 replay 合并、journal 富化、rollback draft 共 6 个文件。
- 一处跨目录归属判断：`test_tui_renderer_does_not_reach_into_runtime_or_history_objects` 不断言任何 view 行为，而是 grep `austere/tui/renderer.py` 源码守 app↔tui 分层契约，因此按“主要被测行为”迁入 `tests/integration/test_layer_boundaries.py`，而不是留在 `tests/app/`。同类的 `tests/test_runners_headless.py` 本阶段不动，是否并入同一文件留待阶段 10/11。原文件的两处分节 banner（`# ── /compact 分级(第一级工具结果淘汰)`、`# background wake race`）因所辖测试被拆散而未随迁，语义由文件名承载。
- Helper 结果：33 个原顶层 helper/fake 全部有唯一归属。14 个进入 `tests/helpers/` 的 2 个窄模块——`repl_commands.py` 收 `_runtime`、`_message_texts`、`CompactOnlyLLM`、`CaptureMessagesLLM`、`_install_compact_llm`、`_session`、`_handle_command`、`run_manual_compact_v2`、`StopReplUI`、`RecordingReplUI`、`PromptingReplUI`、`SinglePromptReplUI`、`SubmissionReplUI` 共 13 个，`app_views.py` 收 views 那份注册 bash 工具的 `_runtime`；其余 19 个场景型 fake/helper 随唯一消费文件移动。两个原文件各有一份同名但不同实现的 `_runtime`，因此分属两个 helper 模块，不做跨文件去重。没有共享可变状态，没有测试模块互相导入。
- 一处继承驱动的判断：`PromptingReplUI` 本身只被 attachment flow 文件的 3 个测试消费，但本地化到 stop 文件的 `StopPromptingReplUI` 继承它；为避免测试模块互相导入，`PromptingReplUI` 进共享模块。
- 等价性检查：127 个完整 decorated test definitions 与 33 个 helper definitions（合计 160 个定义）与迁移前源码逐字节一致，以 `(名称, 源码)` 多重集比较无差异；归一化模块前缀后的 127 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏或重复。
- 收集条件：两个原文件均无 parametrize、skip、xfail 或收集期平台条件。80 处 `@pytest.mark.asyncio` 原样保留，其中 `test_manual_compact_input_boundary_reports_state_changes` 本来就是被 asyncio marker 装饰的同步 `def`，保持原样未做“修正”。
- 文件规模：最大新测试文件为 replay events 测试，共 414 行；18 个测试文件和 2 个 helper 文件全部低于 800 行。
- 独立验证：18 个新测试文件均单独收集和执行通过，单独运行合计 127 项。
- 联合验证：阶段文件 `127 passed`；`tests/app`、`tests/integration`、`tests/helpers` 三目录合计 `283 passed`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 在生成后只删除和排序从原 import 块继承的 844 处冗余 import，本阶段没有出现阶段 4 那种函数内 import 被 F811 误删的情况——生成后重新抽取的 160 个定义指纹与基线完全一致，可直接证明这一点。
- 偏差：无归属或范围偏差。规划阶段把 `test_app_views.py` 纳入本阶段（台账阶段 5 行原文为“REPL/command 大文件”，next-stage 注记写的是 `test_repl_v2_commands.py`“等 REPL/command 大文件”），理由是它同为 app 命令面的超阈值文件（1308 行），且不属于阶段 6–9 的任何既定范围，若留到阶段 10 的“剩余平铺小测试”与其体量不符。
- 遗留风险：本阶段在 macOS 上完成，`test_parse_attach_path_arg_preserves_windows_backslashes` 的 Windows 语义未在 Windows 上复验，全仓 3 个既有 skip 未在其他平台验证。`tests/integration/test_layer_boundaries.py` 当前只有 1 个测试，`tests/test_runners_headless.py` 是否并入留待阶段 10/11。`tests/` 顶层仍有 `test_plan_mode.py`（1236 行）、`test_sdk_api.py`（1032 行）、`test_settings_file.py`（1012 行）、`test_rollback.py`（943 行）、`test_m5_persistence.py`（876 行）、`test_git_tools.py`（844 行）超过 800 行阈值，且都不在阶段 6–9 的既定范围内，需在阶段 10 盘点时明确处置。
- 下一阶段：阶段 6，拆分 provider adapter 大文件（`tests/test_provider_adapter_phase4.py` 1824 行等），迁入 `tests/core/llm/`。

### 阶段 6：provider adapter 测试模块化迁移

- 日期：2026-08-10。
- 状态：已完成。
- 范围：拆分四个 `tests/test_provider_adapter_phase*.py`；未触碰 `tests/test_llm_retry.py`、`tests/test_llm_router.py` 或其他平铺测试，未改测试逻辑，未改任何 `conftest.py`，未改产品源码。
- 执行基线：提交 `f5a5c402`，分支 `feat/sub_agent`，开始时工作区干净；phase0 530 行 13 测试 15 items（1 处 parametrize ×3）、phase1 583 行 17 测试 19 items（1 处 parametrize ×3）、phase2 165 行 4 测试、phase4 1824 行 61 测试；阶段合计 95 个顶层测试、16 个顶层 helper（共 111 个顶层定义）、99 items，全仓 2309 个 items。
- 范围决定：四个 phase 文件全收，而不是只拆超过 800 行阈值的 phase4。四个文件测的是同一批 adapter（chat_completions / anthropic / openai_responses），只拆 phase4 会让 anthropic 与 chat_completions 测试长期分居 `tests/core/llm/` 与 `tests/` 顶层两处；台账「目录规则」也要求迁移结束后不保留按历史阶段命名的平铺文件。
- 修改文件：删除 4 个原测试文件；新增 `tests/core/llm/` 下 15 个测试文件、`tests/core/orchestration/` 下 2 个、`tests/core/context/` 下 1 个，以及 `tests/helpers/` 下 2 个共享 helper 模块；更新本台账。目标目录的 `__init__.py` 均已存在，无需新增。
- 目标归属：`tests/core/llm/` 收 83 个测试（chat_completions 请求 / reasoning / 序列化器 3 个文件，openrouter 1 个，neutral message 投影 1 个，anthropic 序列化器 / stream / client / request / prompt cache 5 个，openai_responses 序列化器 / config / parser / stream 4 个，跨 provider capability 策略 1 个）；`tests/core/orchestration/` 收 11 个；`tests/core/context/` 收 1 个。
- 三处按「主要被测行为」而非原文件归属的判断：phase0/1/2/4 中 8 个断言 `LLMNode` 如何消费 adapter 输出（done message、tool call 聚合、usage/reasoning 保留、neutral context messages）的测试进 `tests/core/orchestration/test_llm_node_provider_contract.py`；phase0 中 3 个断言 `RunState.pending_tool_calls`、`ToolNode` 参数消费和 `NodeResult.message_metadata` 索引的测试与 provider 无关，进 `tests/core/orchestration/test_node_contracts.py`；phase2 的 `token_counter_counts_tool_result_content_once` 断言的是 `TiktokenCounter`，进 `tests/core/context/test_token_counter.py`。两个既有文件 `tests/core/orchestration/test_llm_node.py` 与 `test_tool_node.py` 保持零改动，便于逐字节比对。
- Helper 结果：16 个原顶层 helper 全部有唯一归属。8 个进入 `tests/helpers/` 的 2 个窄模块——`chat_completions_capture.py` 收 phase0 的 `_CaptureClient` / `_CaptureChat` / `_CaptureCompletions` / `_RawObject`（被 request 与 openrouter 两个文件消费），`anthropic_fakes.py` 收 phase1 的 `_FakeAnthropicClient` / `_FakeAnthropicMessages` / `_FakeAnthropicStream` / `_FakeAnthropicObject`（被 anthropic client 与 stream 两个文件消费）；其余 8 个随唯一消费文件移动。没有共享可变状态，没有测试模块互相导入。
- 一处同名冲突驱动的归属判断：phase0 与 phase2 各有一份同名但实现不同的 `_CaptureChat` / `_CaptureCompletions`。因此 phase2 的 `openai_adapter_serializes_neutral_messages_to_chat_request` 放进 `test_chat_completions_serializer.py`（携带 phase2 那份本地 capture 栈），而不是与 phase0 wire-shape 测试同处 `test_chat_completions_request.py`——否则同一文件会同时需要两份同名类。按阶段 4B/5 的先例保留这份重复，不跨 phase 去重。
- 等价性检查：95 个完整 decorated test definitions 与 16 个 helper definitions（合计 111 个定义）与迁移前源码逐字节一致，以 `(名称, 源码)` 多重集比较无差异；归一化模块前缀后的 99 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏或重复。
- 收集条件：19 处 `@pytest.mark.asyncio` 原样保留；2 处 parametrize（chat completion wire shape ×3、anthropic base_url `/v1` 后缀 ×3）原样保留，展开后阶段仍为 99 items；本阶段没有 skip、xfail 或收集期平台条件。
- 文件规模：最大新测试文件为 `tests/core/orchestration/test_llm_node_provider_contract.py`，共 430 行；18 个测试文件和 2 个 helper 文件全部低于 800 行。
- 独立验证：18 个新测试文件均单独收集和执行通过，单独运行合计 99 项。
- 联合验证：阶段文件 `99 passed`；`tests/core/llm`、两个 orchestration 文件与 `tests/core/context/test_token_counter.py` 合计 `100 passed`（多出的 1 项是既有的 `test_anthropic_runtime_reminders.py`）。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 在生成后自动修复 805 处问题，全部是删除各新文件从原 import 块继承的冗余 import 以及重排 import 顺序，没有出现阶段 4 那种函数内 import 被 F811 误删的情况——生成后重新抽取的 111 个定义指纹与基线完全一致，可直接证明这一点。
- 偏差：无归属或范围偏差。
- 遗留风险：本阶段在 macOS 上完成，全仓 3 个既有平台 skip 未在其他平台验证。`doc/provider_adapters_multimodal/plan.md` 是已完成迁移的历史记录，按批准保持原样不改写，其中引用的旧路径映射如下：`tests/test_provider_adapter_phase0_contracts.py` → `tests/core/llm/test_chat_completions_request.py` / `test_chat_completions_serializer.py` / `test_openrouter.py` / `test_messages.py` 与 `tests/core/orchestration/test_llm_node_provider_contract.py` / `test_node_contracts.py`；`tests/test_provider_adapter_phase1.py` → `tests/core/llm/test_anthropic_*.py` 五个文件与 `test_chat_completions_serializer.py` / `test_messages.py`；`tests/test_provider_adapter_phase2.py` → `tests/core/llm/test_chat_completions_serializer.py`、`tests/core/orchestration/test_llm_node_provider_contract.py`、`tests/core/context/test_token_counter.py`；`tests/test_provider_adapter_phase4.py` → `tests/core/llm/` 下 chat_completions / anthropic / openai_responses / capability 共 11 个文件与 `tests/core/orchestration/test_llm_node_provider_contract.py`；该文档第 593 行的定向验证命令应改读 `uv run pytest tests/core/llm`。`tests/core/context/test_token_counter.py` 当前只有 1 个测试，阶段 8 会把 `tests/test_m3_context.py` 的 8 个 TokenCounter 测试追加进同一文件。`tests/` 顶层仍有 `tests/test_llm_retry.py`（10 测试）与 `tests/test_llm_router.py`（5 测试）两个 core/llm 归属明确的小文件，按阶段划分留给阶段 10。
- 下一阶段：阶段 7，拆分 `tests/test_sqlite_run_store.py`（1574 行、43 测试）与 `tests/test_m5_persistence.py`（876 行、31 测试），迁入 `tests/core/persistence/`。

### 阶段 7：SQLite / persistence 测试模块化迁移

- 日期：2026-08-10。
- 状态：已完成。
- 范围：拆分 `tests/test_sqlite_run_store.py` 与 `tests/test_m5_persistence.py`；未触碰 `tests/test_persistence_import_hygiene.py`、`tests/test_plan_file_store.py` 或其他平铺测试，未改测试逻辑，未改任何 `conftest.py`，未改产品源码。
- 执行基线：提交 `6d77e660`，分支 `feat/sub_agent`，开始时工作区干净；`test_sqlite_run_store.py` 1574 行、43 个顶层测试、2 个 helper；`test_m5_persistence.py` 876 行、31 个顶层测试、3 个 helper；阶段合计 74 个顶层测试、5 个 helper（共 79 个顶层定义）、74 items，全仓 2309 个 items。
- 修改文件：删除 2 个原测试文件；新增 `tests/core/persistence/` 下 11 个测试文件、`tests/app/` 下 1 个、`tests/core/orchestration/` 下 1 个，以及 `tests/helpers/` 下 2 个共享 helper 模块；修改 `doc/v2_current_structure.md` 1 处测试路径引用；更新本台账。目标目录的 `__init__.py` 均已存在，无需新增。
- 目标归属：`tests/core/persistence/` 收 67 个测试——m5 侧按 snapshot codec（11）、snapshot 事件（8）、snapshot schema 拒绝（3）、file run store（6）分 4 个文件；sqlite 侧按 store 基础（10）、事件（6）、checkpoint（7）、artifact（5）、schema 版本拒绝（6）、tool invocation journal（3）、runtime instructions（2）分 7 个文件。
- 两处按「主要被测行为」而非原文件归属的判断：`test_sqlite_run_store.py` 里 4 个驱动 `AgentRuntimeV2` 的测试（增量 checkpoint 不走全量 snapshot、autosave 轻量化 step inputs、注入 store + latest workspace 匹配、latest 跳过不支持的 schema）断言的是 runtime 的持久化装配而非 store 本身，按阶段 2 先例迁入 `tests/app/test_runtime_sqlite_store.py`；`test_m5_persistence.py` 里 3 个 async 测试断言 `GraphEngine` 的节点边界恢复、完成不重跑和失败节点重试，迁入 `tests/core/orchestration/test_engine_checkpoint.py`。既有的 `tests/app/test_runtime_persistence.py` 保持零改动。
- Helper 结果：5 个原顶层 helper 全部有唯一归属。3 个进入 `tests/helpers/` 的 2 个窄模块——`persistence_snapshot.py` 收 m5 的 `_make_run`（12 个消费者，跨 4 个文件），`sqlite_run_store.py` 收 sqlite 的 `_make_run`（29 个消费者，跨 7 个文件）与 `_encoded_user_message`（3 个消费者，跨 2 个文件）；`TextNode` 与 `FailOnceNode` 随唯一消费文件进 `test_engine_checkpoint.py`。没有共享可变状态，没有测试模块互相导入。
- 两个原文件各有一份同名但不同实现的 `_make_run`（sqlite 版带 `run_id` 参数并构造 SQLite 侧夹具），因此按阶段 5 两份 `_runtime` 的先例分属两个 helper 模块，不跨文件去重；没有任何新文件同时需要两份。
- 等价性检查：74 个完整 decorated test definitions 与 5 个 helper definitions（合计 79 个定义）与迁移前源码逐字节一致，以 `(名称, 源码)` 多重集比较无差异；归一化模块前缀后的 74 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏或重复。
- 收集条件：3 处 `@pytest.mark.asyncio`（全部在 `test_engine_checkpoint.py`）原样保留；两个原文件均无 parametrize、skip、xfail 或收集期平台条件。
- 文件规模：最大新测试文件为 `tests/core/persistence/test_sqlite_schema_versions.py`，共 295 行；13 个测试文件和 2 个 helper 文件全部低于 800 行。
- 独立验证：13 个新测试文件均单独收集和执行通过，单独运行合计 74 项。
- 联合验证：阶段文件 `74 passed`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 在生成后自动修复 542 处问题，全部是删除各新文件从原 import 块继承的冗余 import 以及重排 import 顺序；生成后重新抽取的 79 个定义指纹与基线完全一致，没有出现阶段 4 那种函数内 import 被 F811 误删的情况。
- 产品源码改动：无。`doc/v2_current_structure.md` 的 `tests/` 树中指向被删除文件的 `test_sqlite_run_store.py` 一行改为 `core/persistence/test_*.py`，无行为变化；整棵 `tests/` 树已因阶段 1–7 累积失真（未列出 `core/`、`app/`、`helpers/`、`integration/` 等目录），全面刷新留给阶段 12。
- 偏差：无归属或范围偏差。
- 遗留风险：本阶段在 macOS 上完成，全仓 3 个既有平台 skip 未在其他平台验证。`tests/` 顶层仍有 `tests/test_persistence_import_hygiene.py`（1 测试）与 `tests/test_plan_file_store.py`（7 测试）两个 persistence 归属明确的小文件，按阶段划分留给阶段 10。
- 下一阶段：阶段 8，拆分 `tests/test_m3_context.py`（1426 行、51 测试）与 `tests/test_context_eviction.py`（626 行、33 测试），迁入 `tests/core/context/`。

### 阶段 8：context 测试模块化迁移

- 日期：2026-08-10。
- 状态：已完成。
- 范围：拆分 `tests/test_m3_context.py` 与 `tests/test_context_eviction.py`；未触碰 `tests/test_history_metadata.py`、`tests/test_m1_orchestration_context.py` 或其他平铺测试，未改测试逻辑，未改任何 `conftest.py`，未改产品源码。
- 执行基线：提交 `b174c3e9`，分支 `feat/sub_agent`，开始时工作区干净；`test_m3_context.py` 1426 行、51 个顶层测试、8 个 helper；`test_context_eviction.py` 626 行、33 个顶层测试、9 个 helper/常量；阶段合计 84 个顶层测试、17 个 helper/常量（共 101 个顶层定义）、84 items，全仓 2309 个 items。
- 修改文件：删除 2 个原测试文件；新增 `tests/core/context/` 下 9 个测试文件、`tests/core/orchestration/` 下 3 个，以及 `tests/helpers/` 下 2 个共享 helper 模块；改写阶段 6 建的 `tests/core/context/test_token_counter.py`（追加 8 个测试）；更新本台账。
- 目标归属：`tests/core/context/` 收 64 个测试——m3 侧按 HistoryStore summary（7）、TokenCounter（8，追加进阶段 6 已建文件）、FullHistoryBuilder（1）、AdaptiveHistoryBuilder 图片预算（5）/ 基础投影（4）/ reasoning 保留（9）分 6 个文件；eviction 侧按合格性与 stub 与 record 编解码（8）、apply（6）、propose 与尾部豁免（8）、builder 集成（8）分 4 个文件。`tests/core/orchestration/` 收 20 个。
- 三处按「主要被测行为」而非原文件分节归属的判断：m3 的 8 个 SummarizeNode 测试断言的是节点自身的 summary 契约与重试语义，进 `tests/core/orchestration/test_summarize_node.py`；m3 的 9 个测试用 `build_react_graph` + `GraphEngine` 驱动整图（引擎持久化 summary、ReAct compact 路由、gate 压缩），主要被测行为在编排路由而非 context 投影，进 `tests/core/orchestration/test_compact_route.py`；eviction 的 3 个 gate→engine 端到端测试同理进 `tests/core/orchestration/test_eviction_route.py`。
- 一处按行为而非 banner 的归属判断：`test_builder_flat_transcript_uses_evicted_view_without_proposing` 位于原文件 `# ── gate → engine 端到端 ──` banner 之下，但它直接构造 `AdaptiveHistoryBuilder` 断言 flat 模式只应用不试算，消费的是 `CharCounter` / `_two_turn_store` 而非 `_react_graph` / `RecordingLLM`，因此归入 `tests/core/context/test_eviction_builder.py`。
- Helper 结果：17 个原顶层 helper/常量全部有唯一归属。10 个进入 `tests/helpers/` 的 2 个窄模块——`context_adaptive_builder.py` 收 `_tool_call`、`_tool_observation`（各 7 个消费者）与 `_adaptive_window`（8 个消费者），三者都跨 images 与 reasoning 两个文件；`context_eviction.py` 收 `_observation`（25 个消费者）、`_store_with`（15）、`BIG_TEXT`（27）、`SMALL_TEXT`（3）、`FILLER_TEXT`（3，含其行尾中文注释）、`CharCounter`（8）、`_two_turn_store`（6），全部跨 2 个及以上目标文件。其余 7 个随唯一消费文件移动：`_image_message` / `_image_turn` / `_user_image_flags` 进 images 文件，`_adaptive_messages` 进 reasoning 文件，`SummaryLLM` 进 `test_summarize_node.py`，`RecordingLLM` / `_react_graph` 进 `test_eviction_route.py`。没有共享可变状态，没有测试模块互相导入。
- 分节 banner：整节测试落入同一新文件的 banner 随迁；被拆散的 banner 不随迁，语义由文件名承载（阶段 4/5 先例）。
- 等价性检查：84 个完整 decorated test definitions 与 17 个 helper/常量 definitions（合计 101 个定义）与迁移前源码逐字节一致，以 `(名称, 源码)` 多重集比较无差异；阶段 6 迁入 `test_token_counter.py` 的 `test_phase2_token_counter_counts_tool_result_content_once` 与阶段 6 落盘时逐字节一致，本阶段只在其后追加定义。归一化模块前缀后的 84 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏或重复。
- 收集条件：44 处 `@pytest.mark.asyncio`（m3 38、eviction 6）原样保留；两个原文件均无 parametrize、skip、xfail 或收集期平台条件。
- 文件规模：最大新测试文件为 `tests/core/orchestration/test_compact_route.py`，共 538 行；13 个测试文件（含追加后的 `test_token_counter.py`）和 2 个 helper 文件全部低于 800 行。
- 独立验证：13 个新/改写测试文件均单独收集和执行通过，单独运行合计 85 项（84 个阶段项 + `test_token_counter.py` 里阶段 6 迁入的 1 项）。
- 联合验证：阶段文件 `85 passed`（同上）。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过。
- 已处理问题：Ruff 自动修复 391 处冗余 import 与排序后，`tests/core/context/test_token_counter.py` 残留 1 个 F811——阶段 6 迁入的定义来自 phase2（`from austere.core.context.token_counter import TiktokenCounter`），本阶段追加的 m3 定义来自 `from austere.core.context import TiktokenCounter`，两条 import 绑定同一个 re-export 类，合并 header 后重复。Ruff 未自动修复（该 F811 的修复不安全）。只删除了重复的模块级 `from austere.core.context import TiktokenCounter` 一行，保留同时提供 `IMAGE_CONTEXT_TOKEN_CAP` 的那条；没有加 lint suppression，随后 101 个定义指纹仍与基线完全一致。
- 偏差：无归属或范围偏差。
- 遗留风险：本阶段在 macOS 上完成，全仓 3 个既有平台 skip 未在其他平台验证。`tests/` 顶层仍有 `tests/test_history_metadata.py`（14 测试）与 `tests/test_m1_orchestration_context.py`（2 测试）两个 context / orchestration 归属明确的小文件，按阶段划分留给阶段 10；`tests/core/context/test_full_history_builder.py` 当前只有 1 个测试，是否与其他 builder 文件合并留待阶段 11 决定。
- 下一阶段：阶段 9，拆分 `tests/test_bash_server.py`（1373 行）与 `tests/test_shell_sandbox.py`（1369 行），迁入 `tests/core/tools/`；计划必须显式验收两个文件里的平台条件分支保持不变。

### 阶段 9：bash server 与 sandbox 测试模块化迁移

- 日期：2026-08-10。
- 状态：已完成。
- 范围：拆分 `tests/test_bash_server.py` 与 `tests/test_shell_sandbox.py`；未触碰 `tests/test_shell_server.py`、`tests/test_bash_approval_prefixes.py`、`tests/test_command_risk.py` 或其他平铺测试，未改测试逻辑，未新增或修改任何 `conftest.py`，未新建测试子目录，未改产品源码。
- 执行基线：提交 `e1914459`，分支 `feat/sub_agent`，开始时工作区干净；`test_bash_server.py` 1373 行、64 个顶层测试、6 个 helper、1 个 autouse fixture、78 items；`test_shell_sandbox.py` 1369 行、73 个顶层测试、13 个 helper/常量、1 个 autouse fixture、74 items；阶段合计 137 个顶层测试、19 个 helper/常量、2 个 fixture（共 158 个顶层定义）、152 items，全仓 2309 个 items。
- 修改文件：删除 2 个原测试文件；新增 `tests/core/tools/` 下 7 个 `test_bash_*.py` 与 8 个 `test_sandbox_*.py`，以及 `tests/helpers/` 下 2 个共享 helper 模块；更新本台账。
- 目标归属：bash 侧按 env 装配（9）、命令安全（8）、进程与流式执行（10）、后台任务（12）、`bash_output` 等待与取消（8）、输出解码与回车归一（10）、sandbox denial（7）分 7 个文件；sandbox 侧按 Seatbelt profile（5）、bwrap argv（4）、backend 选择与 probe（3）、facade 装配（10）、真实沙箱执行（10）、git metadata 只读覆盖（12）、symlink `.git` 守卫（7）、extra writable roots（22）分 8 个文件。
- Autouse fixture 处理（本阶段与阶段 1–8 的关键差异）：两个原文件各带一个**同名但实现不同**的 module-level autouse fixture `reset_bash_server_state`——bash 版 teardown 清空 `background.set_task_exit_listener(None)`，sandbox 版 teardown 重新 `bash_server.configure(...)`。批准的处理方式是平铺 + 每个新文件逐字节复制：bash 侧 7 份、sandbox 侧 8 份，共 15 份，每份与原定义逐字节一致。理由：（1）放进 `tests/core/tools/conftest.py` 会让该目录 15 个既有工具测试也被 autouse 影响，改变既有隔离语义；（2）新建 `tests/core/tools/shell/`、`sandbox/` 子目录并各配 conftest 虽可零重复，但会新增目录层级，且目录级 autouse 会限制阶段 10 的 `test_shell_server.py` / `test_bash_approval_prefixes.py` / `test_command_risk.py` 落位；（3）抽进 `tests/helpers/` 后 import 不可行——被 import 的 fixture 名在模块体内未被使用，Ruff 的 F401 会直接删掉它并静默失去隔离；（4）仓库现有惯例本就是每个 shell 测试模块自带一份 reset fixture（`test_shell_server.py` 另有自己的 `reset_shell_server_state`）。生成器以「每个新测试文件的 fixture 数 == 1」做硬断言，落盘后复核 15 个文件各 1 份。
- Helper 结果：19 个原顶层 helper/常量全部有唯一归属。10 个进入 `tests/helpers/` 的 2 个窄模块——`bash_server.py` 收 `_run_context_token`（5 消费者，跨 background 与 wait）、`_start_background_task_as`（3，跨两文件）、`_background_task_id`（9，跨 wait 与 decoding）；`shell_sandbox.py` 收 `_FakeBackend`（3）、`_RecordingBackend`（11，跨 4 个文件）、`_BACKEND`、`requires_sandbox`（17，跨 4 个文件）、`_text`（6，跨 4 个文件）、`_SymlinkBlindBackend`（4，跨两文件）、`_symlinked_git_workspace`（6，跨两文件）。其余 9 个随唯一消费文件移动：`_canceled_context_token`、`_ExitAfterReadProc`、`_PassthroughBackend`、`_CompletedFakeProc`、`requires_git`、`_make_repo`、`_commit_count`、`_SymlinkProtectingBackend`、`_non_scratch_host_dir`。没有共享可变状态，没有测试模块互相导入。
- 一处继承方向与阶段 5 相反的判断：`_SymlinkProtectingBackend` 只有 1 个消费者因而本地化，它继承共享模块里的 `_RecordingBackend`——本地类 import 共享基类不构成测试模块互相导入，因此不需要像阶段 5 的 `PromptingReplUI` 那样上提。
- 等价性检查：137 个完整 decorated test definitions 与 19 个 helper/常量 definitions（合计 156 个唯一定义）与迁移前源码逐字节一致，以 `(名称, 源码)` 多重集比较无差异；两个 fixture 按源码文本区分（不按同名合并），bash 版恰好出现 7 次、sandbox 版恰好出现 8 次，与目标文件数一致。归一化模块前缀后的 152 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏或重复。
- 平台条件核对（台账在阶段 8 记录里要求的显式验收项）：迁移后逐条重新统计，与基线完全一致——`skipif(sys.platform == "win32")` 共 31 个，按 reason 文案分别是 `POSIX bash background test` ×22、`POSIX bash test` ×4、`preexec_fn not supported on Windows` ×3、`workspace root detection differs on Windows` ×1、`POSIX bash foreground test` ×1（reason 字符串逐字节保留）；另有 `sys.platform != "darwin"` ×1、`POSIX /etc path semantics` ×1、`os.path.realpath("/etc") == "/etc"` ×1；`@requires_sandbox` ×17、`@requires_git` ×5；3 处 parametrize（`sandbox` ×6、`stderr` ×10、`missing` ×2）与 1 处 `@pytest.mark.asyncio` 原样保留。
- 一处收集期求值时机的变化：`_BACKEND = select_backend()` 与由它派生的 `requires_sandbox` 原本在 `test_shell_sandbox.py` 导入时求值一次，迁入 `tests/helpers/shell_sandbox.py` 后改为首个消费模块导入该 helper 时求值一次。`select_backend()` 是纯主机探测，取值与 skip 判定不变；`requires_git`（`__import__("shutil").which("git")`）本地化到 git metadata 文件，求值时机不变。
- 文件规模：最大新测试文件为 `tests/core/tools/test_sandbox_extra_writable_roots.py`，共 411 行；15 个测试文件和 2 个 helper 文件全部低于 800 行。
- 独立验证：15 个新测试文件均单独收集和执行通过，单独运行合计 152 项。
- 联合验证：阶段文件 `152 passed`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 在生成后自动修复 274 处问题，全部是删除各新文件从原 import 块继承的冗余 import 以及重排 import 顺序；15 份 fixture 是文件内定义而非 import，不在 F401 作用范围内，落盘后复核每个文件仍恰好 1 份，且 156 个唯一定义指纹与基线完全一致。
- 偏差：无归属或范围偏差。
- 遗留风险：本阶段在 macOS（有 Seatbelt backend）上完成，152 项全部实际执行、0 skip；因此 31 个 `win32` skip 分支、`sys.platform != "darwin"` 分支、无 backend 主机的 `requires_sandbox` skip 路径和无 git 主机的 `requires_git` skip 路径均未在对应平台复验，全仓 3 个既有 skip 同样未在其他平台验证。`tests/` 顶层仍有 `tests/test_shell_server.py`（337 行、17 测试，自带 `reset_shell_server_state` autouse fixture）、`tests/test_bash_approval_prefixes.py`（225 行）、`tests/test_command_risk.py`（312 行）三个 shell/tools 归属明确的小文件，均在 800 行阈值以下，留给阶段 10；本阶段刻意没有为它们建立目录级 conftest，落位不受限。
- 下一阶段：阶段 10，盘点并迁移 `tests/` 顶层剩余的平铺小测试，使顶层不再保留模块归属明确的测试；盘点时需一并明确 `tests/test_plan_mode.py`（1236 行）、`test_sdk_api.py`（1032 行）、`test_settings_file.py`（1012 行）、`test_rollback.py`（943 行）、`test_git_tools.py`（844 行）这些超阈值文件的处置。

### 阶段 10A：filesystem 工具测试归位

- 日期：2026-08-10。
- 状态：已完成。
- 范围：只把 6 个 `tests/test_filesystem_*.py` 平移进 `tests/core/tools/`；未触碰任何其他平铺测试，未改一行测试逻辑，未新增或修改任何 `conftest.py`，未新增 `tests/helpers/` 模块，未改产品源码。
- 执行基线：提交 `68584265`，分支 `feat/sub_agent`，开始时工作区干净；6 个文件合计 1667 行（paths 269 / provider 109 / reads 115 / search 655 / server 34 / writes 485）、109 items（19/7/8/43/2/30），全仓 2309 个 items。
- 阶段 10 盘点结果（写入本记录以免后续子阶段重复分析）：`tests/` 顶层 39 个平铺测试文件、831 items；其中只有 5 个文件超过 800 行阈值。分解为 10A–10F 的原因见「总体阶段」节。
- 修改文件：6 个测试文件 `git mv` 到 `tests/core/tools/`（文件名不变）；修改 `doc/v2_current_structure.md` 1 处测试路径引用；更新本台账。目标目录的 `__init__.py` 已存在，无需新增。
- 目标归属：6 个文件的被测符号全部在 `austere/core/tools/implementations/filesystem/`（`paths` / `provider` / `reads` / `search` / `state` / `toolset` / `writes` / `replace` / `common`），与 `tests/core/tools/` 已有的 29 个 bash / sandbox / executor / policy 等工具测试同属一个边界，因此整文件平移即可，没有任何跨目录归属判断。
- 纯平移而非拆分的依据：最大文件 `test_filesystem_search.py` 655 行，6 个文件全部低于 800 行审查阈值。
- Helper 结果：不新增共享 helper。6 个文件各自的 fixture 都是模块级本地定义（`_use_host_workspace` ×4、`_use_windows_path_semantics`、参数化 `search_tool`），随文件移动；6 个文件互不导入、也未被其他测试模块导入，且都不引用 `tests.llm_helpers`，因此不受阶段 11 共享 helper 整理的影响。
- 文件名保持不变，包括名不副实的 `test_filesystem_server.py`（实际测 `toolset` facade）。重命名不是阶段 10 的完成条件，留给阶段 12 的命名收尾，以换取本子阶段最纯的等价性证明。
- 等价性检查：6 个文件搬移前后的 `sha256` 逐个一致（内容逐字节相同，比阶段 1–9 的逐定义指纹更强，因此本子阶段不再单独抽取定义指纹）；`git status` 显示 6 个 100% 相似度的 rename、0 insertions 0 deletions。归一化模块前缀（`tests/core/tools/test_filesystem_*.py` ↔ `tests/test_filesystem_*.py`）后，109 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏、无多余、无重复。
- 收集条件：2 处 `@pytest.mark.asyncio`（均在 `test_filesystem_provider.py`）与 1 处参数化 fixture（`search_tool`，`ids=["rg","grep"]`，3 个测试各展开 2 例 + 1 例 = 7 items）原样保留；本子阶段没有 `parametrize` 装饰器、skip、xfail 或收集期平台条件。
- 测试隔离语义：`tests/core/tools/` 没有目录级 `conftest.py`（阶段 9 刻意未建），6 个文件移动前后都只继承根 `tests/conftest.py` 的 `isolate_home` autouse 与 `create_symlink` fixture，隔离语义未变。
- 文件规模：6 个文件规模未变，最大 655 行，全部低于 800 行。
- 独立验证：6 个文件在新路径下均单独收集和执行通过，单独运行合计 109 项（19/7/8/43/2/30）。
- 联合验证：阶段文件 `109 passed`；`tests/core/tools` 目录 `373 passed`（109 个迁入项 + 既有 264 项），确认没有污染该目录既有 29 个测试文件。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；本子阶段没有任何 import 改动，Ruff 无自动修复。
- 偏差：无归属或范围偏差。计划中把 `tests/core/tools/` 既有测试文件数写作 27，落盘复核为 29，仅为计划文本的计数误差，不影响归属或验证。
- 遗留风险：本子阶段在 macOS 上完成，`test_filesystem_paths.py` 的 `_use_windows_path_semantics` fixture 所模拟的 Windows 路径语义仍是模拟而非真机验证，全仓 3 个既有平台 skip 未在其他平台验证。`tests/` 顶层仍有 33 个平铺测试文件、722 items，由 10B–10F 处理。
- 下一阶段：阶段 10B，把 `tests/test_shell_server.py`（17）、`test_bash_approval_prefixes.py`（15）、`test_command_risk.py`（65，5 个 `TestXxx` 类）、`test_git_metadata.py`（8）平移进 `tests/core/tools/`，并把 `test_git_tools.py`（64 items、844 行、9 个 `TestXxx` 类）按测试类拆为 git 命令 / 注册 / risk resolver 三个文件；合计 169 items。计划必须显式处理类内测试的 node ID 形态（`文件::类::方法`），并验收 `test_shell_server.py` 自带的 `reset_shell_server_state` autouse fixture 语义不变。

### 阶段 10B：shell / git 工具测试归位

- 日期：2026-08-10。
- 状态：已完成。
- 范围：把 `tests/test_shell_server.py`、`test_bash_approval_prefixes.py`、`test_command_risk.py`、`test_git_metadata.py` 平移进 `tests/core/tools/`，并拆分 `tests/test_git_tools.py`；未触碰其他平铺测试，未新增或修改任何 `conftest.py`，未改产品源码。因暴露出一个预存的测试顺序依赖缺陷，额外修改了 `tests/integration/test_layer_boundaries.py` 的路径解析（见「已处理问题」）。
- 执行基线：提交 `12d81c24`，分支 `feat/sub_agent`，开始时工作区干净；`test_shell_server.py` 337 行 17 items（1 个 autouse fixture `reset_shell_server_state`）、`test_bash_approval_prefixes.py` 225 行 15 items（2 个 helper）、`test_command_risk.py` 312 行 65 items（5 个 `TestXxx` 类，无模块级 helper）、`test_git_metadata.py` 101 行 8 items（无 helper）、`test_git_tools.py` 844 行 64 items（9 个 `TestXxx` 类 + 3 个模块级 async 测试 + 4 helper + 2 fixture，共 18 个顶层定义）；阶段合计 169 items，全仓 2309 个 items。
- 修改文件：4 个测试文件 `git mv` 到 `tests/core/tools/`（文件名不变）；删除 `tests/test_git_tools.py`，新增 `tests/core/tools/test_git_commands.py`（596 行）、`tests/core/tools/test_git_provider.py`（235 行）与 `tests/helpers/git_tools.py`（23 行）；修改 `tests/integration/test_layer_boundaries.py`；修改 `doc/v2_current_structure.md` 1 处测试路径引用；更新本台账。目标目录的 `__init__.py` 均已存在。
- 目标归属：4 个平移文件的被测符号在 `austere/core/tools/implementations/shell/`（`shell_server` / `bash_prefix_approval` / `command_risk`）与 `git/metadata.py`，与阶段 9 迁入同目录的 15 个 bash / sandbox 测试同属一个边界，整文件平移即可。`test_git_tools.py` 按被测源码模块拆开：6 个命令类（`TestFindGitRoot` / `TestGitStatus` / `TestGitLog` / `TestGitDiff` / `TestGitShow` / `TestGitRefs`，49 items）对应 `git/commands.py` 进 `test_git_commands.py`；`TestRegistration`、`TestOutOfScopeRiskResolver`、`TestConfinedRiskResolver` 与 3 个 `test_first_party_git_*` async 测试（15 items）对应 `git/provider.py` 与 `assembly/first_party.py`，进 `test_git_provider.py`。
- 拆为 2 个文件而非计划草案的 3 个：原文件 797–800 行有一段说明性注释，把两个 `test_first_party_git_*_outside_workspace` 显式指向 `TestOutOfScopeRiskResolver`（"The approval gate lives in resolve_out_of_scope_risk … see TestOutOfScopeRiskResolver"）。把注册与 risk resolver 分成两个文件会让这段注释变成跨文件失效指针；而 `TestRegistration` 断言的 `resolve_risk.__func__ is GitToolset.resolve_out_of_scope_risk` 与两个 resolver 类本来就测同一个 `provider.py`。合成一个 `test_git_provider.py` 后注释指向仍在同文件内，且 235 行远低于 800 行阈值。该注释逐字节随迁。
- Helper 结果：原文件 6 个 helper/fixture 中 5 个有唯一归属。`_init_repo`（commands 侧经 `repo` fixture 消费、provider 侧被 `TestConfinedRiskResolver` 与 3 个 async 测试消费）与它调用的 `_make_commit`（commands 13 处、provider 1 处）跨两个目标文件，进新建的 `tests/helpers/git_tools.py`；`_write_marker_command`（仅 commands 3 处，连同它专用的 `shlex` / `sys` import）与 `repo` / `populated_repo` 两个 fixture 随 `test_git_commands.py` 本地化。4 个平移文件的 helper（`reset_shell_server_state` autouse fixture、`_approval_policy`、`_provider`）随文件移动。没有共享可变状态，没有测试模块互相导入。
- 分节 banner：沿用阶段 4/5/8 先例。`# ── _find_git_root ──`、`# ── git_status ──`、`# ── git_log ──`、`# ── git_diff ──`、`# ── git_show ──`、`# ── git_refs ──` 各只辖一个类，六个全部随迁进 commands 文件；`# ── Registration ──` 只辖 `TestRegistration`，随迁进 provider 文件；`# ── Fixtures ──` 所辖定义被拆到 helper 模块与 commands 文件两处，未随迁。
- 等价性检查：4 个平移文件的 `sha256` 与基线逐个一致，`git status` 显示 4 个 100% 相似度 rename。拆分侧用 AST 抽取完整 decorated 定义（含 decorator 起始行到函数末行），新 3 个文件的 17 个顶层定义与基线 18 个以 `(名称, 源码)` 多重集比较，恰好只差被删除的 `_write_and_add` 一项，其余 17 个逐字节一致；Ruff 自动修复后重跑该比对，结果不变，证明没有出现阶段 4 那种函数内 import 被 F811 误删的情况。node ID 侧把两个新 git 文件归一化回 `tests/test_git_tools.py`、4 个平移文件归一化回顶层路径后，169 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏、无多余、无重复。
- 类内测试的 node ID 形态（台账在阶段 10A 记录里要求的显式验收项）：`test_command_risk.py` 的 5 个类与 `test_git_tools.py` 的 9 个类，其 node ID 是 `文件::类::方法`；归一化只替换文件路径段，类名与方法名逐字未变，因此 65 项与 64 项在 `Counter` 比较中全部匹配。
- 收集条件：7 处 `@pytest.mark.asyncio`（bash_approval 4、git provider 3）、1 处 `@pytest.mark.parametrize`（bash_approval `command` ×3）、1 处 `@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")`（`TestOutOfScopeRiskResolver::test_symlink_escape_escalates`，reason 字符串逐字节保留）原样保留；本阶段没有新增 skip 或 xfail。
- 测试隔离语义：`tests/core/tools/` 仍无目录级 `conftest.py`，5 个文件移动前后都只继承根 `tests/conftest.py`。`test_shell_server.py` 自带的 `reset_shell_server_state` autouse fixture 作用域仍是模块级，不会外溢到目录内其他 40 个文件。
- 文件规模：最大新测试文件为 `test_git_commands.py`，596 行（原 844 行）；全部新文件与平移文件均低于 800 行。
- 独立验证：6 个文件均单独收集和执行通过，单独运行合计 169 项（17 / 15 / 65 / 8 / 49 / 15）。
- 联合验证：阶段文件 `169 passed`；`tests/core/tools` 目录 `542 passed`（41 个测试文件）。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 只在 `test_git_provider.py` 修复了 1 处 import 排序，没有删除任何 import。
- 已处理问题（预存的测试顺序依赖缺陷）：首次全套运行出现 `tests/integration/test_layer_boundaries.py::test_tui_renderer_does_not_reach_into_runtime_or_history_objects` 失败。根因是两个各自独立的既有问题叠加——（1）该测试用 cwd 相对路径 `Path("austere/tui/renderer.py")` 读源码，是全仓唯一一个依赖进程 cwd 的测试；（2）git 命令测试中有 6 个（`test_outside_repo_raises`、`test_not_a_repo_returns_error`、4 个 `test_no_repo_error`）`os.chdir` 进临时目录后，`finally` 只 chdir 回 `tmp_path` 而从不恢复进程原始 cwd（它们没消费会恢复 cwd 的 `repo` fixture）。迁移前 `tests/test_git_tools.py` 在收集顺序上排在 `tests/integration/` 之后，泄漏碰不到它；迁入 `tests/core/tools/` 后排到了前面。已在提交 `12d81c24`（本阶段之前）的临时 worktree 上按同样文件顺序复现同一处失败（`1 failed, 64 passed`），确认缺陷与本阶段的改动无关，临时 worktree 已删除。按批准只修消费端：`test_layer_boundaries.py` 改为从 `__file__` 推导 `REPO_ROOT` 再拼路径，断言内容与 forbidden 列表完全未变，且对 10C–10F 后续改变收集顺序免疫。6 处 cwd 泄漏本身未修，记入遗留风险。
- 偏差：两处，均已批准。（1）`test_git_tools.py` 拆为 2 个文件而非阶段 10 计划草案里的 3 个，理由见上。（2）`_write_and_add`（原 38–41 行）经全仓检索确认零消费者，是原文件里的死代码，按批准在本阶段删除而非随文件搬迁——这是 10B 唯一一处不属于纯重新归属的测试侧改动；删除后 `Path` / `subprocess` 仍被其他定义需要，import 不受影响，Ruff 也不会报未使用的模块级函数。
- 旧路径映射（`doc/reduce_approval/` 下两份已完成工作的历史记录按阶段 6 对 `doc/provider_adapters_multimodal/plan.md` 的先例保持原样不改写）：`phase1_git_tools.md` 引用的 `tests/test_git_tools.py` → `tests/core/tools/test_git_commands.py` 与 `test_git_provider.py`（其第 555 行的定向命令应改读 `uv run pytest tests/core/tools/test_git_commands.py tests/core/tools/test_git_provider.py`）；`phase2_prefix_dynamic_risk.md` 引用的 `tests/test_command_risk.py` → `tests/core/tools/test_command_risk.py`（其第 560 行的定向命令路径同步前移），其中引用的 `tests/test_m0.py` 将在阶段 10D 处理。
- 遗留风险：本阶段在 macOS 上完成，`test_symlink_escape_escalates` 的 `os.name == "nt"` skip 分支未在 Windows 上复验，全仓 3 个既有平台 skip 未在其他平台验证。git 命令测试中 6 处不恢复进程 cwd 的 `os.chdir` 仍然存在；当前全仓已无 cwd 相对路径读取，因此无实际影响，但它是一颗顺序依赖的地雷，留给阶段 12 收尾时处理。`tests/` 顶层仍有 28 个平铺测试文件、553 items，由 10C–10F 处理。
- 下一阶段：阶段 10C，把 `tests/test_executor_safety_review.py`（28）、`test_safety_review.py`（48）、`test_filtered_tool_provider.py`（9）、`test_task_tools.py`（18）、`test_subagent_tool.py`（17）、`test_subagent_background.py`（25）平移进 `tests/core/tools/`，合计 145 items，预期全部为纯平移；计划需复核这 6 个文件是否带 module-level autouse fixture（`test_subagent_background.py` 涉及后台任务注册表状态），以及是否与目录内既有 41 个文件重名。

### 阶段 10C：executor / safety / provider / task / subagent 工具测试归位

- 日期：2026-08-10。
- 状态：已完成。
- 范围：把 6 个 core/tools 归属明确的平铺文件平移进 `tests/core/tools/`；未触碰其他平铺测试，未改一行测试逻辑，未新增或修改任何 `conftest.py`，未新增 `tests/helpers/` 模块，未改产品源码，未改任何非台账文档。
- 执行基线：提交 `2a337c7b`，分支 `feat/sub_agent`，开始时工作区干净；`test_executor_safety_review.py` 615 行 28 items、`test_safety_review.py` 480 行 48 items、`test_filtered_tool_provider.py` 139 行 9 items、`test_task_tools.py` 263 行 18 items、`test_subagent_tool.py` 434 行 17 items、`test_subagent_background.py` 606 行 25 items；阶段合计 2537 行、145 items，全仓 2309 个 items。
- 修改文件：6 个测试文件 `git mv` 到 `tests/core/tools/`（文件名不变）；更新本台账。目标目录的 `__init__.py` 已存在，无需新增。
- 目标归属：6 个文件的被测符号分别是 `ToolExecutor` 的 LLM 安全审查流（`flow/executor.py` + `flow/safety_review.py`）、`CommandSafetyReviewer`（`flow/safety_review.py`）、`FilteredToolProvider`（`providers/filtered.py`）、task 工具（`implementations/tasks/`）、subagent 工具（`implementations/subagent/`）与 `SubagentTaskRegistry`（`implementations/subagent/background.py`），全部在 `austere/core/tools/` 之下，与目录内已有的 41 个工具测试同属一个边界，因此整文件平移即可，没有任何跨目录归属判断。
- 纯平移而非拆分的依据：6 个文件最大 615 行，全部低于 800 行审查阈值。
- Helper 结果：不新增共享 helper。6 个文件里**没有任何 `@pytest.fixture`**，因此也不存在 module-level autouse fixture —— 台账在阶段 10B 记录里点名要复核的 `test_subagent_background.py` 注册表状态问题不存在：它每个测试经本地 `_registry(tmp_path, executor, ...)` 构造独立的 `SubagentTaskRegistry`，对模块全局的改动一律走 `monkeypatch.setattr`（自动恢复）或 `set_tool_execution_context` / `reset_tool_execution_context` 的 `try/finally` token 配对，没有跨测试泄漏。6 个文件的 helper 全部是模块级本地函数/类（如 `_StubReviewer`、`_FakeLLM`、`_FakeProvider`、`_GatedExecutor`、`_registry`），随各自文件移动。模块级状态只有两个不可变常量（`_TASK_TOOLS` 集合字面量、`RUN_ID` 字符串）。
- 6 个文件互不导入、不消费 `tests/helpers/`、不引用 `tests.llm_helpers`，也没有被其他测试模块导入，因此不受阶段 11 共享 helper 整理的影响。
- 顺序依赖预检（阶段 10B 的教训）：6 个文件均无 `__file__`、无 `os.chdir`、无 cwd 相对路径读取，因此把它们的收集顺序前移不会重演 10B 那类问题。搬移前另按新顺序做过一次模拟联跑（6 个文件 + `tests/integration` + `tests/tui/test_renderer.py`）得到 `191 passed`。
- 命名冲突核对：`tests/core/tools/` 迁入前的 41 个测试文件中没有这 6 个文件名；既有的 `test_executor.py`、`test_first_party_assembly.py`、`test_user_question.py` 与新迁入的名字互不相同。迁入后该目录共 47 个测试文件。
- 等价性检查：6 个文件搬移前后的 `sha256` 逐个一致（内容逐字节相同）；`git status` 显示 6 个 100% 相似度 rename、0 insertions 0 deletions。归一化模块前缀后，145 个阶段 node IDs 和 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏、无多余、无重复。
- 收集条件：92 处 `@pytest.mark.asyncio`、7 处 `@pytest.mark.parametrize`（`test_executor_safety_review.py` 2 处：`sandbox` ×6，其中 `[]` 与 `{}` 两个对象参数生成 `sandbox4` / `sandbox5` id；`result` ×3，参数由 `_uncertain_result()` / `_dangerous_result()` / `_unavailable_result()` 在收集期求值并生成 `result0`–`result2` id；`test_safety_review.py` 5 处）、1 处 `@pytest.mark.skipif(os.name == "nt", reason="sandbox argument is POSIX-only")` 全部原样保留，展开后阶段仍为 145 items。无 skip、xfail 或其他收集期平台条件。纯平移不改变 helper 在收集期的求值时机（仍是各自模块导入时）。
- 测试隔离语义：`tests/core/tools/` 仍无目录级 `conftest.py`，6 个文件移动前后都只继承根 `tests/conftest.py` 的 `isolate_home` autouse 与 `create_symlink` fixture。
- 文件规模：6 个文件规模未变，最大 615 行，全部低于 800 行。
- 独立验证：6 个文件在新路径下均单独收集和执行通过，单独运行合计 145 项（28 / 48 / 9 / 18 / 17 / 25）。
- 联合验证：阶段文件 `145 passed`；`tests/core/tools` 目录 `687 passed`（47 个测试文件），确认没有污染既有 41 个文件。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；本子阶段没有任何 import 改动，Ruff 无自动修复。
- 旧路径映射：`doc/reduce_approval/phase3_llm_safety_review.md` 是已完成工作的历史记录，按阶段 6 / 10B 的先例保持原样不改写；其第 29 行引用的 `tests/test_safety_review.py` → `tests/core/tools/test_safety_review.py`、`tests/test_executor_safety_review.py` → `tests/core/tools/test_executor_safety_review.py`。`doc/v2_current_structure.md` 的 `tests/` 树中没有指向这 6 个文件的行，本子阶段无需改动它。
- 偏差：无归属或范围偏差。
- 遗留风险：本子阶段在 macOS 上完成，`test_malformed_sandbox_value_is_rejected_before_review_or_approval` 的 `os.name == "nt"` skip 分支未在 Windows 上复验，全仓 3 个既有平台 skip 未在其他平台验证。阶段 10B 记录的 6 处 git 命令测试 cwd 泄漏仍未修，留给阶段 12。`tests/` 顶层仍有 22 个平铺测试文件、408 items，由 10D–10F 处理。
- 下一阶段：阶段 10D，把 core 其余 13 个平铺小文件（133 items）迁入 `tests/core/` 下各模块目录：`test_history_metadata.py`(14)→`context/`；`test_llm_retry.py`(10)、`test_llm_router.py`(5)→`llm/`；`test_persistence_import_hygiene.py`(1)、`test_plan_file_store.py`(10)→`persistence/`；`test_graph_metadata.py`(5)、`test_m1_graph.py`(10)、`test_m1_orchestration_context.py`(2)→`orchestration/`；`test_m0.py`(16) 按主要被测行为拆到 orchestration / tools / context；`test_prompts.py`(20)→`prompts/`；`test_instructions.py`(17)→新建 `instructions/`；`test_skills.py`(22)→新建 `skills/`；`test_clean_memory_skeletons.py`(1)→`resources/`。计划需处理：`m0` / `m1` 历史阶段命名的消除、`test_m0.py` 的跨目录归属逐项确定、两个新目录的 `__init__.py`，以及这批文件中 9 个消费 `tests.llm_helpers` 的模块在阶段 11 搬迁 helper 时的影响面。

### 阶段 10D：core 其余平铺小测试归位

- 日期：2026-08-10。
- 状态：已完成。
- 范围：把 13 个 core 归属明确的平铺文件分发到 `tests/core/` 下 7 个模块目录（其中 2 个新建），拆分 `tests/test_m0.py`，消除全部 `m0` / `m1` 历史阶段文件命名；未触碰 app / api / tui 平铺测试，未新增或修改任何 `conftest.py`。因移动导致仓库内 4 处路径引用失效，一并修正（见「仓库内引用更新」）。
- 执行基线：提交 `026a798c`，分支 `feat/sub_agent`，开始时工作区干净；13 个文件合计 3025 行、133 items，全仓 2309 个 items。`test_m0.py` 609 行 20 个顶层定义，`test_m1_graph.py` 210 行 12 个顶层定义，追加目标 `tests/core/context/test_history_store.py` 原有 7 个定义，三者合计 39 个定义纳入指纹基线。
- 修改文件：12 个测试文件 `git mv` 到新路径；删除 `tests/test_m0.py`，新增 `tests/core/orchestration/test_react_graph.py`、`tests/core/tools/test_local_provider.py`、`tests/core/tools/test_executor_risk_and_preflight.py` 与 `tests/helpers/local_tool_provider.py`；新建 `tests/core/instructions/__init__.py`、`tests/core/skills/__init__.py`（与其他 `tests/core/*/__init__.py` 一致，均为空文件）；修改 `AGENTS.md`、`README.md`、`doc/v2_current_structure.md`、`austere/core/persistence/snapshot.py` 各 1 处路径引用；更新本台账。
- 目标归属与命名：10 个纯平移/重命名——`test_history_metadata.py`→`core/context/`（原名）、`test_llm_retry.py`→`core/llm/test_retry.py`、`test_llm_router.py`→`core/llm/test_router.py`、`test_plan_file_store.py`→`core/persistence/`（原名）、`test_graph_metadata.py`→`core/orchestration/`（原名）、`test_m1_orchestration_context.py`→`core/orchestration/test_context_scoped_graphs.py`、`test_prompts.py`→`core/prompts/`（原名）、`test_instructions.py`→新建 `core/instructions/`（原名）、`test_skills.py`→新建 `core/skills/`（原名）、`test_clean_memory_skeletons.py`→`core/resources/test_memory.py`。命名策略按批准：台账硬性要求的 `m0`/`m1` 历史阶段命名必须消除，另顺带去掉 4 处冗余前缀（目录已是 `llm/` / `persistence/` / `resources/`），与目标目录既有惯例一致（`core/llm/` 现有 `test_messages.py` / `test_openrouter.py` 均无 `llm_` 前缀）。目标目录经核对无任何文件名冲突。
- **测试函数名一律未改**，包括含历史前缀的 `test_m0_react_graph_runs_llm_tool_loop`：改名会直接破坏 node ID 等价性，且仓库既有惯例本就保留这类名字（`tests/core/tools/test_executor.py` 的 `test_m2_auto_edits_*`、`tests/core/context/test_history_store.py` 的 `test_m3_*`）。台账「目录规则」的硬性要求针对的是文件名，不是测试名。
- `test_m0.py` 五路拆分（16 items）：`test_react_graph.py`（新建，4 个 react 图 / 空回复重试测试）、`test_graph_engine.py`（追加 1 个 `test_graph_engine_records_failed_node_step_and_event`）、`test_local_provider.py`（新建，2 个 `LocalToolProvider` 测试）、`test_executor_risk_and_preflight.py`（新建，8 个 executor / execution-provider 测试）、`test_history_store.py`（追加 1 个 `test_history_store_len_and_duplicate_ids`）。两处追加按批准落在主题完全对应的既有/重命名文件里，沿用阶段 8 把 8 个测试追加进既有 `test_token_counter.py` 的先例；两个追加目标原有的 import 已覆盖被追加定义的全部需要，因此追加没有改动它们的 import 块。
- Helper 结果：`test_m0.py` 的 4 个顶层 helper 全部有唯一归属。`_provider`（注册单个 `echo` 工具的 `LocalToolProvider`）被 `test_react_graph.py` 3 处与 `test_local_provider.py` 1 处消费，跨 2 个目标文件，进新建的 `tests/helpers/local_tool_provider.py`；`FakeStreamingLLM`、`EmptyThenAnswerLLM` 随 `test_react_graph.py`，`FailingNode` 随追加进 `test_graph_engine.py` 的那个测试。8 个 executor 测试不消费任何模块级 helper，各自内联构造 provider。`tests/helpers/tool_execution.py` 已有一个**同名但实现不同**的 `_provider`（注册 `bash` + `echo`、参数是 `command`），按阶段 5 / 6 / 7 的先例保留这份重复不做跨文件去重，两者分属不同 helper 模块，没有任何新文件同时需要两份。没有共享可变状态，没有测试模块互相导入。
- 等价性检查：10 个纯平移文件的 `sha256` 与基线逐个一致（100% rename）。拆分与追加侧用 AST 抽取完整 decorated 定义，重新抽取后 39 个定义与基线以 `(名称, 源码)` 多重集比较**零缺失、零多余**（本子阶段不删除任何定义）；Ruff 自动修复 37 处后重跑该比对，结果不变，证明没有出现阶段 4 那种函数内 import 被 F811 误删的情况。node ID 侧把 12 处重命名一一映射、`test_m0.py` 的 5 个去向（含两个落在既有宿主文件里的追加测试按测试名识别）归一化回原路径后，133 个阶段 node IDs 与 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏、无多余、无重复。
- 收集条件：34 处 `@pytest.mark.asyncio`、2 处 `@pytest.mark.parametrize`（`test_plan_file_store.py` 的 `run_id` ×4，含 `"a\\b"` 与 `"run\x00id"` 这类需转义的 node ID；`test_prompts.py` 1 处）、2 处 `@pytest.mark.skipif(os.name == "nt", reason="sandbox backends are POSIX-only")` 全部原样保留。无 skip / xfail。
- 必要的路径深度修正：`test_persistence_import_hygiene.py` 第 19 行 `PERSISTENCE_ROOT = Path(__file__).resolve().parents[1] / "austere" / ...` 依赖它位于 `tests/` 一层之下；迁到 `tests/core/persistence/test_import_hygiene.py` 后改为 `parents[3]`。这是本子阶段唯一一处必要的测试文件内容修改，只改索引数字（`git diff` 恰好 1 行），断言与扫描逻辑不变。**计划里「路径错了会响亮失败」的判断是错的**：`Path.glob` 对不存在的目录返回空迭代器，offenders 恒为空，测试会**静默通过**而不再守住任何不变式。因此落盘后额外做了一次显式验证——导入该模块打印 `PERSISTENCE_ROOT`，确认它解析到 `austere/core/persistence` 且实际扫描到 14 个 `.py` 文件，而不是仅凭「测试通过」下结论。
- 仓库内引用更新（4 处，均为路径失效）：`AGENTS.md` 的单文件命令示例 `uv run pytest tests/test_m1_graph.py` 与 `README.md` 的同一条中文命令示例改为 `uv run pytest tests/core/orchestration/test_graph_engine.py`（改后实跑确认 `11 passed`）；`doc/v2_current_structure.md` 的 `test_llm_router.py`、`test_skills.py` 两行测试树引用同步前移；`austere/core/persistence/snapshot.py:16` 指向被移动测试的注释改为新路径。落盘后对 `austere/` + `README.md` + `AGENTS.md` + `CLAUDE.md` + `doc/v2_current_structure.md` 做了一次全量 `tests/...py` 引用可解析性扫描，5 条引用全部命中真实文件。
- 产品源码改动：仅 `austere/core/persistence/snapshot.py` 的 1 行注释路径，无行为变化（`git diff -- austere/` 只有这一对增删行）。
- 文件规模：最大新测试文件为 `test_executor_risk_and_preflight.py`，329 行；全部新建与迁入文件均低于 800 行。
- 独立验证：16 个目标文件均单独收集和执行通过——14 / 8 / 10 / 5 / 1 / 10 / 5 / 11 / 2 / 4 / 2 / 8 / 20 / 17 / 22 / 1，合计 140 项（133 个阶段项 + `test_history_store.py` 原有的 7 项）。
- 联合验证：`tests/core` 目录 `1168 passed`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 自动修复 37 处，全部是删除 3 个新文件从 `test_m0.py` 继承的冗余 import 以及重排 import 顺序。
- 偏差：一处。计划 B 段写「路径索引错误会导致测试响亮失败」，实际是会静默通过（见上），因此改为落盘后显式验证 `PERSISTENCE_ROOT` 的解析结果与扫描文件数。归属、命名与范围无偏差；`AGENTS.md`/`README.md`/`snapshot.py` 三处引用修正中，计划只预见到 `AGENTS.md` 一处，另两处是落盘后全量扫描发现的同类失效引用。
- 阶段 11 影响面：本批 13 个文件中有 8 个消费 `tests.llm_helpers`（`test_history_metadata`、`test_router`、`test_prompts`、`test_graph_engine`、`test_react_graph`、`test_context_scoped_graphs`、`test_instructions`、`test_skills`），阶段 11 把 `tests/llm_helpers.py` 迁进 `tests/helpers/` 时需一并改这 8 个模块的 import 行。
- 旧路径映射：`doc/reduce_approval/phase2_prefix_dynamic_risk.md` 是已完成工作的历史记录，按阶段 6 / 10B / 10C 先例保持原样不改写；其第 21 行引用的 `tests/test_m0.py` → `tests/core/tools/test_executor_risk_and_preflight.py`（executor/provider 集成测试部分）与 `tests/core/tools/test_local_provider.py`、`tests/core/orchestration/test_react_graph.py`、`tests/core/orchestration/test_graph_engine.py`、`tests/core/context/test_history_store.py`。
- 遗留风险：本子阶段在 macOS 上完成，`test_prompts.py` 的 2 处 `os.name == "nt"` skip 分支未在 Windows 上复验，全仓 3 个既有平台 skip 未在其他平台验证。阶段 10B 记录的 6 处 git 命令测试 cwd 泄漏仍未修，留给阶段 12。`tests/core/context/test_full_history_builder.py` 仍只有 1 个测试（阶段 8 留下的待决项）。`tests/` 顶层仍有 9 个平铺测试文件、275 items，由 10E–10F 处理。
- 下一阶段：阶段 10E，把 `tests/test_agent_session.py`(17)、`test_cli_v2.py`(47)、`test_attachments.py`(10)、`test_subagent_executor.py`(15) 平移进 `tests/app/`，把 `test_runners_headless.py`(2) 并入 `tests/integration/test_layer_boundaries.py`，并按分节拆分 `test_settings_file.py`(86，1012 行)，合计 177 items。计划需复核：`test_cli_v2.py` 的 1 个测试类、`test_settings_file.py` 的分节边界与 61 个测试函数到 86 items 的参数化展开、以及这批文件是否带 cwd / `__file__` 依赖。

### 阶段 10E：app 平铺测试归位与 settings 文件拆分

- 日期：2026-08-10。
- 状态：已完成。
- 范围：4 个 app 文件平移进 `tests/app/`，`test_runners_headless.py` 并入 `tests/integration/test_layer_boundaries.py`，`test_settings_file.py` 按行为簇拆为 5 个文件；未触碰 10F 的三个文件，未新增或修改任何 `conftest.py`，未改产品源码。
- 执行基线：提交 `204772bd`，分支 `feat/sub_agent`，开始时工作区干净；6 个文件合计 2731 行、177 items，全仓 2309 个 items。`test_settings_file.py` 1012 行 65 个顶层 def/class + 1 个模块级常量，`test_runners_headless.py` 74 行 3 个顶层定义，追加目标 `test_layer_boundaries.py` 原有 1 个定义，合计 70 个定义纳入指纹基线。
- 修改文件：4 个测试文件 `git mv`；删除 `tests/test_settings_file.py` 与 `tests/test_runners_headless.py`，新增 `tests/app/` 下 5 个 `test_settings_*.py` 与 `tests/helpers/settings_file.py`，重写 `tests/integration/test_layer_boundaries.py`；修改 `doc/v2_current_structure.md` 1 处分层契约描述；更新本台账。
- 目标归属（A 段，89 items）：`test_agent_session.py`(17)、`test_attachments.py`(10)、`test_subagent_executor.py`(15) 平移进 `tests/app/`（原名）；`test_cli_v2.py`(47) 迁入并去掉 `_v2` 后缀成为 `tests/app/test_cli.py`，与 `tests/app/` 既有 `test_repl_*` / `test_runtime_*` / `test_views_*` 均无版本后缀的惯例一致（同 10D 的命名策略）。目标目录迁入前有 37 个测试文件，与本阶段全部目标文件名无冲突；迁入后共 46 个。
- 隔离语义验收：`test_subagent_executor.py` 自带 module-level autouse fixture `isolate_default_settings_path`（monkeypatch `DEFAULT_SETTINGS_PATH` 并设 `DEEPSEEK_API_KEY`），纯平移后作用域仍是模块级，不会外溢到 `tests/app/` 其余 45 个文件；`tests/app/` 与 `tests/integration/` 均无目录级 `conftest.py`（本阶段也未新建），全部文件只继承根 `tests/conftest.py`。`test_cli.py` 的 1 个测试类 `TestVersionFlag` 与 4 个 provider env fixture、`test_agent_session.py` 的 11 个模块级 helper 全部随文件移动，不抽取共享 helper。
- 跨包归属合并（B 段，2 items）：`test_runners_headless.py` 并入 `tests/integration/test_layer_boundaries.py` —— 这是阶段 5 建立该文件时明确「留待阶段 10/11」的待决项。理由：两者是同一个 app↔tui 分层契约的两种见证方式，原文件的模块 docstring 自述为「the structural witness for the app↔tui decoupling」，一个用子进程观测 `austere.app.runners` 的 import 足迹、一个 headless 跑通一轮；`test_layer_boundaries.py` 则静态 grep `austere/tui/renderer.py`。归入 `tests/integration/` 而非 `tests/app/`，因为断言的是跨包边界而非 app 内部行为。合并后该文件 3 items，模块 docstring 改写为同时覆盖两个方向，2 个测试与 `_FinalOnlyLLM` 逐字节随迁。
- `_FinalOnlyLLM` 保持本地：`tests/helpers/runtime.py` 已有一个函数体逐字节相同、只差前导下划线的 `FinalOnlyLLM`，`tests/app/test_agent_session.py` 也自带一份 `_FinalOnlyLLM`。按阶段 4B / 5 / 6 / 7 / 10D 的先例保留这三份重复，不跨原文件去重。
- `test_settings_file.py` 拆分（C 段，86 items）：按 `austere/app/settings_file.py` 的两条主线划界——`load_settings()` 的解析校验与 `resolve_config()` 的解析优先级。`test_settings_loading.py`（文件形状校验 + API key 解析，10）、`test_settings_provider_resolution.py`（alias/active/params 解析、chat_completions、disabled provider/model，16）、`test_settings_openrouter.py`（openrouter preset，6）、`test_settings_runtime_params.py`（capabilities、thinking、runtime params、default headers，13）、`test_settings_sections.py`（safety_review / subagent / sandbox 三个可选段，16 funcs → 41 items）。funcs 合计 61、items 合计 86。3 处 parametrize 全部落在 sections 文件，因此只有它的 funcs 数与 items 数不等。两个分节 banner（`# ── safety_review section ──`、`# ── subagent section ──`）所辖测试都落进同一新文件，按阶段 4/5/8 先例随迁。
- Helper 归属与 `clean_env`（D 段）：`_write`（51 处调用，跨全部 5 个新文件）进新建的 `tests/helpers/settings_file.py`；`_alias_with_env`（2 处）随 provider resolution 文件，`_ds_settings`（6 处，全部落在 capabilities + runtime params）随 runtime params 文件，`_SAFETY_PROVIDERS` 常量（8 处）随 sections 文件。**`clean_env` fixture 逐字节复制 3 份**（provider resolution / openrouter / runtime params 三个文件各一份），理由与阶段 9 处理 `reset_bash_server_state` 完全相同：被 import 的 fixture 名在模块体内没有静态引用（只出现在测试签名的形参位置），Ruff 的 F401 会删掉 import 并**静默失去隔离**；放进 `tests/app/conftest.py` 又会让该目录既有 37 个文件落入其作用域、改变既有隔离语义。`_write` 是普通函数、在测试体内被调用，import 静态可见，不受 F401 影响，因此可以共享。
- 等价性检查：4 个纯平移文件的 `sha256` 与基线逐个一致（100% rename）。拆分与合并侧用 AST 抽取完整 decorated 定义（并额外抽取模块级常量 `_SAFETY_PROVIDERS`），重新抽取后 72 个定义与基线 70 个比较：**零缺失**，唯一的「多余」恰是 2 份额外的 `clean_env`，三份彼此逐字节相同。node ID 侧把 4 处重命名、`test_settings_file.py` 的 5 个去向、`test_runners_headless.py` 的合并去向归一化后（`test_layer_boundaries.py` 原有 1 项排除在阶段基线之外），177 个阶段 node IDs 与 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏、无多余、无重复。
- 收集条件：27 处 `@pytest.mark.asyncio` 与 5 处 `@pytest.mark.parametrize`（`test_cli.py` 2 处；sections 文件 3 处，展开 `section`×8 / `section`×15 / `sandbox_raw`×5）原样保留。本阶段没有 skipif、skip 或 xfail。
- 文件规模：最大新文件为 `test_settings_provider_resolution.py`，371 行（原 1012 行）；全部新建与迁入文件均低于 800 行。
- 独立验证：10 个目标文件均单独收集和执行通过——17 / 47 / 10 / 15 / 10 / 16 / 6 / 13 / 41 / 3，合计 178 项（177 个阶段项 + `test_layer_boundaries.py` 原有的 1 项）。
- 联合验证：`tests/app` + `tests/integration` 目录 `464 passed`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 自动修复 57 处，全部是删除各新文件从原 import 块继承的冗余 import 以及重排 import 顺序。修复后重跑定义指纹比对结果不变，并复核 `clean_env` 仍是 3 份——阶段 9 记录的 F401 陷阱没有发生。
- 已处理问题：生成器截取 `_SAFETY_PROVIDERS` 常量时行区间少取一行，漏掉闭合的 `}`，`test_settings_sections.py` 落盘即语法错误，被 `uv run ruff check .` 立即报出（`invalid-syntax: Expected }`）。补回该行后与原文件逐字节一致，指纹比对通过。同时删掉了生成器留下的一处多余空行。
- 引用扫描（10D 的教训）：对 `austere/`、`README.md`、`AGENTS.md`、`CLAUDE.md`、`doc/v2_current_structure.md` 做全量 `tests/...py` 引用可解析性扫描，发现 `doc/v2_current_structure.md:115` 的分层契约描述仍指向被合并的 `tests/test_runners_headless.py`，改写为「两个方向都由 `tests/integration/test_layer_boundaries.py` 守住」。扫描现在 4 条引用全部命中真实文件。产品源码零改动。
- 偏差：无归属、命名或范围偏差。
- 遗留风险：本阶段在 macOS 上完成，全仓 3 个既有平台 skip 未在其他平台验证。阶段 10B 记录的 6 处 git 命令测试 cwd 泄漏仍未修，留给阶段 12。`clean_env` 的 3 份复制是刻意保留的重复，若将来 `tests/app/` 需要目录级 conftest，可一并收敛（阶段 12 可评估）。`tests/` 顶层仅剩 3 个平铺测试文件、98 items。
- 下一阶段：阶段 10F，阶段 10 的收尾——拆分 `tests/test_plan_mode.py`（37 items、1236 行、8 个 banner 分节，跨 core/tools、core/context、app、core/persistence）、`tests/test_rollback.py`（22 items、943 行，分 store 层与 runtime 层）、`tests/test_sdk_api.py`（39 items、1032 行）并新建 `tests/api/`，合计 98 items。完成后 `tests/` 顶层不再保留任何模块归属明确的测试。计划需复核：`test_sdk_api.py` 自带的 `isolate_default_settings_path` autouse fixture（与 `tests/app/test_subagent_executor.py` 那份同名但相互独立）、`doc/v2_current_structure.md` 仍指向 `test_sdk_api.py` 的一行测试树引用，以及三个文件的 helper 跨目标文件消费情况。

### 阶段 10F：plan mode / rollback / SDK 测试拆分（阶段 10 收尾）

- 日期：2026-08-10。
- 状态：已完成。
- 范围：拆分 `tests/` 顶层最后 3 个文件（全部超过 800 行阈值），新建 `tests/api/`；未改产品源码。
- 执行基线：提交 `265c18bc`，分支 `feat/sub_agent`，开始时工作区干净；`test_plan_mode.py` 1236 行 37 items 56 个顶层定义（8 个 banner 分节）、`test_rollback.py` 943 行 22 items 27 个顶层定义、`test_sdk_api.py` 1032 行 39 items 46 个顶层定义；连同追加目标 `test_layer_boundaries.py` 原有 5 个定义，共 134 个定义纳入指纹基线。阶段合计 98 items，全仓 2309 个 items。
- 修改文件：删除 3 个原测试文件；新增 `tests/api/`（`__init__.py` + `conftest.py` + 4 个测试文件）、`tests/core/tools/` 下 2 个、`tests/core/context/` 下 1 个、`tests/core/persistence/` 下 1 个、`tests/app/` 下 4 个测试文件，以及 `tests/helpers/` 下 3 个共享模块；改写 `tests/integration/test_layer_boundaries.py`（追加 1 个测试）；刷新 `doc/v2_current_structure.md` 的 `tests/` 树；更新本台账。
- `test_plan_mode.py` 五路拆分（37 items）：按 8 个 banner 分节归入被测层——`tests/core/tools/test_plan_mode_tools.py`（plan-mode 工具本身，11）、`tests/core/tools/test_plan_mode_enforcement.py`（policy 2 + executor 越界拒绝 7 + `test_tool_selection_cannot_filter_out_plan_mode_only_tools` 1，共 10）、`tests/core/context/test_plan_mode_switch.py`（`PlanModeSwitchBuilder`，1）、`tests/app/test_plan_mode_flows.py`（端到端图流程 5 + headless 安全 2，共 7）、`tests/app/test_plan_mode_persistence.py`（legacy 快照与 resume 降级 6 + repl 命令 2，共 8）。
- 一处按「主要被测行为」而非原分节的归属判断：`test_tool_selection_cannot_filter_out_plan_mode_only_tools` 原在 legacy snapshots 分节，但断言的是 AGENTS.md 的「`tool_selection` 组合而非放松 plan-mode 限制」契约，归入 enforcement 文件。
- `test_plan_mode_switch.py` 只有 1 个测试，按批准单独成文件：AGENTS.md 把 plan mode 定义为**两层强制**（context 层的 `PlanModeSwitchBuilder` + `ToolExecutor`），目录归属忠于该契约，不为避免小文件把 context 层测试塞进 `tests/core/tools/`。
- `test_rollback.py` 三路拆分（22 items）：`tests/core/persistence/test_rollback_store.py`（store 层 mutation 记录与 checkpoint 剪枝，3 funcs / 4 items，唯一的 `store_factory` parametrize 落此）、`tests/app/test_runtime_rollback.py`（runtime 回退、剪枝、持久化投影同步，13）、`tests/app/test_runtime_rollback_warnings.py`（无法回退时的告警语义，5）。
- `test_sdk_api.py` 拆分（39 items）：`tests/api/test_client.py`(14)、`tests/api/test_headless_runtime.py`(18 funcs / 19 items)、`tests/api/test_runtime_sessions.py`(3)、`tests/api/test_results.py`(2)，另 1 个跨包归属见下。
- 跨包归属：`test_import_austere_does_not_import_tui` 按批准并入 `tests/integration/test_layer_boundaries.py` —— 它与阶段 10E 刚并入该文件的 `test_runners_module_does_not_import_tui` 是逐行同构的子进程检查，只是被测入口从 `austere.app.runners` 换成 `austere`。合并后该文件持有同一 app/api↔tui 解耦契约的全部 4 个见证（4 items）。
- **`tests/api/conftest.py`（本次迁移唯一一次为非 tui 目录建 conftest）**：原文件的 module-level autouse fixture `isolate_default_settings_path`（monkeypatch `DEFAULT_SETTINGS_PATH`、设 dummy `DEEPSEEK_API_KEY`）拆分后 4 个文件都需要。按批准放进目录级 conftest 而非像阶段 9（15 份 `reset_bash_server_state`）、阶段 10E（3 份 `clean_env`）那样复制：`tests/api/` 由本阶段新建、目录内只有这 4 个文件，作用域与拆分前原模块**完全一致**，不影响任何既有测试；阶段 9/10E 反对 conftest 的理由（会波及目录内既有测试）在空目录上不成立。并入 integration 的那个测试跑子进程、不需要该 fixture，因此不受影响。落盘后复核全仓仍只有 3 个 conftest（根、tui、api）。
- Helper 结果：3 个原文件的 33 个 helper/常量全部有唯一归属。10 个进 `tests/helpers/plan_mode.py`（`_runtime` 被 4 个目标文件消费、`_plan_provider` 被 3 个，另有 `PLAN_SYSTEM_MARKER`、`_SilentReplUI`、`_provider`、`_plan_executor`、`_plan_text`、`_tool_call_chunks`、`PlanFlowLLM`、`_first_party_plan_config`）；2 个进 `tests/helpers/rollback.py`（`_started_runtime` 18 处调用跨两个 app 文件、`_encoded_user_message` 跨 store 与 app 文件）；2 个进 `tests/helpers/sdk_api.py`（`_FinalOnlyLLM` 跨 3 个 api 文件、`_write_settings` 跨 2 个）。其余 19 个随唯一消费文件。没有共享可变状态，没有测试模块互相导入。
- 保留的两处同体重复（沿用阶段 4B/5/6/7/10D/10E 一贯先例，不跨原文件去重）：`tests/helpers/rollback.py::_encoded_user_message` 与阶段 7 建的 `tests/helpers/sqlite_run_store.py::_encoded_user_message` 逐字节相同；`tests/helpers/sdk_api.py::_FinalOnlyLLM` 是仓库里第 4 份函数体相同的定义（另三份在 `tests/helpers/runtime.py::FinalOnlyLLM`、`tests/app/test_agent_session.py`、`tests/integration/test_layer_boundaries.py`）。两处都没有任何新文件同时需要两份。
- 等价性检查：AST 重抽 17 个目标文件（含 `tests/api/conftest.py`）的顶层定义，与基线 134 个以 `(名称, 源码)` 多重集比较，**零缺失、零多余**，`isolate_default_settings_path` 恰好 1 份且在 conftest 里。Ruff 自动修复 498 处后重跑该比对结果不变——阶段 4 的 F811 陷阱与阶段 9 的 F401 陷阱均未复发。node ID 侧把 3 个原文件的 12 个去向与 1 个跨包合并归一化后，98 个阶段 node IDs 与 2309 个全仓 node IDs 均以 `Counter` 比较完全一致。
- 收集条件：46 处 `@pytest.mark.asyncio` 与 2 处 `@pytest.mark.parametrize` 原样保留，展开 id 逐字未变（`[InMemoryRunStore]` / `[SQLiteRunStore]`，以及四元组 `[anthropic-main-anthropic_messages-ANTHROPIC_API_KEY-1000000]` / `[openai-main-openai_responses-OPENAI_API_KEY-200000]`）。本阶段无 skip、xfail 或平台条件。
- 文件规模：最大新测试文件为 `tests/app/test_runtime_rollback.py`，544 行（原 943 行）；16 个新测试文件与 3 个 helper 模块全部低于 800 行。
- 独立验证：13 个目标文件均单独收集和执行通过——11 / 10 / 1 / 7 / 8 / 4 / 13 / 5 / 14 / 19 / 3 / 2 / 4，合计 101 项（98 个阶段项 + `test_layer_boundaries.py` 原有的 3 项）。
- 联合验证：`tests/api` + `tests/app` + `tests/core` + `tests/integration` 合计 `1730 passed`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过。
- 引用扫描（10D/10E 的教训）：对 `austere/`、`README.md`、`AGENTS.md`、`CLAUDE.md`、`doc/v2_current_structure.md` 全量扫描，4 条 `tests/...py` 引用全部命中真实文件；全仓（除台账与历史文档外）已无指向这 3 个原文件的引用。
- 偏差：一处，属于把阶段 12 的部分文档收尾提前。`doc/v2_current_structure.md` 的 `tests/` 树自阶段 1 起累积失真，台账在阶段 7 记录里把「全面刷新」留给了阶段 12；但本阶段完成后该树仍写着顶层有 `test_*.py` 与 `test_sdk_api.py`，与本阶段的头号结果（顶层平铺测试清零）直接矛盾，因此现在按真实结构重写为目录级视图并加了一行指向本台账。阶段 12 仍需复核该文档其余部分。归属、拆分与范围无偏差。
- **阶段 10 收尾核对**：`ls tests/test_*.py` 无匹配——`tests/` 顶层不再保留任何模块归属明确的测试，阶段 10 的完成条件达成。10A–10F 六个子阶段合计迁移 831 items / 39 个平铺文件，每个子阶段的 node ID 与全仓 2309 items 均逐一守恒。顶层现存 `__init__.py`、`conftest.py`、`llm_helpers.py` 与 `react_playground.py` / `subagent_prototype.py` 两个非测试脚本，全部属于阶段 11 的范围。
- 遗留风险：本阶段在 macOS 上完成，全仓 3 个既有平台 skip 未在其他平台验证。阶段 10B 记录的 6 处 git 命令测试 cwd 泄漏仍未修（阶段 12）。`tests/api/conftest.py` 是新增的隐式继承面：今后放进 `tests/api/` 的文件会自动获得 `isolate_default_settings_path`，阶段 12 可评估是否需要在文档中点明。单测试文件现有两个（`tests/core/context/test_full_history_builder.py`、`tests/core/context/test_plan_mode_switch.py`），是否合并留待阶段 11。
- 下一阶段：阶段 11，整理跨模块 integration 测试与共享 helper——把 `tests/llm_helpers.py` 迁进 `tests/helpers/` 并改约 75 个模块的 import；确定 `react_playground.py` / `subagent_prototype.py` 两个非测试脚本的落位（`AGENTS.md` 与 `README.md` 都有 `uv run python tests/react_playground.py` 的活命令引用）；复核 `tests/helpers/` 31 个模块有无不必要抽象或跨测试共享可变状态，并评估上述单测试文件与同体重复 helper 的合并。

### 阶段 11：共享 helper 与 integration 整理

- 日期：2026-08-10。
- 状态：已完成。
- 范围：把 `tests/llm_helpers.py` 迁进 `tests/helpers/` 并改写全部消费者 import；把 `react_playground.py` 与 `subagent_prototype.py` 两个非测试脚本迁进新建的 `tests/playground/`；审查 `tests/helpers/` 与 `tests/integration/` 的抽象合理性并落定单测试文件与同体重复 helper 的处置。未拆分任何测试文件，未改一行测试逻辑或断言，未新增或修改任何 `conftest.py`，未改产品源码。
- 执行基线：提交 `b191264f`，分支 `feat/sub_agent`，开始时工作区干净；全仓 2309 个 pytest items；`tests/llm_helpers.py` 169 行、`react_playground.py` 597 行、`subagent_prototype.py` 367 行，三者 `sha256` 记入基线。本阶段不移动任何被收集的测试，因此 node ID manifest 的预期结果是与基线**逐行完全相同**（不需要归一化映射），这是比前十个阶段更强的等价性条件。
- 修改文件：`git mv tests/llm_helpers.py tests/helpers/llm_messages.py`；新建 `tests/playground/__init__.py`（空文件）并 `git mv` 两个脚本进去；改写 79 个文件各 1 行 import；改 2 个脚本 docstring 的用法行；改 `AGENTS.md`、`README.md`、`doc/subagent_design.md` 各 1 处引用；更新本台账。合计 85 个 git 条目（78 处就地改写 + 3 个 rename + 1 个新文件 + 3 处文档）。
- 命名决定：`tests/helpers/llm_helpers.py` 会与目录名叠词，因此按批准改名为 `llm_messages.py`——它构造的就是 `austere/core/llm/messages.py` 的 `LLMMessage`，与目录内 `anthropic_fakes.py` / `chat_completions_capture.py` 的命名风格一致。文件内容 `sha256` 与基线一致（`10c2007f…`），零改动。
- import 改写：79 个消费者每个恰好 1 行，改写后 `git diff --numstat` 显示每个文件都是 1 insertion / 1 deletion，且全部 79 个删除行与 79 个新增行逐条比对只有模块路径不同。分布为 `tests/app` 31、`tests/core/orchestration` 12、`tests/core/context` 10、`tests/core/llm` 9、`tests/helpers` 5、`tests/core/persistence` 5，`tests/api` / `tests/integration` / `tests/tui` / `tests/core/instructions` / `tests/core/prompts` / `tests/core/skills` 各 1，以及 `react_playground.py`。
- 一处 anchor 陷阱：78 个是模块级 import，第 79 个是 `tests/app/test_subagent_executor.py:485` 的**函数内 import**（缩进 4 空格）。首次改写用 `^from` 锚定，把它漏掉了；因为漏掉的是运行期才解析的 import，pytest 收集不会报错，只有该测试实际执行时才炸。改用不锚定行首的替换补上，并以全仓 `grep tests\.llm_helpers` 归零作为收口条件，而不是以「改了 78 个文件」为准。
- import 排序：改写后 Ruff 报 33 处 I001——`tests.helpers.llm_messages` 在 isort 顺序里落进 `tests.helpers.*` 组内，而原 `tests.llm_helpers` 排在该组之后。用 `uv run ruff check . --select I --fix` 修复（**只选 I 规则**，使 F401 不可能在本阶段删除任何 import，规避阶段 9 记录的那类静默失效）；修复后 79 个文件仍全部是 1 insertion / 1 deletion，说明只有该行位置发生移动。
- `tests/playground/` 落位理由：两个脚本都不是测试（不以 `test_` 开头，pytest 不收集），但都依赖 `austere` 与（react 侧）`tests.helpers` 测试基建。迁进 `tests/` 的子目录既让顶层符合台账「根目录只保留全局 `conftest.py`」的目标结构，又把对测试基建的依赖留在 `tests/` 内；移进 `scripts/` 会让发布脚本目录反向依赖测试基建，故未采纳。
- **修好了一条一直是坏的文档命令**：`AGENTS.md` 与 `README.md` 里的 `uv run python tests/react_playground.py` 实测报 `ModuleNotFoundError: No module named 'tests'`——Python 3.11+ 把脚本自身目录而不是 cwd 放进 `sys.path[0]`，而该脚本 import `tests.llm_helpers`；只有脚本自己 docstring 里的 `PYTHONPATH=.` 形式能跑。本阶段统一改为 `-m` 形式（`python -m` 会把 cwd 放进 `sys.path`，无需环境变量）：`uv run python -m tests.playground.react_playground` 与 `uv run python -m tests.playground.subagent_prototype`。两条命令 `--help` 实跑通过、退出码 0；两个脚本除 docstring 用法行（react 4 行、subagent 1 行）与 react 侧那 1 行 import 外零改动。
- `tests/helpers/` 审查结论（本阶段不改代码，只落定并记录）：
  - 31 个 helper 模块**全部有 ≥2 个消费者**，没有单消费者的多余抽象。分布是 2 个消费者 8 个模块、3 个 4 个、4 个 6 个、5 个 4 个、6 个 3 个，以及 `tui_approval` 9、`repl_commands` / `runtime_reminders` / `tui_events` 各 11、`tui_tool_renderers` 12、新迁入的 `llm_messages` 79。
  - 模块级赋值共 7 处，**没有跨测试共享的可变状态**：`BIG_TEXT` / `SMALL_TEXT` / `FILLER_TEXT` / `PLAN_SYSTEM_MARKER` 是字符串常量，`_BACKEND = select_backend()` 与由它派生的 `requires_sandbox` 是一次性主机探测（求值时机在阶段 9 已记录），`web_fetch_module` 是 `importlib.import_module` 得到的模块对象，测试对它的改动一律走 `monkeypatch`。
  - 全仓 0 处「测试模块 import 测试模块」：`grep` 确认没有任何 `tests.<pkg>.test_*` 形式的导入，helper 只从 `tests.helpers.*` 单向流出。
- 同体重复 helper：**全部保留，不跨原文件去重**，并用 AST 抽取源码逐对 `sha256` 复核了「同体」这一说法（前序阶段只是文字断言，本阶段第一次给出证据）：
  - `_encoded_user_message`（`helpers/rollback.py` 与 `helpers/sqlite_run_store.py`）2 份逐字节相同。
  - `_TtyStdin`（`helpers/tui_approval.py` 与 `tui/test_input_app_keys_escape.py`）2 份逐字节相同。
  - `clean_env` 3 份逐字节相同（阶段 10E 刻意复制）。
  - `reset_bash_server_state` 15 份、恰好 2 种实现（bash 版 7 份、sandbox 版 8 份），与阶段 9 记录一致。
  - **一处对阶段 10F 记录的更正**：`FinalOnlyLLM` 家族 4 份中只有 3 份同体（`helpers/runtime.py::FinalOnlyLLM`、`app/test_agent_session.py::_FinalOnlyLLM`、`integration/test_layer_boundaries.py::_FinalOnlyLLM`，忽略前导下划线后指纹相同）；第 4 份 `helpers/sdk_api.py::_FinalOnlyLLM` 是**不同实现**——多一个 `__init__(text="ok")` 参数化文本，且 usage 带 `prompt_tokens` / `completion_tokens`。阶段 10F 把它写作「第 4 份函数体相同的定义」不准确，实际它与 `_runtime` / `_provider` 那类同名不同体的 fake 属于同一类。
  - 保留理由：四组重复各自服务互不相交的消费簇，合并会让 api / app / integration 或 tools 目录内互相耦合，属于台账「只有存在多个稳定消费者时才抽取共享 helper」要避免的抽象；`clean_env` 与 `reset_bash_server_state` 还是 fixture，共享后被 import 的 fixture 名在模块体内没有静态引用，Ruff F401 会删掉 import 并**静默失去隔离**（阶段 9 / 10E 已验证过这个陷阱）。
- 单测试文件与 integration 归属（阶段 10F 留下的待决项，本阶段落定，均不改代码）：
  - `tests/core/context/test_full_history_builder.py`(1) 与 `test_plan_mode_switch.py`(1) 保持独立文件。前者对应 `FullHistoryBuilder` 这个与 Adaptive 系列并列的独立 builder；后者是 AGENTS.md「plan mode 两层强制」里 context 层的那一层见证。合并进邻近文件会让文件名不再指向被测符号，收益只是少一个文件。
  - `tests/integration/` 保持 2 个文件：`test_layer_boundaries.py`(4) 是 app/api↔tui 分层契约的 4 个见证（2 个子进程 import 检查、1 个 headless 跑通、1 个 renderer 源码 grep），`test_tool_graph.py`(11) 是 graph × executor × artifact × history 的端到端，两者都没有单一主要归属模块，符合台账对 `tests/integration/` 的定义。
- 等价性检查：本阶段不移动任何被收集的测试，因此直接以未归一化的 manifest 比对——迁移前后 2309 个 node ID `diff` **逐行完全相同**。`tests/helpers/llm_messages.py` 的 `sha256` 与基线一致；两个脚本除上述用法行/import 行外无改动。
- 收集条件：无变化。两个脚本不以 `test_` 开头，`tests/playground/` 里没有任何被收集项；全仓仍为 2309 items。
- 测试隔离语义：未新增或修改任何 `conftest.py`，全仓仍只有 3 个（根、`tui`、`api`）。`tests/playground/` 不含测试，因此新增的 `__init__.py` 不引入任何 fixture 继承面。
- 独立验证：`tests/integration` 与两个单测试文件定向执行 `17 passed`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过（33 处 I001 由 `--select I --fix` 修复，全程没有任何 import 被删除）。
- 产品源码改动：无。文档改动 3 处，全部是失效或即将失效的路径/命令引用。
- 偏差：一处。计划写「79 个文件各 1 行 `^from` 开头的 import」，实际有 1 处是函数内缩进 import，`^` 锚定漏改；已按上文补齐并把收口条件从「改了 N 个文件」改成「全仓旧引用归零」。归属、命名与范围无偏差。
- 遗留风险：本阶段在 macOS 上完成，全仓 3 个既有平台 skip 未在其他平台验证。阶段 10B 记录的 6 处 git 命令测试 cwd 泄漏仍未修（阶段 12）。两个 playground 脚本只验证了 `--help` 路径；它们的实际交互执行需要 provider API key，未在本阶段实跑。
- 下一阶段：阶段 12，迁移收尾——拆分 `tests/tui/test_prompt.py`（894 行 / 50 items）与 `test_renderer.py`（847 行 / 34 items）这两个仅存的超阈值文件；重命名名不副实的 `test_filesystem_server.py`；修 `test_git_commands.py` 的 6 处 cwd 泄漏与 `tests/tui/conftest.py` 的失效 skip 条目；刷新结构文档并写入迁移总收尾。

### 阶段 12：最终结构、命名、收集结果与文档收尾

- 日期：2026-08-10。
- 状态：已完成。
- 范围：拆分 `tests/tui/test_prompt.py` 与 `test_renderer.py` 这两个仅存的超阈值文件；重命名名不副实的 `test_filesystem_server.py`；修 `test_git_commands.py` 的 6 处 cwd 泄漏与 `tests/tui/conftest.py` 的失效 skip 条目；刷新结构文档并写入迁移总收尾。未改产品源码。
- 执行基线：提交 `491e4ebd`，分支 `feat/sub_agent`，开始时工作区干净；`test_prompt.py` 894 行 50 items 60 个顶层定义（50 测试 + 10 helper/常量）、`test_renderer.py` 847 行 34 items 36 个顶层定义（34 测试 + 2 常量），阶段合计 84 items、96 个定义纳入指纹基线；全仓 2309 个 items。
- 修改文件：删除 2 个原 TUI 测试文件，新增 `tests/tui/` 下 5 个 `test_prompt_*.py` 与 4 个 `test_renderer_*.py`；`git mv tests/core/tools/test_filesystem_server.py → test_filesystem_toolset.py`；改 `tests/core/tools/test_git_commands.py`（6 处 ×2 行）、`tests/integration/test_layer_boundaries.py`（1 行注释）、`tests/tui/conftest.py`（删 1 行）、`doc/v2_current_structure.md`（tests 树 2 行）；更新本台账。不新增 `tests/helpers/` 模块，不新增或修改任何 `conftest.py`（除上述删行外）。
- `test_prompt.py` 五路拆分（50 items）：`test_prompt_toolbar_styles.py`(9，样式表与底栏片段、`_context_status_fragments`)、`test_prompt_read_prompt.py`(5，`read_prompt` 绑定与 one-shot 回显)、`test_prompt_select_app.py`(12，`_build_select_app` 的窗口/取消/数字快捷键/分页/表头)、`test_prompt_question_wizard.py`(21，`ask_user_question` live wizard 整节)、`test_prompt_input_history.py`(3，持久输入历史整节)。
- `test_renderer.py` 四路拆分（34 items）：`test_renderer_static_screens.py`(5，banner/help/info/user message/stats)、`test_renderer_wake_notice.py`(6，`print_wake_notice` 与 `_wake_style`)、`test_renderer_replay_history.py`(11，history replay、semantic run replay、memory/journal 元数据、`_replay_tool_status_line`)、`test_renderer_replay_events.py`(12，event/step-backed run replay、turn marker、plan block、stream flush)。后两个文件名与 `tests/app/test_views_replay_events.py` / `test_views_replay_semantic.py` 呼应：views 侧构造 view model，renderer 侧渲染它。
- 三处按「主要被测行为」而非原文件顺序/分节的归属判断：（1）`test_select_prompt_renders_header_above_title` 位于原文件末尾、落在 input-history banner 之下，但断言 select 屏表头，归 select 文件；（2）`test_select_prompt_menu_styles_use_default_background` 与 `test_select_prompt_menu_matches_wizard_gray_white_scheme` 名字带 select，但消费 `_style_rules` 解析 `PROMPT_STYLE`，断言的是样式表，归 styles 文件；（3）`test_run_replay_renders_approved_plan_as_plan_block`(history 驱动) 与 `test_event_backed_run_replay_renders_approved_plan_as_plan_block`(event 驱动) 是同一契约的两种模式，一并留在 events 文件，不因驱动方式拆散这对对照。
- 分节 banner：两个 banner 所辖测试各自整节落入同一新文件，随迁（阶段 4/5/8 先例）。`# ── persistent input history hardening ──` 连同其下方两行 NOTE 注释一起随迁——该注释解释「`create_input_history` 在模块加载期导入，因此 conftest 的 autouse monkeypatch 影响不到它」，是这 3 个测试成立的前提。
- Helper 结果：**不新增任何共享 helper**。事前用 AST 逐测试统计引用关系，确认 `test_prompt.py` 的 10 个模块级定义全部只被单一目标文件消费——`_status`(3 消费者)、`_style_rules`(5) 进 styles 文件，`_select_binding`(2) 进 select 文件，`_WIZARD_VIEW` / `_drive_wizard` / `_wizard_lines` / `_SizedDummyOutput` / `_build_sized_wizard` / `_render_wizard_app` / `_render_wizard_lines` 7 个全部进 wizard 文件。`_select_binding` 在原文件里定义于其消费者之后，拆分后保持原相对顺序，不做重排。
- `_MARGIN` 复制一份：`test_renderer.py` 的 `_MARGIN`（1 行常量）被 replay_history 与 replay_events 两个新文件消费，按阶段 4 的先例和 `tests/tui/` 既有惯例（`test_layout.py` 等文件本来就各自定义 margin 常量）在两个文件内各自定义，不为 1 行常量新建共享模块。`_FIRST_MARGIN` 连同其上方 1 行说明注释随 events 文件。
- 等价性检查：AST 重抽 9 个新文件的顶层定义，与基线 96 个定义以 `(名称, 源码)` 多重集比较——**零缺失**，唯一的「多余」恰是第 2 份 `_MARGIN`，且与第 1 份逐字节相同（同一 `(名称, 源码)` 键计数为 2）。Ruff 自动修复 184 处后重跑该比对结果不变。node ID 侧把 9 个新文件与 1 处重命名归一化回原路径后，84 个阶段 node IDs 与 2309 个全仓 node IDs 均以 `Counter` 比较完全一致，无遗漏、无多余、无重复。
- 陷阱预检与复核：两个原文件**都没有模块级 fixture**，因此阶段 9/10E 的 F401 陷阱不适用；6 处函数内 import（`ATELIER_THEME` / `os` / `InMemoryHistory` / `ANSI` / `ReplayToolResult` / `_replay_tool_status_line`）与各自文件的模块级 import 无重名，阶段 4 的 F811 陷阱不适用；修复后的指纹比对直接证明两者都没有发生。
- 收集条件：两个原文件均无 parametrize、skip、xfail 或收集期平台条件；`@pytest.mark.asyncio` 原样保留。`tests/tui/conftest.py` 的 Windows skip 名单按**测试名**匹配，名单里的名字全部来自 `test_input_app_*.py`，与本次拆分无交集，收集期语义未变。
- 文件规模：9 个新文件最大 428 行（`test_renderer_replay_events.py`），最小 47 行。**全仓自此没有任何超过 800 行的测试文件**，最大的是 `tests/app/test_runtime_recovery_batch_controls.py`(736 行)。
- 命名收尾：`test_filesystem_server.py` → `test_filesystem_toolset.py`（2 items，`sha256` 与基线一致的纯重命名）。文件内 `from ... import toolset as filesystem_server` 的别名**保持不动**——改别名等于改测试体。另做了一次全仓文件名 ↔ import 路径扫描，除该文件外没有其他明确名不副实的命名；扫描报出的其余 45 个「名字与 import 路径不重合」文件（如 `test_bash_env.py`、`test_approval_panel_content.py`、`test_repl_compact_tiering.py`）都是前序阶段刻意采用的行为簇命名，不改。测试函数名一律未改，包括 `test_m0_*` / `test_m2_*` / `test_m3_*` 这类历史前缀（阶段 10D 已定）。
- **cwd 泄漏修复与实测证据**（阶段 10B 定位、跨 10B–11 一直挂账的预存缺陷）：`tests/core/tools/test_git_commands.py` 的 `test_outside_repo_raises`、`test_not_a_repo_returns_error` 与 4 个 `test_no_repo_error` 共 6 处，`os.chdir(non_repo)` 后 `finally` 只 `os.chdir(tmp_path)`，从不恢复进程原始 cwd。每处改两行——加 `original_cwd = os.getcwd()`，`finally` 改为 `os.chdir(original_cwd)`——与同文件 `repo` fixture 和 `test_git_provider.py:177-182` 的既有写法完全一致；不引入 `monkeypatch.chdir`（那会改测试签名）。断言、测试名、类结构不变（`git diff` 恰好 12 增 6 改）。
- 该修复用一个 `pytest_runtest_logfinish` 钩子插件实测验证：修复前该文件恰好报告 **6** 处「测试结束后进程 cwd 不等于起始 cwd」，修复后为 **0**，整个 `tests/core/tools/` 目录也是 0。**同时确认 pytest 9.0.3 不会自动恢复 cwd**（用一个 `/tmp` 下的合成用例作对照：前一个测试 chdir 走后，后一个测试看到的就是被改过的 cwd），所以这不是被运行器兜住的假问题。
- 两次探针失败也一并记录：第一版探针挂在 `pytest_runtest_teardown` 上，报告的却是每个消费 `repo` fixture 的测试都「泄漏」——因为该钩子跑在 fixture finalizer **之前**，看到的是 fixture 自己的 chdir；第二版加了 `-q` 但没加 `-s`，钩子里的 `print` 被 pytest 的全局捕获吞掉，于是连合成对照用例都报不出泄漏，一度误以为「泄漏不存在」。最终版改用 `pytest_runtest_logfinish`（teardown 完成之后）并显式 `-s`，先在合成用例上验证探针本身能报出泄漏，再用它测被改文件。**先验证测量工具，再用它下结论**。
- `tests/integration/test_layer_boundaries.py` 顶部注释原文是「部分测试会 chdir 进临时目录且不恢复」，在本阶段后失真，改写为「收集顺序不该决定这个断言能否成立」。`REPO_ROOT` 由 `__file__` 推导的实现**保留不动**：它对将来任何收集顺序变化免疫，比依赖「没人再泄漏 cwd」更可靠。
- `tests/tui/conftest.py` 删除失效 skip 条目 `test_ctrl_c_signals_interrupt_and_clears_line`（阶段 4B 记录的待处理项，对应测试早已改名）。删除后重新逐名验证：名单剩余 16 个名字全部命中真实测试函数。
- 文档收尾：`doc/v2_current_structure.md` 的 `tests/` 树删掉阶段 11 已移走的 `llm_helpers.py` 一行，`helpers/` 行补注「含 `llm_messages.py`」，并新增 `playground/` 行；该文档其余部分复核后与源码一致，未改。对 `austere/`、`README.md`、`AGENTS.md`、`CLAUDE.md`、`doc/*.md`（排除本台账与 `doc/reduce_approval/`、`doc/provider_adapters_multimodal/` 两份历史记录）做全量 `tests/...py` 引用可解析性扫描：11 条引用全部命中真实文件，2 条报警经核实是英文散文（`austere/tui/input_app.py` 的 "in tests/headless"、`doc/agent_reference.md` 的 "project tests/builds"），不是路径。
- 最终结构自检：`tests/` 顶层只有 `__init__.py`、`conftest.py` 与 7 个目录（`api`/`app`/`core`/`helpers`/`integration`/`playground`/`tui`）；连同 `core/` 下的 10 个模块目录在内，17 个子目录全部有 `__init__.py`；无 800 行以上测试文件；全仓 3 个 `conftest.py`；无 `m0`/`m1`/`_v2`/`phase` 等历史阶段命名文件；无临时脚本、manifest 或调试文件残留（等价性脚本与 cwd 探针全部写在 `/tmp` 下，跑完即删）。
- 独立验证：9 个新 TUI 文件均单独收集和执行通过——9 / 5 / 12 / 21 / 3 / 5 / 6 / 11 / 12，合计 84 项；重命名后的 `test_filesystem_toolset.py` 单独执行 `2 passed`。
- 联合验证：`tests/tui` `576 passed, 3 skipped`；`tests/core/tools` + `tests/integration` `733 passed`；阶段 10B 那条失败复现路径（git 文件排在 integration 之前的同一次会话）`64 passed`。
- 全仓验证：`2306 passed, 3 skipped`，共收集 2309 项。
- 静态检查：`uv run ruff check .` 通过；Ruff 自动修复 184 处，全部是删除 9 个新文件从原 import 块继承的冗余 import 以及重排 import 顺序。
- 产品源码改动：无（`git diff -- austere/` 为空）。
- 偏差：无归属、命名或范围偏差。计划里没有预见到 cwd 探针需要 `-s` 与 `logfinish` 才可信，这部分过程与结论已按上文记入。
- 遗留风险：本阶段与整个迁移都在 macOS 上完成，全仓 3 个既有平台 skip（`tests/tui/test_clipboard.py` 的 Windows PowerShell 剪贴板控制流，2 个测试 3 项）以及各阶段记录的 `win32` / `nt` / `darwin` 条件分支未在对应平台复验。

## 迁移总收尾

阶段 0–12 全部完成。以下是迁移结束时的事实快照，供后续维护者据此判断新测试该放哪里。

### 最终结构与规模

```text
tests/                     2309 items / 232 个测试文件
├── api/                     38 items /  4 文件   公共 SDK（自带 conftest.py）
├── app/                    483 items / 50 文件   CLI、REPL、runtime 装配、session、views、settings
├── core/
│   ├── artifacts/            2 items /  1 文件
│   ├── context/             93 items / 13 文件
│   ├── instructions/        17 items /  1 文件
│   ├── llm/                103 items / 18 文件
│   ├── orchestration/       85 items / 14 文件
│   ├── persistence/         84 items / 16 文件
│   ├── prompts/             21 items /  2 文件
│   ├── resources/           49 items /  4 文件
│   ├── skills/              22 items /  1 文件
│   └── tools/              718 items / 51 文件
├── integration/             15 items /  2 文件   跨包契约与端到端
├── tui/                    579 items / 55 文件   （自带 conftest.py）
├── helpers/                 —— 31 个共享 helper 模块（全部 ≥2 消费者）
├── playground/              —— 2 个交互式脚本，pytest 不收集
├── __init__.py
└── conftest.py              全局 HOME 隔离入口
```

最大测试文件 736 行，全部低于 800 行审查阈值。

> 以上是 2026-08-10 迁移收尾时的快照，不是当前状态。收尾之后的功能提交带来的变化记在
> 「收尾后的偏移」一节。

### 隐式继承面（新增测试时必须知道）

- `tests/conftest.py`：`isolate_home` autouse（改写 `HOME` / `USERPROFILE`，防止写进真实 `~/.austere`）与 `create_symlink` fixture，作用于**全部**测试。
- `tests/tui/conftest.py`：`reset_v2_display`、`in_memory_input_history` 两个 autouse，`recording_console` 按需 fixture，以及 Windows 控制台 skip 名单（按测试名匹配，16 个名字全部来自 `test_input_app_*.py`）。放进 `tests/tui/` 的新文件自动落入其作用域。
- `tests/api/conftest.py`：`isolate_default_settings_path` autouse（monkeypatch `DEFAULT_SETTINGS_PATH` + 设 dummy `DEEPSEEK_API_KEY`）。放进 `tests/api/` 的新文件自动获得它。
- 其余目录**没有**目录级 conftest，这是刻意的：阶段 9 / 10E 都曾评估过用 conftest 收敛重复 fixture，结论是那会改变目录内既有文件的隔离语义。
- `tests.helpers.*` 之所以可导入，是因为 `pyproject.toml` 的 `[tool.pytest.ini_options] pythonpath = ["."]`；`tests/playground/` 的脚本不经 pytest 运行，因此必须用 `python -m tests.playground.<name>` 而不是 `python tests/playground/<name>.py`。

### 刻意保留的同体重复（不要「顺手去重」）

| 定义 | 份数 | 位置 |
|---|---:|---|
| `reset_bash_server_state` | 15（2 种实现） | `tests/core/tools/test_bash_*.py` 7 份、`test_sandbox_*.py` 8 份 |
| `clean_env` | 3 | `tests/app/test_settings_{openrouter,provider_resolution,runtime_params}.py` |
| `FinalOnlyLLM` 家族 | 3 同体 + 1 异体 | `helpers/runtime.py`、`app/test_agent_session.py`、`integration/test_layer_boundaries.py`；`helpers/sdk_api.py` 是不同实现 |
| `_encoded_user_message` | 2 | `helpers/rollback.py`、`helpers/sqlite_run_store.py` |
| `_TtyStdin` | 2 | `helpers/tui_approval.py`、`tui/test_input_app_keys_escape.py` |
| `_MARGIN` | 多份 | `tui/test_layout.py`、`test_renderer_replay_*.py` 等各自定义 |

理由统一：这些重复各自服务互不相交的消费簇，合并会让不相干的测试文件互相耦合；其中 fixture 类（`clean_env`、`reset_bash_server_state`）一旦改成跨模块 import，Ruff 的 F401 会删掉 import 并**静默失去隔离**——阶段 9 与 10E 都验证过这个陷阱。

### 新增测试的落位规则（迁移确立的口径）

1. 按**主要被测行为**归属，而不是按 import 了哪些模块；跨包契约与端到端进 `tests/integration/`。
2. 文件名指向被测符号或行为簇，不带历史阶段/版本前缀。
3. 单个文件超过约 800 行就要拆，或在本台账里写明保持内聚的理由。
4. 只有存在 ≥2 个稳定消费者时才把 helper 提进 `tests/helpers/`；场景型 fake 留在使用它的测试文件里。
5. 不要让一个测试模块 import 另一个测试模块。
6. 不要引入跨测试共享的可变状态；改全局状态一律走 `monkeypatch` 或 `try/finally` 配对（包括进程 cwd——阶段 12 刚为此付过账）。

### 未覆盖的验证

整个迁移在 macOS 上完成。全仓 3 个平台 skip 与各阶段记录的 `win32` / `os.name == "nt"` / `darwin` 条件分支、无 sandbox backend 主机与无 git 主机的 skip 路径，均未在对应平台复验。

### 收尾后的偏移（2026-08-12 复核）

迁移收尾（a96a5a38）之后的功能提交没有回写本台账，复核结果如下：

- 测试文件数 232 → 236，新增 4 个全部落位正确，没有产生放错目录的文件：
  `tests/app/test_interactions.py`、`tests/app/test_subagent_budget_reminders.py`、
  `tests/core/llm/test_chat_completions_stream.py`、`tests/tui/test_tool_renderers_git.py`。
  items 数随之增长，本节不再给具体数字——以 `uv run pytest --collect-only -q` 为准。
- **落位规则第 3 条已被打破**：`tests/app/test_subagent_executor.py` 增长到 967 行，超过
  800 行阈值，且台账中没有保持内聚的理由。这是待偿的拆分账，不是获批的例外；次大文件
  `tests/app/test_runtime_recovery_batch_controls.py` 749 行仍在阈值内。
- 其余规则复核通过：无测试模块互导，`tests/helpers/` 的 31 个模块仍全部 ≥2 个消费者，
  无进程 cwd 泄漏。`conftest.py` 的**数量**仍是 3 个，但 `tests/tui/conftest.py` 的内容在
  2b1d2053 中改过——autouse 的 `reset_v2_display` 现在在 `reset_event_stream_v2()` 之外
  另做 `v2_display.reset_display()` 全量拆除（turn 边界保留 transcript tail，测试之间不能
  保留），下一节「隐式继承面」列的 fixture 名单不受影响。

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