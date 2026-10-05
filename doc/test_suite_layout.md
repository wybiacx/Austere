# 测试套件布局与归属

`tests/` 的目录决策、归属口径和隐式继承面。目的只有一个：新增或移动测试时，
知道它该落在哪里、会自动继承什么、哪些看起来该去重的东西不能去重。

> 这份文档原是模块化迁移的长期台账（阶段 0–12，2026-08-10 收尾于 `a96a5a38`）。
> 迁移已完成，逐阶段的基线、node ID 等价性核对和执行记录已从本文档删除；需要时查
> git 历史。保留下来的是迁移**确立的规则**和它踩出来的坑。

## 目录结构

```text
tests/
├── api/          # 公共 SDK（austere.ask / austere.Client）；自带 conftest.py
├── app/          # CLI、REPL、runtime 装配、session、views、settings
├── core/
│   ├── artifacts/  context/  instructions/  llm/  orchestration/
│   └── persistence/  prompts/  resources/  skills/  tools/
├── integration/  # 跨包契约与端到端
├── tui/          # 自带 conftest.py
├── helpers/      # 多消费者共享的无状态测试基建
├── playground/   # 交互式脚本，非测试；pytest 不收集
├── __init__.py
└── conftest.py   # 全局 HOME 隔离入口
```

目录镜像源码的**主要边界**，不机械复制内部层级：`flow/`、`implementations/`、
`providers/` 等在源码里的分层不在测试里复现，更细的被测对象由文件名表达。

`tests/core/runtime/` 刻意不存在：runtime 相关测试的主要被测行为要么在
app runtime/runner，要么在 core orchestration node，不为凑目录名强行迁入。

## 新增测试的落位规则

1. 按**主要被测行为**归属，而不是按 import 了哪些模块；跨包契约与端到端进
   `tests/integration/`。
2. 文件名指向被测符号或行为簇，不带历史阶段/版本前缀。
3. 单个文件超过约 800 行就要拆，或写明保持内聚的理由。
4. 只有存在 ≥2 个稳定消费者时才把 helper 提进 `tests/helpers/`；场景型 fake 留在
   使用它的测试文件里。
5. 不要让一个测试模块 import 另一个测试模块（helper 只从 `tests.helpers.*`
   单向流出）。
6. 不要引入跨测试共享的可变状态；改全局状态一律走 `monkeypatch` 或 `try/finally`
   配对——**包括进程 cwd**。迁移末期在 `test_git_commands.py` 上为此付过账：
   6 处 `os.chdir` 后只恢复到 `tmp_path`、从不恢复原始 cwd，pytest 不会替你兜底，
   后果是收集顺序决定别的测试成败。

## 隐式继承面

- `tests/conftest.py`：`isolate_home` autouse（改写 `HOME` / `USERPROFILE`，防止写进
  真实 `~/.austere`）与 `create_symlink` fixture，作用于**全部**测试。
- `tests/tui/conftest.py`：`reset_v2_display`、`in_memory_input_history` 两个 autouse，
  `recording_console` 按需 fixture，以及 Windows 控制台 skip 名单（**按测试名匹配**，
  改测试名会静默让条目失效）。放进 `tests/tui/` 的新文件自动落入其作用域。
- `tests/api/conftest.py`：`isolate_default_settings_path` autouse（monkeypatch
  `DEFAULT_SETTINGS_PATH` + 设 dummy `DEEPSEEK_API_KEY`）。
- 其余目录**没有**目录级 conftest，这是刻意的：迁移期两次评估过用 conftest 收敛
  重复 fixture，结论都是那会改变目录内既有文件的隔离语义。
- `tests.helpers.*` 可导入靠的是 `pyproject.toml` 的
  `[tool.pytest.ini_options] pythonpath = ["."]`；`tests/playground/` 的脚本不经
  pytest 运行，必须用 `python -m tests.playground.<name>`，而不是
  `python tests/playground/<name>.py`（Python 3.11+ 把脚本自身目录而非 cwd 放进
  `sys.path[0]`，直接跑会 `ModuleNotFoundError: No module named 'tests'`）。

## 刻意保留的同体重复（不要「顺手去重」）

| 定义 | 位置 |
|---|---|
| `reset_bash_server_state` | `tests/core/tools/test_bash_*.py` 与 `test_sandbox_*.py`，两种实现共十余份 |
| `clean_env` | `tests/app/test_settings_{openrouter,provider_resolution,runtime_params}.py` |
| `FinalOnlyLLM` 家族 | `helpers/runtime.py`、`app/test_agent_session.py`、`integration/test_layer_boundaries.py` 三份同体；`helpers/sdk_api.py` 是不同实现 |
| `_encoded_user_message` | `helpers/rollback.py`、`helpers/sqlite_run_store.py` |
| `_TtyStdin` | `helpers/tui_approval.py`、`tui/test_input_app_keys_escape.py` |
| `_MARGIN` | `tui/test_layout.py`、`test_renderer_replay_*.py` 等各自定义 |

理由统一：这些重复各自服务互不相交的消费簇，合并会让不相干的测试文件互相耦合。
其中 fixture 类（`clean_env`、`reset_bash_server_state`）还有一个额外的坑——一旦改成
跨模块 import，被 import 的 fixture 名在模块体内没有静态引用，Ruff 的 F401 会删掉
import，测试照常通过但**静默失去隔离**。

## 覆盖取舍与删减政策

- 同一逻辑的完整输入/边界矩阵留在主责任层；包装层只保留接线、异常翻译与关键端到端行为。
  例如 compact threshold 的非法值矩阵归 `core/context`，settings/SDK 不重复同一张表。
- 优先删除失效断言、相同路径的重复例、纯调色/固定文案/源码写法约束；主动放弃的约束
  要明确记录，不能称为已有行为测试等价覆盖。文件行数与豁免表不作为 pytest 棘轮。
- schema 结构、风险分类、审批、秘密隔离、原子写与回滚、崩溃恢复、取消/资源释放、
  流重试与 provider 协议属于行为契约。输入相似但实现或状态转换不同，不按名称机械去重。
- 同体函数可能由不同参数覆盖独立行为；mock 只验证接线时也可能有价值。
  不能把参数表改成内部循环、放宽断言或增加 skip 来制造删减与全绿。
- 快照生成确定性不等于历史画面回归。外观变化需要人工对比产物；不强制每个 renderer
  或事件登记展示样本，仍保留正文完整性、截断、复制与交互行为检查。
- Prompt 自动测试验证层组装、工具表面、框架契约和协议标记，不逐句锁定自然语言政策。
  文案是否让模型遵循要求，应通过评审与模型行为评估判断。
- 新增测试前指出它能发现的具体回归与现有覆盖差异。删减后同时报告净代码行、测试函数
  和实际收集用例数，移动与合并不冒充删除；保留 fixture 隔离和平台条件。

## 已知欠账

- `tests/app/test_subagent_executor.py` 967 行，超过落位规则第 3 条的 800 行阈值，
  且没有记录保持内聚的理由。这是待偿的拆分账，不是获批的例外。

## 未覆盖的验证

整个迁移与后续维护都在 macOS 上完成。全仓的平台 skip（`tests/tui/test_clipboard.py`
的 Windows PowerShell 剪贴板控制流）以及散落的 `win32` / `os.name == "nt"` / `darwin`
条件分支、无 sandbox backend 主机与无 git 主机的 skip 路径，均未在对应平台复验。
