# 测试套件布局与归属

`tests/` 的目录归属、隐式继承面与删减政策。用途：新增、合并或删除测试时，知道它该落在哪里、
会自动继承什么、什么可以删、什么必须留。

执行规模见 [AGENTS 验证规范](../AGENTS.md#verification-policy)，发布产物验证见
[CI 文档](gitlab_ci.md)。非 Windows 首次运行全量测试前，按 [Host TS 验证说明](host_protocol.md#host-typescript)
安装固定版本的 TypeScript 检查依赖。Windows 的 Node／TS 外部验证例外及仍须运行的生成检查也以该说明为准。

## 目录结构

```text
tests/
├── api/          # 公共 SDK（austere.ask / austere.Client）；自带 conftest.py
├── host/         # Austere Host 协议；stdio 契约测试启动真实子进程，只替换模型
├── app/          # CLI、REPL、runtime 装配、session、views、settings；自带 conftest.py
├── core/
│   ├── artifacts/  context/  instructions/  llm/  orchestration/
│   ├── persistence/  prompts/  resources/  skills/
│   └── tools/    # 自带 conftest.py
├── integration/  # 跨包契约与端到端
├── tui/          # 自带 conftest.py
├── helpers/      # 多消费者共享的测试基建
├── playground/   # 交互式脚本，非测试；pytest 不收集
├── test_build_wheel.py     # scripts/ 下发布构建 helper
├── test_platform_wheel.py  # scripts/check_platform_wheel 的 wheel 门禁
├── test_project_version.py # scripts/project_version 与 check_version_tag 的版本校验
├── test_fixtures.py        # 全局 fixture 的错误传播与能力跳过
├── __init__.py
└── conftest.py   # 全局 HOME 隔离入口
```

目录镜像源码的主要边界，不复制内部层级；更细的被测对象由文件名表达。

## 新增测试的落位规则

1. 按主要被测行为归属，而不是按 import 了哪些模块；跨包契约与端到端进 `tests/integration/`。
2. 文件名指向被测符号或行为簇，不带历史阶段或版本前缀。
3. 单文件接近或超过约 800 行时复核职责与重复搭建代码；行数只是评审信号，不是棘轮。
4. 只有存在 ≥2 个稳定消费者时才把 helper 提进 `tests/helpers/`；单文件内反复出现的搭建步骤
   提成文件内工厂函数。
5. 测试模块之间不互相 import；helper 只从 `tests.helpers.*` 单向流出。
6. 不引入跨测试共享的可变状态。改全局状态一律走 `monkeypatch`（切换目录用
   `monkeypatch.chdir`）或 `try/finally` 配对。

## 隐式继承面

| conftest | autouse | 按需 fixture / 钩子 |
|---|---|---|
| `tests/conftest.py` | `isolate_home`：改写 `HOME` / `USERPROFILE`，防止写进真实 `~/.austere`，并把导入时已绑定的 `DEFAULT_SETTINGS_PATH` 改指临时 HOME，防止读到真实 `setting.json`；`isolate_display_workspace_root`：每个测试从 cwd 回退开始，防止 CLI 注入的 TUI 路径显示根跨测试泄漏 | `create_symlink`：仅在明确缺少符号链接能力时 skip，其他错误必须失败；`tests/test_fixtures.py` 独立回归这些分支 |
| `tests/api/conftest.py` | `isolate_default_settings_path`：替换 `DEFAULT_SETTINGS_PATH` 并设置 dummy `DEEPSEEK_API_KEY` | — |
| `tests/app/conftest.py` | — | `clean_env`：清掉 resolver 叠加在文件参数上的 provider 环境变量 |
| `tests/core/tools/conftest.py` | — | `reset_bash_server_state`、`reset_sandbox_bash_state`：bash 与 OS sandbox 测试模块的 shell server 状态复位 |
| `tests/core/skills/chrome_screenshot/conftest.py` | — | `screenshot` / `options`：加载独立截图脚本 |
| `tests/tui/conftest.py` | `terminal_environment`（固定 `TERM`）、`reset_v2_display`、`in_memory_input_history` | `recording_console`；`pytest_collection_modifyitems` 在缺少真实 Windows 控制台时按 `item.originalname` 跳过名单中的输入测试 |

- tui 跳过名单按测试函数名匹配：改名、合并或删除名单中的测试时必须同步名单，否则条目静默失效。
- `tests/core/tools` 的 shell 状态 fixture 不是 autouse，消费模块用
  `pytestmark = pytest.mark.usefixtures("<name>")` 显式声明。不要改成跨模块 import fixture：
  fixture 名在模块体内没有静态引用，Ruff F401 会删掉 import，测试照常通过但静默失去隔离。
- 不为消除重复把场景 fixture 提升为 autouse；那会改变目录内其他测试的隔离语义。
- `tests.helpers.*` 可导入依赖 `pyproject.toml` 的 `[tool.pytest.ini_options] pythonpath = ["."]`。
  `tests/playground/` 的脚本用 `python -m tests.playground.<name>` 运行；
  `tests/tui/test_keyboard_protocol_pty.py` 以子进程方式调用其中的 `keyboard_probe`。

## 删减与保留政策

**行为契约，只合并不删除**：schema 与协议结构、风险分类与审批、秘密隔离、沙箱边界、原子写与
回滚、崩溃恢复、取消与资源释放、流重试、provider 协议。输入相似但实现或状态转换不同的测试，
不按名称或形状机械去重。

**Prompt 与文案**：prompt、项目指令、技能正文、工具描述和子 agent 指导不做自然语言整句匹配。
保留层的拼装与顺序、节标题、工具名与参数名、协议标记、环境块的 `key: value` 事实行、
秘密与真实路径不得出现的检查。内容随平台、能力或注册表切换时，用该变体特有的技术标记
（工具名、URI、版本号）验证门控；没有技术标记可用时，每个变体只保留一个最短标记。
文案是否让模型遵循要求，靠评审与模型行为评估判断。

**矩阵归属**：同一逻辑的完整输入或边界矩阵留在实现它的主责任层。包装层只保留一个代表例、
包装层自己的分支（如钳制、缺省值、异常翻译）和接线断言，并用注释指向主责任层的矩阵。

**合并**：同一文件内结构相同、只差字面量的测试改为 `@pytest.mark.parametrize`，用 `ids`
保留可读的用例名。不把参数表改写成测试内部循环。

**删除窄回归测试**：同时满足两条才删：覆盖率显示它没有独占的源码行；人工确认同文件或同模块中
更通用的测试确实断言了同一行为，而不只是执行了同一段代码。确认不了就保留。

**禁止**：为凑删减或全绿而放宽断言、新增 skip、删除平台条件或 fixture 隔离。

**报告**：每次删减分别报告净代码行、测试函数数和实际收集用例数；合并与移动不算删除。
主动放弃的约束要在提交说明中列出，不能称为已有行为测试等价覆盖。

## 覆盖率护栏

项目不把覆盖率工具列为依赖，需要时临时启用，不改 `pyproject.toml` 和 `uv.lock`：

```bash
COVERAGE_FILE=/tmp/austere-cov/base.cov uv run --with pytest-cov pytest -q \
  --cov=austere --cov-branch --cov-context=test --cov-report=
```

`COVERAGE_FILE` 必须指向工作区外，否则会在仓库根生成 `.coverage`。`--cov-context=test` 记录
每行由哪些测试覆盖，用来判断某个测试有没有独占覆盖；它会明显拖慢全量运行，只在删减前后各跑一次。
覆盖率只证明代码被执行过，不证明行为被断言过。

## 未覆盖的验证

macOS 上的通过不能证明所有平台行为。每次改动需报告实际平台、通过范围和 skip 原因，尤其是
Windows 剪贴板与控制台、symlink 权限、无 sandbox backend 或无 git 的环境；mock 与条件跳过
不是实机验证。依赖真实 PTY 或终端复用器的测试（`test_fullscreen_pty.py`、
`test_keyboard_protocol_pty.py`、`test_osc52_multiplexers.py`）在受限沙箱内会失败，需要在
沙箱外运行。当前 CI 配置的范围见 [CI 文档](gitlab_ci.md#覆盖范围)；配置了某个平台不等于本次流水线
已运行通过。
