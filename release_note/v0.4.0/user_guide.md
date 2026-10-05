# Austere v0.4.0 用户指南

> 本文保留为 v0.4.0 版本快照，命令、SDK 与界面可能不同于当前源码。
> 当前使用请看[当前用户指南](../../doc/user_guide.md)，不要直接套用本页旧接口示例。

Austere 是一个运行在终端里的 LLM Agent CLI，也可以作为 Python SDK 嵌入使用。
它支持 DeepSeek、OpenRouter、Anthropic、OpenAI Responses、本地
Chat Completions-compatible 模型、planner 模式、文件操作、命令执行、只读
Git 工具、任务工具、skill 工具、Markdown memory、图片附件和显式配置的 MCP
扩展。

本文面向已经下载 Austere v0.4.0 wheel 文件的用户。

## 1. 系统要求

- Python 3.12 或更高版本。
- 推荐使用 `uv` 安装和运行。
- 需要对应 provider 的 API key，除非使用本地模型或无鉴权 endpoint。

安装 `uv`：

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```bash
# macOS 也可以用 Homebrew
brew install uv
```

```powershell
# Windows PowerShell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

## 2. 安装 Austere

下载与你系统匹配的 wheel 后安装：

```bash
uv tool install ./austere-0.4.0-cp312-cp312-<platform>.whl
```

升级已有版本：

```bash
uv tool upgrade austere --from ./austere-0.4.0-cp312-cp312-<platform>.whl
```

确认安装：

```bash
austere --version
austere --help
```

如果只想安装到当前 Python 环境：

```bash
uv pip install ./austere-0.4.0-cp312-cp312-<platform>.whl
```

## 3. 配置 API key

Austere 启动时会读取当前工作目录下的 `.env`，并允许 `.env` 覆盖系统环境变量。
`.env` 适合放 API key 和 base URL；模型参数、thinking、reasoning、max tokens、
token budget 等请放到 `~/.austere/setting.json`。

macOS / Linux 示例：

```bash
export DEEPSEEK_API_KEY=your_deepseek_api_key
export OPENROUTER_API_KEY=your_openrouter_api_key
export ANTHROPIC_API_KEY=your_anthropic_api_key
export OPENAI_API_KEY=your_openai_api_key
```

Windows PowerShell 示例：

```powershell
$env:DEEPSEEK_API_KEY = "your_deepseek_api_key"
$env:OPENROUTER_API_KEY = "your_openrouter_api_key"
$env:ANTHROPIC_API_KEY = "your_anthropic_api_key"
$env:OPENAI_API_KEY = "your_openai_api_key"
```

写入 Windows 用户级环境变量：

```powershell
[Environment]::SetEnvironmentVariable("DEEPSEEK_API_KEY", "your_deepseek_api_key", "User")
```

写入后需要重新打开终端。

常用环境变量：

| 变量 | 用途 |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API key |
| `OPENROUTER_API_KEY` | OpenRouter API key |
| `ANTHROPIC_API_KEY` | Anthropic API key |
| `OPENAI_API_KEY` | OpenAI API key |
| `DEEPSEEK_BASE_URL` | DeepSeek preset 的 base URL 回退 |
| `OPENROUTER_BASE_URL` | OpenRouter preset 的 base URL 回退 |
| `ANTHROPIC_BASE_URL` | Anthropic Messages API base URL 回退 |
| `OPENAI_BASE_URL` | OpenAI Responses API base URL 回退 |
| `LOCAL_BASE_URL` | 本地 Chat Completions-compatible 服务地址 |

以下参数类环境变量在 v0.4.0 不再读取，请改用 `setting.json`：

- `DEEPSEEK_THINKING_TYPE`
- `DEEPSEEK_REASONING_EFFORT`
- `OPENROUTER_REASONING_EFFORT`
- `OPENAI_REASONING_EFFORT`
- `ANTHROPIC_EFFORT`
- `ANTHROPIC_THINKING_TYPE`
- `ANTHROPIC_MAX_TOKENS`

## 4. 配置 `~/.austere/setting.json`

`setting.json` 是 v0.4.0 的推荐模型配置入口。它可以定义 provider alias、
model alias、生成参数、能力声明、token budget、compact 阈值和默认 active 模型。

起步模板：

```bash
mkdir -p ~/.austere
cp doc/setting_json/setting.example.json ~/.austere/setting.json
```

上面的 `cp` 命令适用于你手上有源码仓库的场景；如果只下载了 wheel 文件，可以直接
创建 `~/.austere/setting.json`，写入下面的最小配置。

最小 DeepSeek preset 示例：

```json
{
  "active": {"provider": "deepseek", "model": "default"},
  "providers": {
    "deepseek": {
      "preset": "deepseek",
      "api_key_env": "DEEPSEEK_API_KEY",
      "models": {
        "default": {
          "model_name": "deepseek-v4-pro",
          "params": {
            "extra_body": {"thinking": {"type": "enabled"}},
            "reasoning_effort": "high"
          }
        }
      }
    }
  }
}
```

常见字段：

| 字段 | 说明 |
|---|---|
| `active` | 默认 provider/model |
| `providers.<alias>.type` | API 形状：`chat_completions`、`anthropic_messages`、`openai_responses` |
| `providers.<alias>.preset` | 内置 preset：`deepseek` 或 `openrouter` |
| `api_key_env` | API key 所在环境变量名 |
| `base_url` | provider base URL |
| `defaults` | provider 级默认参数和 runtime 配置 |
| `models.<alias>.model_name` | 真实模型名 |
| `models.<alias>.params` | 透传给 LLM 请求的生成参数 |
| `models.<alias>.capabilities` | 工具、vision、reasoning、上下文窗口等能力声明 |
| `token_budget` | runtime 上下文预算 |
| `compact_threshold` | 达到预算比例后触发 compact |
| `max_steps` | 单轮最大自动执行节点数 |

完整 schema 和示例见项目文档 `doc/setting_json/README.md`。

## 5. 启动

进入你希望 Austere 操作的项目目录：

```bash
cd /path/to/your/project
austere
```

默认 provider 取 `setting.json` 的 `active`；如果没有配置文件，则使用内置
DeepSeek 默认。也可以指定 provider 或 model：

```bash
austere --provider openrouter
austere --provider deepseek --model default
austere --provider local --model Qwen3.6-27B
```

指定 workspace：

```bash
austere --workspace /path/to/project
```

恢复最近会话：

```bash
austere --resume
```

临时不保存会话到磁盘：

```bash
austere --run-store memory
```

禁用 Markdown memory：

```bash
austere --no-memory
```

## 6. 常用 REPL 命令

| 命令 | 作用 |
|---|---|
| `/help` | 显示帮助 |
| `/exit`、`/quit` | 退出 |
| `/clear` | 清空当前对话，开始新的 run |
| `/messages` | 打印当前 history 中的消息条目 |
| `/attach <path>` | 把图片附加到下一条输入或 `/plan` 请求 |
| `/tools` | 列出可用工具 |
| `/skill [list\|reload\|<name> [task]]` | 列出、重新扫描或加载 skill 指令手册 |
| `/stats` | 查看 run、step、token 统计 |
| `/summary` | 查看最近一次上下文摘要 |
| `/compact` | 触发上下文压缩 |
| `/approval` | 切换审批模式 |
| `/save` | 保存当前 run |
| `/runs` | 查看保存过的 runs |
| `/resume [id\|latest]` | 恢复 run |
| `/checkpoints` | 查看可回滚 checkpoint |
| `/rollback [id\|--last-turn] [--force]` | 预览并回滚文件修改 |
| `/delete-run <id>` | 删除指定 run |
| `/prune-runs --done` | 删除已完成 run |
| `/plan <task>` 或 `@planner <task>` | 先生成计划，确认后再执行 |

快捷键：

- `Shift+Tab`：切换审批模式。
- `Ctrl+J`：输入多行内容。
- `Ctrl+L`：清空当前输入框。
- `Esc`：请求停止当前模型回复或工具调用。

## 7. Planner 模式

复杂任务建议先让 Austere 生成计划：

```text
/plan 重构配置加载逻辑，并补充测试
```

Planner 会先产出计划，必要时通过用户问题请求澄清或决策。你确认后才进入执行阶段。
规划阶段只使用 safe、read-only 和 user-input 工具，不会写文件、执行命令或调用危险工具。

## 8. 工具与审批

Austere 需要写文件、执行命令、联网或调用高风险工具时，会根据审批模式请求确认。

常见审批模式：

- `manual`：高风险操作需要人工确认。
- `fs auto`：文件系统操作可自动批准，其他高风险操作仍需确认。
- `auto`：更宽松的自动批准模式。

`--trust` 不是安全边界，只是把执行工具标记为 trusted。host 模式没有 OS 级隔离，
真正的防线仍是逐条审批。不可信任务建议使用：

```bash
austere --tool-mode sandbox
```

bash/shell 审批时可以选择记住命令前缀。Austere 会把规则写到项目本地：

```text
.austere/bash_approval_prefixes.local.json
```

## 9. 内置工具概览

Filesystem 工具：

```text
read_file
find_files
list_directory
grep
file_info
preview_update_file
write_file
update_file
```

`preview_update_file` / `update_file` 使用精确字符串替换：

```text
file_path
old_string
new_string
replace_all
```

只读 Git 工具：

```text
git_status
git_log
git_diff
git_show
git_refs
```

任务工具：

```text
task_create
task_list
task_get
task_update
```

Skill 工具：

```text
skill
```

Web 工具：

```text
web_search
web_fetch
```

POSIX 默认提供 `bash` 工具，Windows 默认提供 `shell` 工具。后台执行优先使用
`run_in_background`，再用 `bash_output` / `shell_output` 和 `bash_kill` / `shell_kill`
读取或停止。

## 10. Markdown Memory 和 `austere://` 资源

