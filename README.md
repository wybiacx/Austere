<div align="center">

# Austere

**审批 · 回滚 · 恢复 · 计划审阅**<br>
**是运行时契约，不是 UI 功能**

跑在终端里的 LLM agent，也是一个 runtime-first 的 agent 框架。<br>
同一套核心驱动 CLI REPL，也能 headless 嵌入任意 Python 程序。

[Quickstart](#quickstart) · [REPL 命令](#repl-命令) · [配置](#配置) · [Python SDK](#python-sdk) · [架构](#项目结构和架构) · [已知限制](#已知限制)

</div>

<p align="center">
  <img src="doc/assets/readme-demo.svg" width="840" alt="Austere REPL：只读工具压缩成单行 2b tally 免审批执行；Bash 执行块以 ● 头 + 命令 + ⎿ 输出尾呈现失败态；assistant 文本带 ● 项目符号；update_file 停在审批面板，行号 diff 与 approve/cancel 菜单等待人工决定">
</p>

## 运行时契约

- **Plan mode** — 普通对话即 ReAct；`/plan <task>` 或 agent 自主进入持久的只读规划模式，模型用 `write_plan`/`update_plan` 在本次规划会话的命名计划文件（`austere://plans/<name>.md`）中起草与增量修订，再以无参 `exit_plan_mode` 提交，**计划审阅就是该工具调用的审批**（审批面板展示计划文件内容；批准即执行、附反馈否决即修订文件；会话文件指针保证新会话在成功 write_plan 之前无法提交任何既存内容），裸 `/plan` 退出。
- **逐命令审批** — 写文件 / 执行命令 / 网络默认人工审批；三档审批模式（manual / auto edits / auto）随时切换，auto edits 档对 shell 命令做 LLM 安全审查（manual 档不做审查，未被你显式记忆的命令一律人工审批）。
- **可回滚** — first-party 文件写入记录可逆 mutation，`/rollback` 精确还原；其余副作用如实警告，不假装可逆。
- **可恢复** — run 默认持久化到 SQLite，node-boundary 粒度 `--resume`；工具调用 journal 保证崩溃后不盲目重试。
- **工具开箱即用** — 内建 filesystem / git（只读）/ bash·shell / web_search·web_fetch / skill / task / plan 工具；外部 MCP 按需显式追加。
- **只读探索子 agent** — `explore` 把大范围侦察外包给复用同一套 runtime 的只读子 agent（无写/执行/联网，无人类信道），主 agent 只收结论；交互式终端下默认后台并行、完成时主动通知。
- **Python SDK** — `austere.ask()` / `Client` headless 嵌入，与 CLI 走同一套 runtime 与策略。

## Quickstart

需要 Python ≥ 3.12 和 [uv](https://docs.astral.sh/uv/)。推荐先在仓库目录同步依赖，再切到目标项目目录启动。

### 1. 安装 uv

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# 或 brew install uv

# Windows PowerShell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

其他安装方式见 [uv installation](https://docs.astral.sh/uv/getting-started/installation/)。

### 2. 安装项目依赖

在 Austere 仓库目录执行：

```bash
uv sync
```

这会创建 `.venv` 并安装 `austere` console script。可以不激活虚拟环境，直接用 `uv run ...`。

### 3. 配置 API key

Austere 启动时读取**当前工作目录**下的 `.env`，且 `.env` 中的同名变量优先级高于系统环境变量。`.env` 只用于 **API key 和 base_url**；模型参数（推理强度、thinking、max_tokens 等）请在 `~/.austere/setting.json` 配置（见 [配置](#配置)），参数类环境变量已废除。

```dotenv
DEEPSEEK_API_KEY=sk-...
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1

# 其他 provider 的 key / base_url：
# OPENROUTER_API_KEY=sk-or-...
# ANTHROPIC_API_KEY=sk-ant-...
# OPENAI_API_KEY=sk-...
```

也可以直接设置 shell 环境变量（如 `export DEEPSEEK_API_KEY=sk-...`）。

### 4. 启动

当前 shell 的工作目录会作为 host 工具模式的默认 workspace。想让 agent 操作哪个项目，就在那个项目目录启动：

```bash
cd path/to/your/project
austere
```

没有激活 `.venv` 时，用 `--project` 指向 Austere 仓库（workspace 仍是当前目录）：

```bash
cd path/to/your/project
uv run --project path/to/Austere austere
```

启动后直接对话，`/help` 看所有命令，`/exit` 退出。启动时会把当前工作目录、workspace、OS/Python、日期时区、工具模式等稳定环境说明，以及 workspace 中的 `AGENTS.md` 项目指令注入到 system prompt；只有实际启用 bash/shell 工具时才注入 shell env 策略，环境变量值和 API key 值不会注入。默认不启动 MCP server，只有显式传 `--mcp-config` 才加载外部 MCP 工具。

## REPL 命令

| 命令 | 作用 |
|---|---|
| `/help` | 显示所有命令 |
| `/messages` | 打印 memory 中的消息条目 |
| `/clear` | 清空对话，开新 run |
| `/attach <path>` | 暂存一张图片附件，随下一条普通输入或 `/plan` 发送；输入框内 `Alt+V` / `Ctrl+V` 可直接读取系统剪贴板 |
| `/stats` | 当前 run / step / token 统计 |
| `/compact` | 分级压缩：先淘汰陈旧大工具结果，仍超阈值才用 LLM 全量压缩（预算内则报告后跳过）；`/compact force` 跳过分级直接全量压缩 |
| `/summary` | 打印最近一次 summary |
| `@planner <task>`, `/plan <task>` | 进入持久 plan mode（跨轮生效），计划起草在本会话的 `austere://plans/<name>.md`，必要时通过 `ask_user_question` 请求决策，经 `exit_plan_mode` 审批后执行；裸 `/plan` 退出 |
| `/tools` | 列出可用工具 |
| `/skill [list\|reload\|<name> [task]]` | 列出 / 重新扫描 / 加载 skill 指令手册 |
| `/save` | 把当前 run 写到磁盘快照 |
| `/runs` | 列出最近的已保存 run 快照 |
| `/checkpoints` | 列出当前 run 可回滚的 checkpoint |
| `/rollback [ID\|--last-turn] [--force]` | 预览并回滚到指定 checkpoint |
| `/resume [ID\|latest]` | 无参数时先继续当前可执行 run，否则选择 workspace 内可恢复 saved run |
| `/delete-run <ID>` | 删除指定 run 快照 |
| `/prune-runs --done` | 删除所有已完成 run 快照 |
| `/approval` | 循环切换 manual / auto edits / auto 审批模式 |
| `/exit`, `/quit` | 退出 |

交互细节：

- `Shift+Tab` 与 `/approval` 等价，循环切换审批模式；切换后若覆盖当前调用会自动批准。
- manual 档不调用审查模型：除你自己在审批面板上选 `remember` 记下的 bash 前缀（这类前缀在策略层直接判为 allow、不进审批流程，且**所有档位**通用，只有 blocklist 排在它前面），每条 bash/shell 命令都原样弹到你面前。`auto edits` 档自动放行文件读写，并对 bash/shell 命令做一次 LLM 安全审查：判定 safe 的命令一次性放行，uncertain/dangerous 或审查不可用仍走人工审批（dangerous 默认选中 cancel）；审查标准按命令是否实际被 OS 沙盒围栏分 host / 沙盒收窄两档。两档提示词都要求审查模型把 workspace 外读取（包括 `../` 或先切换到 workspace 外再读取）、凭据类文件（`~/.ssh`、`~/.aws`、私钥、`.env` 等）与环境变量 dump 判为至少 uncertain；这是一条模型判断规则而非机械路径保证。safe 自动放行是减少鉴权次数的便利过滤器而非安全边界——它信任审查模型在"拿不准就 uncertain"标准下的判断，逐命令人工审批才是边界。审查模型经 `setting.json` 的 `safety_review` 节配置，未配置回落主模型（见 [`doc/setting_json/README.md`](doc/setting_json/README.md)）。
- 执行中按 `Esc` 停止当前轮：已生成的可见回复保留并标记 interrupted，停在工具调用中时已完成结果保留、剩余调用记为 denied。`Ctrl+L` 清空输入框（不清空对话）。
- 输入框内按左侧 `Alt+V` 或应用能收到的 `Ctrl+V` 读取系统剪贴板：图片（macOS / Linux / Windows）以 `[image #N]` 占位符附加到**当前这条**消息——删除占位符即移除附件，附件只随本条消息发送，走命令或提交失败都不会遗留到下一条；剪贴板是图片文件引用时按路径附加（同 `/attach` 校验），是纯文本时按普通粘贴插入。Windows Terminal 默认截获 `Ctrl+V`，无需修改终端配置，使用左侧 `Alt+V`；这会覆盖输入框原有的 `Alt+V` 向上翻页，翻页仍可使用 `PageUp`。图片上限 10MB。
- 发送后的图片会留在后续轮次的上下文中（模型之后仍能看到，且前缀稳定利于 provider prompt cache 命中），直到自动 compact 把它压缩为引用；历史图片累计超过 12MiB 时从最旧的开始移出上下文，当前这条消息的图片不受影响。
- `@planner` / `/plan` 进入的 plan mode 只暴露 safe / read-only / user-input 工具，仍遵循原始 `PolicySet`；计划正文落在每个规划会话自己的命名计划文件（`austere://plans/<name>.md`，只读资源，仅 `write_plan`/`update_plan` 可写，一个 run 可保留多份命名计划文件，显式复用名字会重写该文件），计划审阅走 `exit_plan_mode` 的工具审批面板（approve / approve + auto-edits / revise / return to user，面板内容即计划文件），规划轮次是普通历史，模式跨轮持续直至批准或裸 `/plan` 退出。详见 [`doc/v2_architecture.md`](doc/v2_architecture.md)。

## 配置

### Provider 和 model

```bash
--provider deepseek|openrouter   # 或 setting.json 的 provider 别名；默认取 active，否则 deepseek
--model <name>                   # 或别名下的 model 别名；默认按 provider / active 选择
```

所有 LLM 参数都在 `~/.austere/setting.json` 配置。文件可选：不存在时使用内置默认——DeepSeek `thinking.type=enabled` + `reasoning_effort=high`；OpenRouter `reasoning.effort=medium`，并按当前 run 自动注入 OpenRouter `session_id`。Anthropic、OpenAI、本地 OpenAI-compatible endpoint 通过 setting alias 配置。**参数类环境变量已废除**，仅保留 API key（鉴权）与相关 `*_BASE_URL`（传输回退）。完整 schema、capabilities、preset 和可直接 `cp` 的模板见 **[`doc/setting_json/`](doc/setting_json/README.md)**。

### 常用 CLI flag

```bash
--tool-mode host|sandbox          # 内建工具模式；默认 Windows host，Linux/macOS sandbox（无后端时降级 host）
--workspace /foo,/bar             # 自定义 workspace（host/sandbox 通用），默认当前目录
--sandbox-writable ~/.gradle,/opt/cache # sandbox 模式额外可写目录（逗号分隔，仅 sandbox 生效）
--mcp-config config/mcp.local.json # 追加外部 MCP（stdio + streamable-http + SSE）
--no-memory                       # 关闭 austere://memory 资源与 memory 指令注入
--no-auto-plan                    # 关闭 agent 经 enter_plan_mode 自主进入 plan 模式（/plan、@planner 不受影响）
--no-auto-wake                    # 关闭后台任务退出时自动唤醒 agent（完成通知改由下次用户消息/工具批送达）
--token-budget <TOKENS>           # 触发 compact 的 token 预算；DeepSeek / Anthropic 默认 1M，其它默认 200K
--compact-threshold 0.9           # 达到 budget 的多少比例触发
--max-steps <N>                   # 可选调试保护：单轮自动执行节点预算
--minimal-env --env-allow PATH    # bash/shell 工具只透传白名单 env
--run-store sqlite|memory         # 默认 sqlite（磁盘持久化）；memory 不写磁盘
--run-store-path ~/.austere       # run store 目录；sqlite 根索引写 runs.sqlite3
--resume [RUN_ID]                 # 加载 run；可执行时继续，waiting 时等待输入
```

### 默认工具

host 模式默认启用：

- **filesystem** — read / write / update / find / list / grep / file_info。path 参数支持绝对路径、相对第一个 workspace 的路径和 `austere://` resource URI；`write_file` / `update_file` 属于 `WRITES_FS`，需审批并记录可 rollback 的 workspace mutation。
- **git（只读）** — `git_status` / `git_log` / `git_diff` / `git_show` / `git_refs`。
- **执行** — POSIX `bash` / Windows `shell`，支持 `run_in_background` 与配套 `*_output` / `*_kill`；后台任务退出会主动通知模型（不必轮询 `*_output`），REPL 空闲时还会自动唤醒 agent，`--no-auto-wake` 可关。
- **web / skill / task** — `web_search` 显式联网搜索、`web_fetch` 抓取单个 HTTP(S) URL 转 Markdown（均 `NETWORK`，默认需审批）；按需加载 skill 指令手册；每 run 任务列表。
- **子 agent** — `explore` 派生只读探索子 agent：完整 headless runtime + 只读工具面（`SAFE`/`READS_FS`）+ 无人类信道，超时也带部分结果回流；答案落只读的 `austere://subagent/<task-id>.md`。交互式 tty 下默认后台派生（可并行，完成后主动通知，`subagent_kill` 终止），headless / 管道输入默认同步。模型与预算见 setting.json 的 `subagent` 段。
- **plan** — `enter_plan_mode`（agent 自主进入，`--no-auto-plan` 可关）与 plan 模式专属的 `write_plan` / `update_plan` / `exit_plan_mode`：在 `austere://plans/<name>.md` 起草修订计划并经审批出口提交，普通 ReAct 上下文不会列出后三者。

`WRITES_FS` / `RUNS_CODE` / `NETWORK` / `DANGEROUS` 默认人工审批。bash sandbox 使用 OS 沙箱（macOS Seatbelt / Linux bubblewrap）：workspace + `/tmp` + `/var/tmp`（macOS 另含每用户 Darwin 临时/缓存目录）可写、其余只读；额外可写目录经 setting.json `sandbox.writable` 或 `--sandbox-writable` 配置（按 workspace root 对待，启动时 fail-closed 校验）。HOME 采用「读真实、写沙箱」策略——可读到宿主真实的 git/cargo/rustup 等配置，写入仍被拦在沙箱内（npm/yarn 缓存经 `npm_config_cache`/`YARN_CACHE_FOLDER` 重定向到 runtime 目录，故装包可在沙箱内跑）；网络不隔离（本地 127.0.0.1 服务与外部主机都可达，受控网络留待后续）；显式 `--tool-mode sandbox` 在无可用后端的主机上直接退出（fail-closed，不静默降级），只有 Linux/macOS 的隐式默认才会打印提示后降级 host。Windows `shell` 只支持 host 模式。helper builtins（`calculator`、`get_current_time`、`text_count`、`regex_match`、`json_parse`、`date_math`、`hash_text`）保留实现但不进默认工具集，需要时在代码中显式 `build_local_provider(enabled_tools=...)`。

> 命令 blocklist **不是安全边界**。host 模式没有 OS 隔离，真正的防线是逐条人工审批。

工具/MCP/审批/预览的完整行为见 [`doc/agent_reference.md`](doc/agent_reference.md) 与 [`doc/v2_architecture.md`](doc/v2_architecture.md)。

### Memory

默认开启跨 run 的 Markdown memory（`~/.austere/memory/`，分 `global/` 与 `projects/<workspace_id>/`），模型经 `austere://memory/` 资源 + filesystem 工具读写，并把 memory 根/索引/使用规则注入 system prompt；`--no-memory` 可关。机制见 [`doc/agent_reference.md`](doc/agent_reference.md#memory)。

### Run 持久化

默认 SQLite：根 `~/.austere/runs.sqlite3` 只是索引，真实数据在 `~/.austere/runs/<run_id>/`，大 artifact 内容走内容寻址存储。resume 是 node-boundary 粒度；保存时记录 cwd / workspace / 工具模式，`--resume` / `/resume latest` 优先匹配当前 workspace。工具调用 journal、rollback checkpoint 和 waiting-human pause 等细节见 [`doc/agent_reference.md`](doc/agent_reference.md) 与 [`doc/v2_architecture.md`](doc/v2_architecture.md)。

## Python SDK

Headless 嵌入优先使用公共 SDK，不需手动装配 runtime / session / policy / run store：

```python
import austere

result = await austere.ask(
    "帮我分析这个项目",
    workspace="./my-project",
    provider="deepseek",
    llm_options={"reasoning_effort": "high"},
)
print(result.answer)

# 多轮复用同一个 run / memory：
async with austere.Client(workspace="./my-project", provider="deepseek") as client:
    first = await client.ask("分析项目结构")
    second = await client.ask("继续看测试覆盖")
```

SDK 默认不加载 `.env`（需要时传 `env_file=".env"`），但默认读取 `~/.austere/setting.json`（`read_settings=False` 关闭，`settings_file=...` 重定向）。`provider` 默认 `None`（跟随 `active`，否则 deepseek），`compact_threshold` 默认 `None`（跟随文件，否则 0.9），`approval` 默认 `"manual"`（不做 LLM 审查，需要审批的工具落到 deny port 一律被拒，因此默认档下 bash/shell **除命中工作区已记忆前缀的以外一条都跑不了**——`AgentRuntimeV2` 无论有无 TUI 都会加载工作区的 `.austere/bash_approval_prefixes.local.json`；要让 headless 执行命令得显式传 `"auto_edits"`——该档下 LLM 审查判定 safe 的命令可无人值守执行——或 `"auto"` 全放开）。可选 `sandbox_writable=[...]`（sandbox 模式额外可写目录，`None` 跟随文件）与 `tool_selection=ToolSelection(...)`（按工具名或风险级白/黑名单）在 listing 层裁剪工具面——被裁掉的工具不进 LLM 列表；无人值守场景常用它去掉 `ask_user_question`（`USER_INPUT` 风险即使 `approval="auto"` 也不跳过，留着会让 run 卡住）。result types（`AskResult` / `SDKMessage` / `SDKToolCall` / `SDKArtifact` / `SDKUsage`）与错误类型见 [`doc/agent_reference.md`](doc/agent_reference.md#sdk-api)。

## 构建平台 wheel

发布包用 Cython 把核心实现编译为平台扩展，只发布 platform wheel。推荐用仓库脚本（会清理旧产物、`uv build --wheel`、再验证 wheel 内容）：

```bash
uv run python scripts/build_wheel.py            # 产物写入 dist/
uv run python scripts/build_wheel.py --out-dir build/wheel-check   # 临时验证
uv run python scripts/clean_build.py [--include-dist] [--dry-run]  # 清理
```

裸 `uv build --wheel` 不触发 Cython（产物是纯 Python wheel）。打包细节、保留 `.py` 的文件规则、CI 验收见 [`doc/agent_reference.md`](doc/agent_reference.md#build-and-release)。

## 开发

```bash
uv run pytest                          # 全套
uv run pytest tests/tui                # 仅 TUI
uv run pytest tests/core/orchestration/test_graph_engine.py  # 单文件
uv run pytest -k views                 # 按关键字
uv run python -m tests.playground.react_playground  # 交互式 ReAct playground
uv run ruff check . && uv run ruff format .
```

`integration` marker 标记调用真实 DeepSeek API 的测试（需要 `DEEPSEEK_API_KEY`）。

## 项目结构和架构

```text
austere/
├─ core/   纯运行时：runtime · orchestration · context · llm · tools · persistence · agents · skills
├─ api/    公共 Python SDK 边界：austere.ask / austere.Client
├─ app/    装配与会话协议：CLI · REPL · runners · AgentSession / RunEventSink / UserInteractionPort
└─ tui/    终端适配器：Rich + prompt_toolkit，只消费 view models 与事件
```

除 CLI 入口 `austere/app/cli.py` 构造 `TerminalAdapter` 外，app 层不 import `tui`，所以 headless / Web / SDK 嵌入都可复用同一份 `app`。

详细文档：

- [`AGENTS.md`](AGENTS.md) — always-injected repository constraints
- [`doc/v2_architecture.md`](doc/v2_architecture.md) — 分层、数据流与关键机制详解
- [`doc/v2_current_structure.md`](doc/v2_current_structure.md) — 代码目录索引
- [`doc/v2_direction.md`](doc/v2_direction.md) — 设计方向与里程碑
- [`doc/agent_reference.md`](doc/agent_reference.md) — 环境/LLM/SDK/构建/持久化/工具/memory 细节
- [`doc/setting_json/`](doc/setting_json/README.md) — `setting.json` LLM 配置写法与示例

## 已知限制

- resume 是 node-boundary 粒度，不保证 LLM stream 中途恢复；ReAct 普通回复后的 waiting-human pause 需要下一条普通用户消息继续。headless 场景用户问题默认 denied、plan review 默认 denied（未审阅的计划不执行，plan 模式保持激活）。
- rollback 只能精确撤销 first-party filesystem `write_file` / `update_file` 的 workspace mutation；执行命令、网络、危险工具或第三方写入只提示为 unknown side effects。
- 工具调用 journal 能区分未开始 / 已完成未写入 memory / 已开始结果未知的调用，避免自动重试 unknown 调用，但不保证外部副作用 exactly-once。
- bash sandbox 通过 OS 沙箱（macOS Seatbelt / Linux bubblewrap）限制写入范围（workspace + runtime 目录 + `/tmp` + `/var/tmp`，macOS 另含每用户 Darwin 临时/缓存目录，以及配置的额外可写根），全盘仍可读，HOME 采用「读真实、写沙箱」策略（可读宿主真实 git/cargo/rustup 等配置，写入被拦在沙箱内），网络不隔离（本地 127.0.0.1 与外部均可达），也不做 execution workspace 路径守卫；host 模式无 OS 隔离，安全依赖人工审批。Windows `shell` 只支持 host 模式。
- 执行工具没有安全边界：不可信任务请使用 sandbox 模式并保持人工审批。
