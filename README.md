# Austere

一个跑在终端里的 LLM agent CLI，也是一个 runtime-first 的 agent 框架。CLI 模式开箱即用：DeepSeek/OpenRouter/本地模型 + plannable ReAct + 内建 safe / filesystem / git（只读）/ 平台执行工具；需要外部 MCP 时再显式追加 server。普通对话仍是 ReAct 体验，也可以用 `@planner` / `/plan` 先让 planner 子图产出计划、人工审阅后再执行。同一套核心也可以 headless 嵌入到任意 Python 程序，不强制依赖终端。

```bash
$ cd path/to/your/project    # 当前目录会成为内建工具的 workspace
$ austere

▎ austere
▎ deepseek-v4-pro · high

/help for commands · /exit to quit · shift+tab approval · ctrl+l clears input
────────────────────────────────────────────────────────────────

› 帮我算一下 23 * 47

1081

› /exit
Goodbye. Current run id: 5e8c…
You can resume this run with: austere --resume 5e8c…
```

> 实际终端中，`▎` 是暖色 accent（跟提示符 `›` 同色），title 加粗，meta 和 hint 走 muted 灰，下方横线是 prompt 自带的输入分隔。

## Quickstart

需要 Python ≥ 3.12 和 [uv](https://docs.astral.sh/uv/)。推荐先在仓库目录同步依赖，再切到你想让 agent 操作的项目目录启动。

### 1. 安装 uv

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# 或者 macOS 用 brew
brew install uv
```

```powershell
# Windows PowerShell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

其他安装方式见 [uv installation](https://docs.astral.sh/uv/getting-started/installation/)。

### 2. 安装项目依赖

进入 Austere 仓库目录：

```bash
uv sync
```

这会创建 `.venv` 并安装 `austere` console script。可以不激活虚拟环境，直接用 `uv run ...`；如果要手动激活：

```bash
# macOS / Linux
source .venv/bin/activate
```

```powershell
# Windows PowerShell
.venv\Scripts\Activate.ps1
```

如果 PowerShell 拦截脚本执行，可以对当前用户放开本地脚本策略后重新打开终端：

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

### 3. 配置 API key

Austere 启动时会读取**当前工作目录**下的 `.env`，且 `.env` 中的同名变量优先级高于系统环境变量。最简单的方式是在启动目录创建 `.env`：

`.env` 只用于 **API key 和 base_url**;模型参数(推理强度、thinking、max_tokens 等)
请在 `~/.austere/setting.json` 里配置(见下文「setting.json」),参数类环境变量已废除。

```dotenv
DEEPSEEK_API_KEY=sk-...
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1

# 其他 provider 的 key / base_url:
# OPENROUTER_API_KEY=sk-or-...
# ANTHROPIC_API_KEY=sk-ant-...
# OPENAI_API_KEY=sk-...

# local provider 可选：
LOCAL_BASE_URL=http://127.0.0.1:8000/v1
```

也可以直接设置 shell 环境变量：

```bash
# macOS / Linux
export DEEPSEEK_API_KEY=sk-...
```

```powershell
# Windows PowerShell，当前窗口临时生效
$env:DEEPSEEK_API_KEY = "sk-..."
```

写入 Windows 用户级环境变量后，需要重新打开 PowerShell：

```powershell
[Environment]::SetEnvironmentVariable("DEEPSEEK_API_KEY", "sk-...", "User")
```

### 4. 启动

当前 shell 的工作目录会作为 host 工具模式的默认 workspace。想让 agent 操作哪个项目，就在那个项目目录启动：

```bash
cd path/to/your/project
austere
```

没有激活 `.venv`，并且已经切到目标项目目录时，用 `--project` 指向 Austere 仓库：

```bash
cd path/to/your/project                    # 切到想让 agent 操作的目标项目目录
uv run --project path/to/Austere austere   # 用 Austere 仓库的虚拟环境启动，但 workspace 仍是当前目录
```

`--project` 只告诉 uv 使用 Austere 的虚拟环境；当前工作目录仍然是 `path/to/your/project`，所以默认 workspace 仍会是你正在操作的项目目录。

启动后直接对话。`/exit` 退出，`/help` 看所有命令。当前 shell 的工作目录会被传给内建 filesystem / 平台执行工具作为 workspace。
启动时也会把当前工作目录、workspace、OS/Python、当前日期和时区、工具模式等稳定环境说明，以及 workspace 中的 `AGENTS.md` 项目指令注入到 ReAct 和 planner 的 system prompt；只有实际启用 bash/shell 工具时才会注入 shell env 策略，环境变量值和 API key 值不会被注入。

默认不启动 MCP server；只有显式传 `--mcp-config` 时才会额外加载外部 MCP 工具。

## 构建平台 wheel

Austere 发布包使用 Cython 把核心实现编译为平台相关扩展模块，因此发布构建应只生成 platform wheel，不发布 sdist，也不发布 `py3-none-any.whl`。

推荐使用仓库脚本构建：

```bash
uv run python scripts/build_wheel.py
```

该脚本会依次执行：

1. 清理 `build/`、`dist/`、`*.egg-info` 和源码树中 editable 构建遗留的 `*.so` / `*.pyd`
2. 运行 `uv build --wheel --out-dir dist`
3. 运行 `scripts/check_platform_wheel.py dist` 验证 wheel 内容

构建产物会写入 `dist/`，文件名应包含 Python ABI 和平台 tag，例如 `cp312-cp312-macosx_11_0_arm64.whl`，不应是 `py3-none-any.whl`。

临时验证时可以输出到 ignored 的 build 子目录，避免覆盖 `dist/`：

```bash
uv run python scripts/build_wheel.py --out-dir build/wheel-check
```

只清理构建产物：

```bash
uv run python scripts/clean_build.py
```

默认不会删除 `dist/`。如需连发布产物一起清理：

```bash
uv run python scripts/clean_build.py --include-dist
```

查看将删除哪些路径：

```bash
uv run python scripts/clean_build.py --dry-run --include-dist
```

如果直接运行 `uv build --wheel`，不会触发 Cython 编译，产物是纯 Python wheel。
必须通过 `build_wheel.py` 或设置环境变量来生成 Cython 平台 wheel：

```bash
AUSTERE_BUILD_CYTHON=1 uv build --wheel
uv run python scripts/check_platform_wheel.py dist
```

打包规则里保留 `.py` 的文件有两类：所有 `__init__.py`（确保 mypy / IDE / 调试工具能正确识别包结构）以及默认 MCP stdio server 入口模块（需要以 `.py` 形式存在才能被 `python -m` 启动）。其余实现模块编译为平台扩展（`.so` / `.pyd`）。顶层 `austere/__init__.py` 和 `austere/__main__.py` 原本就不在编译 glob 范围下，天然是 `.py`。当前保留源码的 MCP server 包括：

```text
austere/core/mcp/servers/safe_server.py
austere/core/mcp/servers/filesystem_server.py
austere/core/mcp/servers/bash_server.py
austere/core/mcp/servers/shell_server.py
```

远程多平台构建可用 `cibuildwheel`。仓库中的 `.github/workflows/build-wheels.yml` 是 GitHub Actions 示例；如果使用 Gitea Actions 或其他 CI，需要按对应平台改写 release 上传步骤，但仍应复用 `scripts/check_platform_wheel.py` 作为产物验收。

## Python SDK

Headless 嵌入可以直接使用公共 SDK API，不需要手动装配 runtime、frontend、policy 或 run store：

```python
import austere

result = await austere.ask(
    "帮我分析这个项目",
    workspace="./my-project",
    provider="deepseek",
    llm_options={"reasoning_effort": "high"},
)
print(result.answer)
```

多轮调用可以复用同一个 `Client`：

```python
async with austere.Client(workspace="./my-project", provider="deepseek") as client:
    first = await client.ask("分析项目结构")
    second = await client.ask("继续看测试覆盖")
```

SDK 默认不加载 `.env`；如果需要和 CLI 一样从文件加载环境变量，显式传 `env_file=".env"`。**SDK 默认也读取 `~/.austere/setting.json`**（与 CLI 一致，遵循 `active` provider/model、别名、runtime 参数与 capabilities）；传 `read_settings=False` 可关闭，或用 `settings_file="..."` 指向自定义路径。`provider` 默认 `None`（跟随 `active`，否则 deepseek），`compact_threshold` 默认 `None`（跟随文件，否则 0.9）。SDK 可用 `llm_options={...}` 传 provider-specific LLM 参数（优先级高于文件 `params`），例如 OpenAI `{"reasoning_effort": "medium"}` 或 Anthropic `{"output_config": {"effort": "medium"}, "thinking": {"type": "adaptive"}}`。SDK 默认 `approval="deny"`，需要审批的写文件、执行命令、联网等高风险工具会被拒绝；可显式使用 `approval="fs_auto"` 或 `approval="auto"` 放宽。

### Windows 注意事项

Windows host 模式默认启用内建 `safe` / `filesystem` / `git`（只读）/ `shell`。`shell` 会优先使用 PowerShell（`pwsh` 或 `powershell.exe`），找不到时回退到 `cmd.exe`。Windows 不支持 `shell` sandbox；需要隔离不可信任务时应避免在 Windows host shell 中执行。

Windows 上运行测试：

```powershell
uv run pytest
```

如果某个 symlink 相关测试被 skip，通常是因为当前 Windows 没有开启 Developer Mode 或没有管理员权限。

## REPL 命令

| 命令 | 作用 |
|---|---|
| `/help` | 显示所有命令 |
| `/messages` | 打印 memory 中的消息条目 |
| `/clear` | 清空对话，开新 run |
| `/attach <path>` | 暂存一张图片附件，随下一条普通输入或 `/plan` 请求发送 |
| `/stats` | 当前 run / step / token 统计 |
| `/compact` | 下一轮强制 compact（`SummarizeNode` 压缩历史） |
| `/summary` | 打印最近一次 summary |
| `@planner <task>`, `/plan <task>` | 先进入 planner；必要时通过选择题请求用户决策，再生成 Markdown 计划进入审阅；批准后按计划执行，用户回答/拒绝/聊天会回到 planner 修订 |
| `/tools` | 列出可用工具 |
| `/save` | 把当前 run 写到磁盘快照 |
| `/runs` | 列出最近的已保存 run 快照，包含状态、节点、summary、workspace 和坏快照错误 |
| `/checkpoints` | 列出当前 run 可回滚的 checkpoint |
| `/rollback [ID\|--last-turn] [--force]` | 预览并回滚到指定 checkpoint；`--last-turn` 回到最近一轮用户输入前，`--force` 允许覆盖冲突文件 |
| `/resume [ID\|latest]` | 无参数时先继续当前可执行 run，否则选择当前 workspace 的可恢复 saved run；指定 ID/latest 时加载快照并在可执行时继续 |
| `/delete-run <ID>` | 删除指定 run 快照；不接受 `latest` 别名 |
| `/prune-runs --done` | 删除所有已完成 run 快照，保留 waiting / incomplete / corrupted |
| `/approval` | 循环切换 manual / fs auto / auto 审批模式 |
| `/exit`, `/quit` | 退出 |

`Shift+Tab` 也能切换审批模式；在审批菜单里，如果切换后的模式覆盖当前工具调用，会自动批准当前调用。`Ctrl+L` 可清空当前输入框内容，不会清空对话；清空对话仍使用 `/clear`。

`@planner` / `/plan` 的用户问题和审阅菜单独立于普通工具审批：需要用户决策时，planner 会通过 `ask_user_question` 发起单选/多选问题；用户取消或 headless 无 UI 时会停止当前 plan graph。审阅可选 approve、reject with feedback、chat with planner，按 `Esc` / `Ctrl-C` 会 defer 并保留在当前审阅节点，之后可 `/resume` 继续。规划阶段会用普通 ReAct 的自适应上下文策略投影当前 planner 请求之前的可见对话，并只暴露 safe / read-only / user-input 工具（例如 filesystem 的 `read_file` 和 `ask_user_question`），且继续遵守原始 `PolicySet`；写文件、执行代码、联网等工具不会在 planner 中可用。planner 无工具调用时直接输出 Markdown plan 并送入审阅。计划批准后，只有“用户批准的计划”会进入执行 agent 的 ReAct 上下文，planner 草稿、用户问题回答、反馈和只读工具结果会作为 plan internal history 保留但不会污染执行上下文。

执行中的普通模型回复或工具调用可以按 `Esc` 请求停止当前轮。停止会保留已经生成的可见回复，并用结构化 metadata 标记为 interrupted；如果停止发生在工具调用中，已完成的工具结果会保留，当前和剩余工具调用会记录为 denied/canceled observation。审批菜单自己也支持 `Esc` / `Ctrl-C` 取消审批，不会和整轮 stop listener 抢终端输入。

## 配置

### Provider 和 model

```bash
--provider deepseek|openrouter|local|anthropic|openai   # 或 setting.json 里的 provider 别名；默认取 active，否则 deepseek
--model <name>                         # 或别名下的 model 别名；默认按 provider / active 选择
```

所有 LLM 参数都在 `~/.austere/setting.json` 里配置(见下文)。无文件时使用内置默认:DeepSeek `extra_body.thinking.type=enabled` + `reasoning_effort=high`;OpenRouter `extra_body.reasoning.effort=medium`;Anthropic `max_tokens=64000`;OpenAI/Local 不附加推理参数。**参数类环境变量已废除**,改用文件里的 `params` 调整。Anthropic 和 OpenAI 的 raw LLM record/replay 暂不支持。

### setting.json（统一的 LLM 配置文件）

所有 provider / model / 参数都集中在 `~/.austere/setting.json`。文件可选：不存在时使用内置默认(deepseek)。

`type` 是 **LLM API 形状**(不是厂商名),只有三种:`chat_completions`(OpenAI Chat Completions 形状,如 DeepSeek / OpenRouter / vLLM)、`anthropic_messages`(Anthropic Messages API)、`openai_responses`(OpenAI Responses API)。

```jsonc
{
  "active": { "provider": "my-deepseek", "model": "pro" },   // 默认选中的 provider/model
  "providers": {
    "my-deepseek": {                       // provider 别名（一组）
      "type": "chat_completions",          // api 形状：chat_completions|anthropic_messages|openai_responses
      "base_url": "https://api.deepseek.com/v1",   // chat_completions 必填；其余有默认
      "api_key_env": "DEEPSEEK_API_KEY",   // 推荐：引用环境变量名（不写明文）
      "enabled": true,
      "defaults": {                        // provider 级默认，被 model 覆盖
        "temperature": 0.3,
        "token_budget": 1000000, "compact_threshold": 0.9, "max_steps": null
      },
      "models": {
        "pro": {
          "model_name": "deepseek-v4-pro",
          "params": { "temperature": 0.2, "extra_body": { "thinking": { "type": "enabled" } } },  // raw 透传
          "capabilities": { "vision": false, "context_window": 128000, "max_output_tokens": 8192 },
          "token_budget": 200000, "compact_threshold": 0.85   // per-model 覆盖 provider defaults
        },
        "flash": { "model_name": "deepseek-v4-flash", "enabled": false, "params": { "temperature": 0.7 } }
      }
    }
  }
}
```

要点：

- **`type` 即 API 形状(3 种)**：`chat_completions` / `anthropic_messages` / `openai_responses`。`chat_completions` **必填 `base_url`** 且需显式 `api_key_env`/`api_key`(无厂商默认);`anthropic_messages`/`openai_responses` 的 base_url 与 api_key env 有厂商默认(`ANTHROPIC_*`/`OPENAI_*`)。文件别名不再自动注入任何厂商生成默认(如 deepseek thinking),用 `params` 显式设。
- **键的分类**：传输/鉴权 `type`/`base_url`/`api_key_env`/`api_key`(provider 级);生成参数 `params`(raw 透传给 LLM 请求,如 `temperature`/`reasoning_effort`/`extra_body`/`max_tokens`);runtime `token_budget`/`compact_threshold`/`max_steps`(框架自用,非 LLM 参数);`capabilities`(per-model 模型能力)。
- **选择优先级**：`--provider` / `--model` > `active` > 内置默认 `deepseek`。`--provider` 接受内置预设名(deepseek/openrouter/local/anthropic/openai)或文件里的别名;`--model` 在使用别名时接受 model 别名。(内置预设名仅用于 CLI / 无文件路径,与文件的 `type` 是两套概念。)
- **参数优先级**：`CLI flag`(仅 `--token-budget`/`--compact-threshold`/`--max-steps`)> 文件 > 内置默认。生成参数 `params` 在 provider `defaults` 之上合并(model 覆盖 provider);runtime 参数同样 per-model 覆盖 provider `defaults`,compact 默认 `0.9`。
- **capabilities**：可写 `ModelCapabilities` 的字段(`vision`/`context_window`/`max_output_tokens`/`tool_calling`/...);只覆盖显式写的字段,其余继承各 LLM 类内置默认。`context_window` 会把 `token_budget` 收窄到不超过该窗口。
- **enabled**：`enabled: false` 的 provider 或 model 一旦被显式选中（`--provider` / `--model` / `active`）会**报错拒绝**;不指定 model 时会自动跳过 disabled 的 model 选下一个可用的。
- **API key**：优先用 `api_key_env` 引用环境变量,也支持 inline `api_key`（不推荐写入共享文件）。若配置了 `api_key_env` 但该变量未设置且无 inline key,会**报错并点名该变量**,而不会静默回退到内置默认 key（避免用错账号）;完全没配 key 来源时才回退到该 `type` 的内置默认环境变量。任何输出只显示 key 是否存在,绝不回显内容或长度。
- 文件只在**启动时读取一次**,暂不支持运行时切换 model。

### LLM record/replay

```bash
--llm-record <FIXTURE>                 # 录制 raw Chat Completions LLM response/chunk
--llm-replay <FIXTURE>                 # 从 fixture 回放，不访问真实 API
--llm-fixture-dir tests/fixtures/llm   # fixture 目录
--llm-record-overwrite                 # 覆盖已有录制文件
```

record/replay 是测试基础设施，不是用户侧功能增强。录制文件本质上是一盘固定的 LLM API cassette：单独录下来价值有限，真正的用途是把 fixture 接进 pytest，让 CI 在不访问真实 API 的情况下重跑 adapter、planner、tool-call 聚合和 runtime 路径。

录制边界在 Chat Completions raw response/chunk 层：fixture 保存 SDK `model_dump()` 后的原始 `chat.completion` response 或 streaming chunk，而不是保存已经解析后的 `StreamChunk`。回放时不访问网络、不需要 provider API key，但仍会把 raw dict 交给同一套 adapter parser，因此能覆盖 `reasoning_content`、`reasoning`、`tool_calls`、stream usage、JSON mode 等字段映射。

录制一次真实运行：

```bash
uv run austere --provider deepseek --llm-record planner-basic
```

手动回放同一 fixture 可以复现一条固定模型输出，适合调试：

```bash
uv run austere --provider deepseek --llm-replay planner-basic
```

更常见的长期用法是把 committed fixture 写进 pytest：从 `raw_stream_chunks` 重新解析并断言 `expected_parsed_chunks`，或者用 replay LLM 跑一条 ReAct/planner 路径并断言 run state、tool observations、pending tool calls 和 memory。这样后续重构 provider adapter、context builder、planner、tool-call 聚合时，真实 API 样本会成为回归网。

默认 fixture 路径是 `tests/fixtures/llm/<FIXTURE>.json`。record 模式需要真实 provider 配置和 API key；replay 模式允许缺少 provider API key，并使用占位 key。严格回放按调用顺序校验 provider、model、method 和 request hash；如果 prompt、tools、JSON mode 或模型参数变化导致 request hash 不匹配，会报错而不是静默使用错误响应。

fixture 中只保存请求摘要（消息角色、消息数量、tool 名称、kwargs key、是否 JSON mode）和 raw provider 输出；不保存 API key、base URL、环境变量值、用户消息、system prompt、tool results、tool schema 或完整 provider 请求正文。更多维护规则见 `doc/llm_record_replay.md`。

### Tools / MCP

```bash
--tool-mode host|sandbox               # 内建工具模式，默认 host（workspace = 当前目录）
--workspace /foo,/bar                  # 自定义 host 模式 workspace
--mcp-config ./mcp.servers.json        # 追加外部 MCP 配置（stdio + streamable-http）
--trust                                # 标记执行工具为 trusted；不是安全边界
```

host 模式默认启用内建 `safe` / `filesystem` / `git`（只读）/ 平台执行工具：POSIX 上是 `bash`，Windows 上是 `shell`。bash sandbox 依赖 Linux `unshare --net`，缺失时直接退出（不会静默降级）；Windows `shell` 只支持 host 模式，不提供 sandbox 隔离。

bash/shell 的命令 blocklist 只保留 **hard red line**（不可逆的磁盘/引导/备份破坏、提权、fork bomb、mount/chroot、覆盖系统配置），始终拒绝，且按归一化命令名匹配，`.exe`/`.com`/全路径/引号变形都绕不过。`--trust` **不是安全边界**：host 模式没有 OS 级隔离，真正的防线是逐条人工审批；不可信任务请用 sandbox 模式。TUI 底部的 `trust` / `non-trust` 标记按实际生效配置推导，不是读 CLI flag。

bash/shell 执行工具不做 workspace path guard：普通文件参数、重定向目标、`file://` URL、shell 展开和字面绝对路径不会被执行工具按 workspace 边界静态拒绝。执行工具仍保留删除目标检查，拒绝 workspace root 删除和通配删除，降低误删风险。

bash/shell 执行时会关闭子进程 stdin，并把 stdout/stderr 捕获到 runtime 临时文件；前台命令超时会清理进程组/进程树，并返回已捕获的部分输出（而不只是一条错误）。同步工具通过 `asyncio.to_thread` 在事件循环外执行，长命令不会阻塞事件循环，用户的停止信号始终可响应。

对于 dev server、watcher 等需要持续运行的命令，使用 `run_in_background`：命令启动后立即返回 task id 而不阻塞，再用 `bash_output` / `shell_output`（`reads_fs`，读增量输出和状态）和 `bash_kill` / `shell_kill`（`runs_code`，停止任务）管理；后台任务登记在模块级 registry，日志目录在进程退出或确认 kill 后回收，后台进程会去掉 CPU 时间上限并强制 `PYTHONUNBUFFERED=1`。这优于旧的 `cmd & > server.log 2>&1` 写法。

默认 git server 提供 5 个只读工具：`git_status`（结构化工作树状态）、`git_log`（提交历史，支持 author/message/date/path/branch 过滤）、`git_diff`（unified diff，支持 unstaged/staged/inter-ref 模式）、`git_show`（单个 commit 详情和 diff）、`git_refs`（分支和标签及 tracking 信息）。均标记为 `reads_fs`，默认零审批，可在计划模式下使用。所有 git 工具接受可选 `repo_path`；显式传入绝对路径时可只读检查 workspace 外的本地 git 仓库。

默认 filesystem server 提供 `read_file`、`find_files`、`list_directory`、`grep`、`file_info`、`preview_update_file`、`write_file`、`update_file`。其中 `read_file` / `find_files` / `list_directory` / `grep` / `file_info` / `preview_update_file` 标记为 `reads_fs`；`write_file` / `update_file` 标记为 `writes_fs`，默认需要审批。所有 filesystem 工具要求绝对路径；host 模式下路径必须位于允许的 workspace 内，filesystem sandbox 模式下路径限制在私有临时目录中。`write_file` / `update_file` 成功执行时会记录 workspace mutation，供 `/rollback` 恢复文件内容。

`preview_update_file` / `update_file` 接收 `file_path`、`old_string`、`new_string` 和可选 `replace_all`（默认 false）进行单字符串替换：在文件中查找 `old_string` 并替换为 `new_string`。`replace_all` 为 true 时替换所有出现；为 false 时，多次匹配会报错并提示使用更精确的字符串或开启 `replace_all`。0 匹配时返回包含最接近行 / CRLF 提示的 `Hint:` 便于自我纠正。`preview_update_file` 只返回将产生的 diff 且不写文件；`update_file` 校验通过后采用原子写（临时文件 + rename，保留权限）。审批 `write_file` / `update_file` 时，会基于真实文件计算一份只读预览，并以带行号、GitHub 风格的彩色 diff 呈现（删除行暗红底、新增行暗绿底，字体保持原色），保证审批所见即执行所做；`preview_update_file` / `update_file` 成功结果也会在 timeline 展示 diff。

### Context 和限制

```bash
--token-budget <TOKENS>                # 触发 compact 的 token 预算；默认 DeepSeek / Anthropic 1M，其它 provider 200K
--compact-threshold 0.9                # 达到 budget 的多少比例触发
--max-steps <N>                        # 可选调试保护：单轮自动执行节点预算
--minimal-env                          # bash/shell 工具只透传白名单 env
--env-allow PATH,VIRTUAL_ENV           # 与 --minimal-env 配合
```

图片附件当前只支持 image MIME，单张上限为 10 MiB。附件内容保存在 artifact store 中，消息上下文只保存引用和摘要；调用 provider 前才会把当前轮图片 materialize 为 base64。自动 compact 只按文本上下文和工具 schema 预算触发，图片 payload 大小不会让当前轮图片在主模型看到之前被 compact 吞掉；超限图片会在附件入口或 provider 调用前拒绝。

### Run 持久化

```bash
--resume                               # 加载最近的 run；可执行时继续，waiting 时等待输入
--resume <RUN_ID>                      # 加载指定 run
--run-store sqlite                     # 默认：使用 SQLite run store（磁盘持久化）
--run-store memory                     # 使用内存 run store（不写磁盘）
--run-store-path ~/.austere            # run store 目录；sqlite 根索引写 runs.sqlite3
```

run 持久化默认使用 SQLite。根目录只保留 `~/.austere/runs.sqlite3` 作为全局索引库，索引 run id、summary、workspace、状态和更新时间；真实会话数据写入 `~/.austere/runs/<run_id>/run.sqlite3`，大 artifact 内容写入同目录 `objects/sha256/...`。per-run SQLite 使用 entity/ref 表保存当前 resume projection、rollback checkpoint、workspace mutation 和 tool invocation journal，checkpoint 只保存有序引用，不复制完整 snapshot。SQLite 的 node-boundary autosave 只更新当前 resume projection，不写 rollback checkpoint row；SQLite step input 只保留 token/truncation metadata，不保存历史 input messages 和 tool schemas。流式 `text_delta` / `thinking_delta` 只用于实时 TUI，不持久化；`/replay` 从 memory、journal 和少量 durable events 重建语义回放。删除或 prune 后可调用 `SQLiteRunStore.compact()` / `vacuum()` 清理 orphan object 并对根索引和 per-run DB 执行 VACUUM。`--run-store memory` 可切到纯内存后端，完全不写磁盘。

保存时会记录当前 `cwd`、完整 workspace 列表和工具模式；`--resume` / `/resume latest` 会优先加载与当前 workspace 匹配的最近 run，找不到匹配时才回退到全局最近 run，并在 REPL 中提示 fallback。交互式 `/resume` 无参数时会先继续当前已加载的可执行 run；如果当前 run 不能直接继续，则通过 `RunStore.list_resumable_records()` 列出当前 workspace 中最近的 waiting 或可执行 incomplete saved runs 供选择。`/runs` 读取 `SavedRunRecord` 轻量记录而不是恢复完整运行；SQLite 后端走索引表，默认展示最近 5 条，包含状态、当前节点、summary、主 workspace；无法解码或 schema 不兼容的 JSON snapshot 或 SQLite record 会显示为 `corrupted`，不会阻断列表。

工具调用 journal 记录 `planned`、policy/approval 决策、`started`、完成/失败/拒绝/取消等状态。恢复时，已开始但没有持久化结果的调用会被标记为 `unknown_after_crash` 并补入 tool observation，避免盲目重试；已完成但尚未写入 memory 的调用会从 journal 恢复结果；尚未开始的 pending 调用仍可在 `/resume` 中继续。拒绝工具的 `continue_batch` / `continue_graph` 控制语义也会在恢复时保留。

每次普通用户输入或 planner 输入开始前会创建 `turn_start` rollback checkpoint；手动 `/save` 和 rollback 成功也会创建对应 checkpoint。SQLite autosave node boundary 只更新 resume projection，不进入 rollback 时间线。`/checkpoints` 展示当前 run 的 checkpoint 列表；`/rollback` 会先预览将删除或恢复的 first-party filesystem 文件变更，并要求输入 `yes` 确认。当前精确可逆范围是内建 filesystem 的 `write_file` / `update_file`；如果 checkpoint 后执行过 `runs_code`、`network`、`dangerous` 或第三方写文件工具，预览会显示 unknown external side effects，但不会尝试回滚这些外部副作用。文件内容已被用户或外部进程改动时会阻止回滚，除非显式传 `--force`。成功 rollback 后会恢复 conversation snapshot，并清理被回滚时间线之后的 checkpoint / mutation，避免后续 `/rollback --last-turn` 指向旧时间线。

ReAct 的普通最终回复不会把 graph 标为 complete，而是停在 `human` pause：快照中 `done=false`、`current_node="human"`，`/runs` 会显示 `waiting`。这类 run 加载后不会自动 `/resume`，需要输入下一条普通消息继续对话。已完成的历史 run 可以用 `/prune-runs --done` 清理；单个 run 可以用 `/delete-run <RUN_ID>` 删除。

用户问题/计划审阅是独立的前端协议：`@planner` / `/plan` 从 `plan_draft` 开始，planner 可通过 `ask_user_question` 请求必要用户决策；回答作为 tool observation 回到 `plan_draft`，随后进入 `current_node="plan_review"` 请求前端审阅。`NullFrontend` 会拒绝用户问题，plan review 默认 cancel，因此 headless 场景不会自动批准执行未审阅计划。TUI 用户问题取消会停止当前 plan graph，审阅 Esc/Ctrl-C 会返回 defer 并保留当前 pause；之后可 `/resume` 继续，普通新输入会取消 active plan 并按普通 ReAct 输入继续。

### 环境变量

环境变量只用于 **API key 和 base_url**;模型参数(推理、thinking、max_tokens 等)在 `setting.json` 配置,参数类 env 已废除。

| 变量 | 用途 |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API key（默认 provider 必需） |
| `DEEPSEEK_BASE_URL` | 可选，默认 `https://api.deepseek.com/v1` |
| `OPENROUTER_API_KEY` | OpenRouter API key |
| `OPENROUTER_BASE_URL` | 可选，默认 `https://openrouter.ai/api/v1` |
| `LOCAL_BASE_URL` | 可选，本地 Chat Completions-compatible provider 地址，默认 `http://127.0.0.1:8000/v1` |
| `ANTHROPIC_API_KEY` | Anthropic API key |
| `ANTHROPIC_BASE_URL` | 可选，默认 `https://api.anthropic.com` |
| `OPENAI_API_KEY` | OpenAI API key |
| `OPENAI_BASE_URL` | 可选，默认 `https://api.openai.com/v1` |
| `TAVILY_API_KEY` | 可选，`web_search` 工具用 |
| `MCP_FS_TOKEN` | 可选，HTTP filesystem MCP server 的 bearer token |
| `MCP_BASH_TOKEN` | 可选，HTTP bash/shell MCP server 示例使用的 bearer token |
| `AUSTERE_PYTHON` | 可选，JSON MCP 配置中 stdio server 使用的 Python 命令；未设置时用当前解释器 |

本地 vLLM provider 不需要真实 API key。模型参数(`reasoning_effort` / `extra_body` / `max_tokens` / `capabilities` / `token_budget` / `compact_threshold` 等)请见上文「setting.json」。

## 项目结构和架构

```text
austere/
├── __main__.py                # `python -m austere` 入口
├── api/                       # 公共 Python SDK：Client / ask / result types / errors
├── app/                       # CLI / REPL / runtime 装配
│   ├── cli.py                 # 命令行入口；装配 policy / runtime / TerminalFrontend
│   ├── config.py              # provider / model / env 解析
│   ├── factory.py             # headless runtime factory，供 SDK / 嵌入调用
│   ├── runtime.py             # AgentRuntimeV2：LLM + provider + executor + run store
│   ├── runners.py             # run_react_v2 / run_plan_v2 / resume_react_v2，单轮执行
│   ├── repl.py                # 交互循环和 slash command 分发
│   ├── frontend.py            # Frontend Protocol + NullFrontend（app↔UI 唯一契约）
│   └── views.py               # slash command 屏的 view-model dataclass
├── core/                      # 纯运行时，不依赖 CLI / TUI
│   ├── runtime/               # Run / RunState / Step / typed Event / plan state / rollback
│   ├── orchestration/         # Graph / CompiledGraph / GraphEngine / Node
│   │   └── nodes/             # LLMNode / ToolNode / HumanNode / SummarizeNode / PlanDraftNode
│   ├── agents/                # ReAct / plannable ReAct 图 builder
│   ├── context/               # HistoryStore / ContextBuilder / token counter
│   │   └── builders/          # AdaptiveHistoryBuilder / FullHistoryBuilder
│   ├── instructions/          # environment / project instruction source、bundle、resolver
│   ├── prompts/               # prompt catalog、profile、assembler
│   ├── llm/                   # provider-neutral message model + Chat Completions / Responses / Anthropic adapters
│   │   ├── router.py          # ModelRouter / SingleModelRouter
│   │   └── attachment_*.py    # attachment limits、resolution、materialization
│   ├── tools/                 # ToolProvider / ToolExecutor / PolicySet / approval / observation
│   │   ├── builtins/          # calculator、datetime、text count、regex、JSON parse、hash、date math
│   │   ├── filesystem/        # read_file、write_file、update_file、preview_update_file、find_files、etc.
│   │   ├── git/               # git_status、git_log、git_diff、git_show、git_refs（READS_FS）
│   │   ├── execution/         # bash（POSIX）/ shell（Windows）+ background execution
│   │   ├── safe_tools/        # web_search provider
│   │   ├── user_question/     # ask_user_question 工具
│   │   └── providers/         # CompositeToolProvider / FirstPartyProvider / MCPProvider
│   ├── mcp/servers/           # safe / filesystem / bash / shell 本地 stdio MCP adapter
│   ├── resources/             # AustereResourceResolver / austere:// URI / ToolOutputResourceHandler
│   ├── artifacts/             # Artifact / ArtifactRef / ArtifactStore
│   └── persistence/           # snapshot codec + checkpoint/mutation data + SQLiteRunStore
├── tui/                       # TerminalFrontend 实现，Rich + prompt_toolkit
│   ├── frontend.py            # TerminalFrontend（Frontend 的终端实现）
│   ├── console.py             # 唯一的 Rich Console 实例
│   ├── display.py             # streaming markdown / thinking spinner 单例
│   ├── events.py              # 按 EventKind 分发到 handler
│   ├── tool_renderers.py      # 工具调用 / 结果渲染注册表
│   ├── renderer.py            # banner / help / slash command 静态屏
│   ├── prompt.py              # prompt_toolkit style + select-app helper
│   ├── markdown.py            # terminal markdown renderers
│   ├── markdown_stream.py     # streaming markdown 段落级稳定提交
│   ├── layout.py              # left-rule / section-rule / labeled-block 原语
│   └── theme.py               # Atelier 配色 + glyph 表
└── logging.py                 # logging 配置
```

分层职责清晰：`core` 是可复用的运行时和图编排，`app` 装配运行时并通过 `Frontend` Protocol 跟 UI 交互，`tui` 是 Protocol 的终端实现，`api` 是公共 Python SDK 边界。除 CLI 入口 `austere/app/cli.py` 负责构造 `TerminalFrontend` 外，app 层不 import `tui`，所以 headless / Web / SDK 嵌入都可以接同一份 `app` 跑通。

用户停止当前轮的路径也遵守这条边界：`Frontend.wait_for_stop_signal()` 只返回 UI 无关的 stop signal；`repl.py` 负责取消正在运行的 graph task 并把原因写入 `RunState.data`；`LLMNode` / `ToolNode` 只读取 `austere.core.runtime.interrupts` 中定义的状态键，不依赖 TUI。

CLI 当前的默认普通输入路径是 ReAct；`@planner <task>` / `/plan <task>` 进入同一个 plannable ReAct 图的 planner 子图。`austere.core.agents` 同时暴露 `build_react_graph` 和 `build_plannable_react_graph`，新增产品入口应继续先保持 app/frontend 边界清晰。

更详细的内容：

- [`AGENTS.md`](AGENTS.md) — coding-agent 指南、架构约束清单
- [`doc/v2_architecture.md`](doc/v2_architecture.md) — 分层、数据流与关键机制详解
- [`doc/v2_current_structure.md`](doc/v2_current_structure.md) — 代码目录索引
- [`doc/v2_direction.md`](doc/v2_direction.md) — 设计方向与里程碑
- [`doc/llm_record_replay.md`](doc/llm_record_replay.md) — LLM 录制回放机制

## 开发

```bash
uv run pytest                          # 全套
uv run pytest tests/tui                # 仅 TUI
uv run pytest tests/test_m1_graph.py   # 单文件
uv run pytest -k app_views             # 按关键字
uv run python tests/react_playground.py # 交互式 ReAct playground
uv run ruff check .
uv run ruff format .
```

### Headless 嵌入

普通 headless 嵌入应优先使用公共 SDK API，不需要手动装配 runtime、frontend、policy 或 run store：

```python
import asyncio
import austere


async def main():
    result = await austere.ask(
        "你的问题",
        workspace=".",
        provider="deepseek",
        approval="deny",
        llm_options={"reasoning_effort": "high"},
    )
    print(result.answer)
    print(result.status)


asyncio.run(main())
```

需要复用同一个 run / memory 时使用 `Client`：

```python
async with austere.Client(workspace=".", provider="deepseek", llm_options={"reasoning_effort": "high"}) as client:
    first = await client.ask("分析项目结构")
    second = await client.ask("继续看测试覆盖")
    print(first.run_id, second.run_id)
```

低层 graph runner 仍可用于测试或自定义 frontend/runtime 装配：

```python
import asyncio
from austere.app.frontend import NullFrontend
from austere.app.runners import run_plan_v2, run_react_v2
from austere.app.runtime import AgentRuntimeV2


async def main():
    frontend = NullFrontend()
    runtime = AgentRuntimeV2(
        llm_config={"provider": "deepseek", "model_name": "deepseek-v4-pro", "api_key": "..."},
    )
    await runtime.start(approval_callback=frontend.request_tool_approval)
    run = await run_react_v2(runtime, "你的问题", frontend)
    print(list(run.history.items()))
    print(run.state.current_node)  # 普通最终回复后通常是 "human"，等待下一条用户输入

    plan_run = await run_plan_v2(runtime, "先规划再实现这个任务", frontend)
    print(plan_run.state.current_node)  # NullFrontend 用户问题默认 denied，审阅默认 cancel


asyncio.run(main())
```

`tests/test_runners_headless.py` 用子进程 import 验证 `austere.app.runners` 不会传递性拉入任何 `austere.tui.*`，可作为契约参考。

## 已知限制

- resume 粒度是 node boundary，不保证 LLM stream 中途恢复；ReAct 普通回复后的 waiting-human pause 需要下一条普通用户消息继续，而不是直接 `/resume`。plan user questions/review 需要前端回调，headless user questions 默认 denied、review 默认 cancel。
- rollback 只能精确撤销 first-party filesystem `write_file` / `update_file` 记录到的 workspace mutation；执行命令、网络、危险工具或第三方写入造成的外部副作用只会提示为 unknown side effects。
- 手动停止 LLM stream 会保存 partial assistant message 和 interrupted metadata，但恢复仍从下一个用户输入或 node boundary 语义继续，不做 token 级续写。
- 工具调用 journal 能区分未开始、已完成但未写入 memory、以及已开始但结果未知的调用；它会避免自动重试 unknown 调用，但仍不保证外部副作用工具的 exactly-once 语义。
- bash sandbox 依赖 Linux `unshare --net` 做网络隔离；host 模式有命令 blocklist、删除目标检查、资源限制、敏感 env 过滤和输出截断，但不是完整文件系统沙箱，也不做 execution workspace 路径守卫。Windows 使用 `shell_server`/`shell` 工具，默认只支持 host 模式。
- `--trust` **不是安全边界**：host 模式没有 OS 隔离，实际防线是逐条人工审批；不可信自动化应使用 sandbox 模式（trust 下仍保留 `unshare --net` 与隔离临时目录）。