默认开启跨 run 的 Markdown memory，存放在：

```text
~/.austere/memory/
```

其中包括全局 memory 和按 workspace 区分的项目 memory。模型会看到 memory 根、
索引和使用规则；需要读写时通过 filesystem 工具访问：

```text
austere://memory/
austere://memory/global/
austere://memory/projects/<workspace_id>/
```

如果不希望启用 memory：

```bash
austere --no-memory
```

工具输出也可能以 `austere://` resource URI 形式保留，便于在上下文中引用截断后的
完整内容。

## 11. 图片附件

发送截图或图片：

```text
/attach ./screenshot.png
帮我分析这个截图里的问题
```

限制：

- 当前只支持图片文件。
- 单张图片上限 10 MiB。
- 图片会进入 artifact store，历史上下文中只保留摘要。
- LLM record/replay 暂不支持图片附件。

## 12. MCP 扩展

默认不会加载外部 MCP server。需要额外工具时：

```bash
austere --mcp-config /path/to/mcp.server.json
```

MCP config 支持 `stdio`、`streamable-http` 和 SSE。外部 MCP 工具名不能和 Austere
内置工具名冲突。带 bearer token 的 server 可通过环境变量传 token。

## 13. Python SDK

简单调用：

```python
import austere

result = await austere.ask(
    "帮我分析这个项目",
    workspace="./my-project",
    provider="deepseek",
)

print(result.answer)
```

