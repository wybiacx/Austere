# 测试套件布局与归属

`tests/` 的目录决策、归属口径和隐式继承面。目的只有一个：新增或移动测试时，
知道它该落在哪里、会自动继承什么、哪些看起来该去重的东西不能去重。

执行规模见 [AGENTS 验证规范](../AGENTS.md#verification-policy)，发布产物验证见
[CI 文档](gitlab_ci.md)。本页保留当前归属与隔离规则，迁移过程和当时基线查 git 历史。
首次运行全量测试前，按 [Host TS 验证说明](host_protocol.md#host-typescript)安装固定版本的 TypeScript 检查依赖。

## 目录结构

```text
tests/
├── api/          # 公共 SDK（austere.ask / austere.Client）；自带 conftest.py
├── host/         # Austere Host 协议；stdio 契约测试启动真实子进程，只替换模型
├── app/          # CLI、REPL、runtime 装配、session、views、settings
├── core/
│   ├── artifacts/  context/  instructions/  llm/  orchestration/
│   └── persistence/  prompts/  resources/  skills/  tools/
├── integration/  # 跨包契约与端到端
├── tui/          # 自带 conftest.py
├── helpers/      # 多消费者共享的无状态测试基建
├── playground/   # 交互式脚本，非测试；pytest 不收集
├── test_build_wheel.py  # scripts/ 下发布构建 helper 的测试
├── test_fixtures.py     # 全局 fixture 的错误传播与能力跳过回归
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
3. 单文件接近或超过约 800 行时复核职责，必要时拆分；保持大文件需说明内聚理由，不设机械行数棘轮。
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
  符号链接仅在明确缺少能力时跳过：`NotImplementedError`、`ENOSYS`、`ENOTSUP/EOPNOTSUPP`
  或 Windows 权限错误 `1314`；已存在路径、缺失父目录、普通权限和 I/O 错误必须失败。
  `tests/test_fixtures.py` 对这些分支独立回归，不能让意外 skip 把回归测试自身跳过。
- `tests/tui/conftest.py`：`reset_v2_display`、`in_memory_input_history` 两个 autouse，
  `recording_console` 按需 fixture，以及 Windows 控制台 skip 名单（**按测试名匹配**，
  改测试名会静默让条目失效）。放进 `tests/tui/` 的新文件自动落入其作用域。
- `tests/api/conftest.py`：`isolate_default_settings_path` autouse（monkeypatch
  `DEFAULT_SETTINGS_PATH` + 设 dummy `DEEPSEEK_API_KEY`）。
- `tests/core/skills/chrome_screenshot/conftest.py`：按需加载独立截图脚本，提供
  `screenshot` / `options` fixture，仅作用于该技能测试。
- 新增目录级 conftest 前检查继承面；不能仅为消除重复就把场景 fixture 提升为 autouse，
  这会改变目录内原有测试的隔离语义。目录树和 fixture 清单以受版本控制的源码为准，忽略残留缓存目录。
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
  文案是否让模型遵循要求，应通过评审与模型行为评估判断。文件搜索回退指导测试只保留
  工具可用性、参数和 `truncated=true` 等技术标记的约束，已退役解释性英文句子与例子措辞
  的精确匹配；这不等价于证明“只在能力不足时回退”或“不把截断当无匹配”的模型行为。
- 新增测试前指出它能发现的具体回归与现有覆盖差异。删减后同时报告净代码行、测试函数
  和实际收集用例数，移动与合并不冒充删除；保留 fixture 隔离和平台条件。

## 规模检查

按当前文件的职责和消费者复核内聚性，不维护冻结的行数欠账表。
行数只是触发评审的信号；移动或合并测试不等于减少重复覆盖，不能据此弱化隔离与断言。

## 未覆盖的验证

历史迁移的 macOS 验收不能证明所有平台行为。每次改动需报告实际平台、通过范围和 skip 原因，
尤其 Windows 剪贴板、symlink 权限、无 sandbox backend 或无 git 环境；mock 与条件跳过不是实机验证。
当前 CI 配置的范围见 [CI 文档](gitlab_ci.md#覆盖范围)，配置了某个平台也不等于本次流水线已运行通过。