多轮调用：

```python
import austere

async with austere.Client(workspace="./my-project", provider="deepseek") as client:
    first = await client.ask("分析项目结构")
    second = await client.ask("继续看测试覆盖")
```

发送图片：

```python
result = await austere.ask(
    "帮我看这张截图",
    attachments=["./screenshot.png"],
    workspace="./my-project",
    provider="openai",
)
```

传 provider-specific 参数：

```python
result = await austere.ask(
    "分析这段代码",
    provider="anthropic",
    llm_options={
        "output_config": {"effort": "medium"},
        "thinking": {"type": "adaptive"},
    },
)
```

SDK 默认审批策略是 `deny`。需要允许文件修改时：

```python
result = await austere.ask(
    "修改 README 并补充示例",
    workspace="./my-project",
    approval="fs_auto",
)
```

SDK 默认读取 `~/.austere/setting.json`。需要完全显式配置时可传
`read_settings=False`；测试或嵌入场景可用 `settings_file=...` 指向专用配置。

## 14. 注意事项

- Python 3.12 是最低版本要求。
- 发布包是 Cython platform wheel，不是 pure Python wheel。
- `--run-store file` 已移除；默认使用 SQLite，如需不落盘请用 `--run-store memory`。
- Anthropic / OpenAI 可运行，但 `--llm-record` / `--llm-replay` 当前只支持
  DeepSeek、OpenRouter、local 这类 Chat Completions provider。
- Windows host 模式使用 `shell` 工具，优先 PowerShell，找不到时回退到 `cmd.exe`。
- Windows 不支持 shell sandbox。
- rollback 只能精确恢复 first-party filesystem `write_file` / `update_file`
  记录到的文件变更；命令、网络、第三方工具副作用只会提示风险，不会自动撤销。

## 15. 常见问题

### 启动时报 API key not found

确认当前 provider 对应的环境变量已设置：

- DeepSeek：`DEEPSEEK_API_KEY`
- OpenRouter：`OPENROUTER_API_KEY`
- Anthropic：`ANTHROPIC_API_KEY`
- OpenAI：`OPENAI_API_KEY`

本地 provider 通常不需要 API key，但需要 `LOCAL_BASE_URL` 对应的服务可访问。

### Agent 没有操作到预期项目

确认是在目标项目目录中启动的：

```bash
cd /path/to/your/project
austere
```

或显式指定：

```bash
austere --workspace /path/to/your/project
```

### 想先审阅计划再执行

使用：

```text
/plan 你的任务描述
```

### 如何继续上次对话

使用：

```bash
austere --resume
```

或：

```bash
austere --resume RUN_ID
```
