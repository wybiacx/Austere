# Austere v0.6.0 用户指南

> 本文保留为 v0.6.0 版本快照，命令、SDK 与界面可能不同于当前源码。
> 当前使用请看[当前用户指南](../../doc/user_guide.md)，不要直接套用本页旧接口示例。

Austere 是一个运行在终端里的 LLM Agent CLI，也可以作为 Python SDK 嵌入使用。它支持 DeepSeek、OpenRouter、Anthropic、OpenAI Responses、本地 Chat Completions-compatible 模型、plan 模式、文件操作、命令执行（默认在 OS 沙箱内）、只读 Git 工具、任务工具、skill 工具、Markdown memory、图片附件和显式配置的 MCP 扩展。

本文面向已经下载 Austere v0.6.0 wheel 文件的用户。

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
uv tool install ./austere-0.6.0-cp312-cp312-<platform>.whl
```

升级已有版本：

```bash
uv tool upgrade austere --from ./austere-0.6.0-cp312-cp312-<platform>.whl
```

确认安装：

```bash
austere --version
austere --help
```

如果只想安装到当前 Python 环境：

```bash
uv pip install ./austere-0.6.0-cp312-cp312-<platform>.whl
```

## 3. 配置 API key

Austere 启动时会读取当前工作目录下的 `.env`，并允许 `.env` 覆盖系统环境变量。`.env` 适合放 API key 和 base URL；模型参数、thinking、reasoning、max tokens、token budget 等请放到 `~/.austere/setting.json`。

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

本地 Chat Completions-compatible 端点没有对应的 base URL 环境变量，其地址写在 `setting.json` 对应别名的 `base_url` 字段里（见 4.2 的 `local-chat` 示例）。

以下参数类环境变量不再读取，请改用 `setting.json`：

- `DEEPSEEK_THINKING_TYPE`
- `DEEPSEEK_REASONING_EFFORT`
- `OPENROUTER_REASONING_EFFORT`
- `OPENAI_REASONING_EFFORT`
- `ANTHROPIC_EFFORT`
- `ANTHROPIC_THINKING_TYPE`
- `ANTHROPIC_MAX_TOKENS`

## 4. 配置 `~/.austere/setting.json`

`setting.json` 是推荐的模型配置入口。它把 LLM 的全部配置收进一个文件：API 形状、`base_url`、API key（用环境变量引用）、生成参数、能力声明、token budget、compact 阈值和默认 active 模型。wheel 用户没有源码仓库里的 `doc/setting_json/setting.example.json` 和文档，本节把常用配置直接内联给出，可以按需拷贝修改。

行为要点：

- 文件**不存在**时，使用内置 `deepseek` preset（此时仅需 `DEEPSEEK_API_KEY` 即可启动）。
- 文件**存在但格式错误**时，启动报错，不会静默降级。
- 文件**只读一次**（启动时），运行中不支持热切换模型。

创建文件：

```bash
mkdir -p ~/.austere
# 然后用编辑器创建 ~/.austere/setting.json，粘贴下面任一示例
```

### 4.1 最小 DeepSeek 示例

只用 DeepSeek 时，最小配置如下。`preset: "deepseek"` 会自动带上 DeepSeek 的 base URL、thinking 和 reasoning 默认，你只需要给出模型别名和真实模型名。顶层 `safety_review` 指定 `fs_auto_safety` 审批档的审查模型（详见 4.4），这里用便宜快的 `flash` 小模型，`timeout_seconds` 建议设为 20：

```json
{
  "active": {"provider": "deepseek", "model": "pro"},
  "safety_review": {
    "provider": "deepseek",
    "model": "flash",
    "timeout_seconds": 20
  },
  "providers": {
    "deepseek": {
      "preset": "deepseek",
      "api_key_env": "DEEPSEEK_API_KEY",
      "models": {
        "pro": {
          "model_name": "deepseek-v4-pro",
          "params": {"reasoning_effort": "max"}
        },
        "flash": {
          "model_name": "deepseek-v4-flash",
          "params": {"reasoning_effort": "high"}
        }
      }
    }
  }
}
```

### 4.2 多 provider 完整示例

下面是一份涵盖 DeepSeek、OpenRouter、本地 Chat Completions 端点和 Anthropic 的完整示例。启动时用 `--provider <别名> --model <别名>` 选择，不指定则用 `active`。顶层 `sandbox.writable` 是可选的沙箱额外可写目录（见第 8 节）：

```json
{
  "active": {"provider": "deepseek", "model": "pro"},
  "llm_user_agent": "austere/0.6",
  "sandbox": {"writable": ["/opt/shared-cache"]},
  "safety_review": {
    "provider": "deepseek",
    "model": "flash",
    "timeout_seconds": 12
  },
  "providers": {
    "deepseek": {
      "preset": "deepseek",
      "api_key_env": "DEEPSEEK_API_KEY",
      "defaults": {
        "temperature": 0.1,
        "token_budget": 1000000,
        "compact_threshold": 0.9
      },
      "models": {
        "pro": {
          "model_name": "deepseek-v4-pro",
          "params": {"reasoning_effort": "max"},
          "capabilities": {"vision": false, "context_window": 1000000}
        },
        "flash": {
          "model_name": "deepseek-v4-flash",
          "params": {"reasoning_effort": "high"},
          "capabilities": {"vision": false, "context_window": 1000000}
        }
      }
    },
    "openrouter": {
      "preset": "openrouter",
      "api_key_env": "OPENROUTER_API_KEY",
      "defaults": {"temperature": 0.3, "token_budget": 200000},
      "models": {
        "gpt-mini": {
          "model_name": "openai/gpt-5.4-mini",
          "params": {}
        },
        "sonnet": {
          "model_name": "anthropic/claude-sonnet-4",
          "params": {"extra_body": {"provider": {"order": ["Anthropic"]}}}
        }
      }
    },
    "local-chat": {
      "type": "chat_completions",
      "base_url": "http://127.0.0.1:8000/v1",
      "api_key": "not-needed",
      "models": {
        "qwen": {
          "model_name": "Qwen3.6-27B",
          "capabilities": {
            "tool_calling": true,
            "vision": false,
            "context_window": 128000,
            "max_output_tokens": 8192
          }
        }
      }
    },
    "anthropic": {
      "type": "anthropic_messages",
      "base_url": "https://api.anthropic.com",
      "api_key_env": "ANTHROPIC_API_KEY",
      "defaults": {"token_budget": 1000000},
      "models": {
        "sonnet": {
          "model_name": "claude-sonnet-4-6",
          "params": {"max_tokens": 64000},
          "token_budget": 200000,
          "compact_threshold": 0.85
        },
        "sonnet-thinking": {
          "model_name": "claude-sonnet-4-6",
          "params": {
            "max_tokens": 64000,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": "medium"}
          },
          "token_budget": 200000,
          "compact_threshold": 0.85
        }
      }
    }
  }
}
```

### 4.3 字段说明

| 字段 | 说明 |
|---|---|
| `active` | 默认 provider/model 别名 |
| `llm_user_agent` | 可选：LLM SDK 请求的 `User-Agent`（未配置时回退环境变量 `LLM_USER_AGENT`） |
| `sandbox.writable` | 可选：`--tool-mode sandbox` 下的额外可写目录列表，见第 8 节 |
| `safety_review` | 可选：`fs_auto_safety` 审批档的审查模型，见 4.4 |
| `providers.<alias>.type` | API 形状：`chat_completions`、`anthropic_messages`、`openai_responses` |
| `providers.<alias>.preset` | 内置 preset：`deepseek` 或 `openrouter`（设置后 `type` 可省） |
| `api_key_env` | API key 所在环境变量名（推荐） |
| `api_key` | 可选：内联明文 key（不推荐，仅本地无鉴权端点用） |
| `base_url` | provider base URL；普通 `chat_completions` 必填，preset / Anthropic / OpenAI 可省 |
| `defaults` | provider 级默认，生成参数和 runtime 配置都可放这里作回退 |
| `models.<alias>.model_name` | 必填：真实模型名 |
| `models.<alias>.params` | 透传给 LLM 请求的生成参数（model 覆盖 provider `defaults`） |
| `models.<alias>.capabilities` | 可选：能力声明，见 4.5 |
| `token_budget` | runtime 上下文预算（model 顶层可覆盖 provider `defaults`） |
| `compact_threshold` | 达到预算比例后触发 compact，取值 0~1，默认 `0.9` |
| `max_steps` | 单轮最大自动执行节点数，默认不限制 |

`type` 描述的是 **API 适配器形状**，不是厂商名：`chat_completions` 适用 DeepSeek / OpenRouter / vLLM / 本地等所有 OpenAI Chat Completions 兼容端点（普通 alias 必须填 `base_url`）；`anthropic_messages` 用于 Anthropic Messages API；`openai_responses` 用于 OpenAI Responses API。内置 preset 名只有 `deepseek` / `openrouter`，写在 `preset` 字段，不能写进 `type`。

`preset` 让 alias 复用内置 provider 的默认 base URL、key 回退和默认生成参数：`deepseek` preset 默认带 `thinking.type=enabled` + `reasoning_effort=high`；`openrouter` preset 默认带 `reasoning.effort=medium`，并为每次请求注入按 run 稳定的 `session_id`（利于 sticky routing 和 cache 命中）。

### 4.4 `safety_review` —— fs_auto_safety 审查模型

`fs_auto_safety` 审批档下，命令在需要人工审批前会先经一次 LLM 安全审查。顶层 `safety_review` 指定这个审查用的模型：`provider` 必填（`providers` 下的别名或内置 preset），`model` 可选（省略时用该 provider 默认），`timeout_seconds` 可选（默认 12，建议不超过 20）。可以配一个便宜快的小模型以降低审查延迟和成本：

```json
{
  "safety_review": {
    "provider": "deepseek",
    "model": "flash",
    "timeout_seconds": 20
  }
}
```

整节可选：不配置时 `fs_auto_safety` 会回落用主会话模型做审查。审查模型的 key 缺失不会阻断启动——只有真正进入 `fs_auto_safety` 触发审查时才降级为“审查不可用”并回落人工审批，绝不因失败而自动放行。

### 4.5 `capabilities` —— 能力声明

`capabilities` 用于**修正 / 收窄**模型能力，只覆盖显式写出的字段，其余继承 adapter 默认（不写或写 `null` 都表示继承）。常用于本地或非标准端点：

| 字段 | 类型 | 影响 |
|---|---|---|
| `tool_calling` | bool | `false` 时携带工具或历史含 tool loop 会直接报错 |
| `reasoning` | bool | `false` 时过滤 reasoning/thinking 参数，不回传历史 thinking block |
| `vision` | bool | `false` 时消息含图片输入会直接报错 |
| `parallel_tool_calls` | bool | `false` 时过滤 `parallel_tool_calls` 参数 |
| `context_window` | int | 用 `min(token_budget, context_window)` 收窄上下文预算 |
| `max_output_tokens` | int | 请求构造时把 `max_tokens` cap 到该值 |

```json
{
  "models": {
    "local-qwen": {
      "model_name": "Qwen3.6-27B",
      "capabilities": {
        "tool_calling": true,
        "vision": false,
        "reasoning": false,
        "context_window": 128000,
        "max_output_tokens": 8192
      }
    }
  }
}
```

### 4.6 优先级与环境变量

选择优先级：`--provider` / `--model` > `active` > 内置 `deepseek`。生成参数 / runtime 优先级：CLI flag（仅 `--token-budget` / `--compact-threshold` / `--max-steps`）> 文件（model > provider `defaults`）> 内置默认。参数类环境变量已全部废除（见第 3 节列表），请改用 `params`。仍生效的 env 只有 `*_API_KEY`（鉴权）、`*_BASE_URL`（传输回退）和 `LLM_USER_AGENT`（User-Agent 回退）。

## 5. 启动

进入你希望 Austere 操作的项目目录：

```bash
cd /path/to/your/project
austere
```

默认 provider 取 `setting.json` 的 `active`；如果没有配置文件，则使用内置 DeepSeek 默认。也可以指定 provider 或 model。`--provider` 可以是内置名（`deepseek` / `openrouter`）或 `setting.json` 里定义的 provider 别名，`--model` 对应该 provider 下的 model 别名（用别名时）：

```bash
austere --provider openrouter --model gpt-mini
austere --provider deepseek --model flash
austere --provider local-chat --model qwen    # 本地端点：需先在 setting.json 定义该别名
```

选择工具模式（默认在 Linux/macOS 上为 `sandbox`，无沙箱后端时自动降级为 `host`，详见第 8 节）：

```bash
austere --tool-mode host        # 强制 host 模式，无 OS 隔离
austere --tool-mode sandbox     # 显式要求沙箱；无后端时直接报错而非降级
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

禁用 Agent 自主进入 plan 模式：

```bash
austere --no-auto-plan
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
| `/stats` | 查看 run、step、token 统计（含 prompt cache 命中） |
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
| `/plan <task>` 或 `@planner <task>` | 先生成计划，确认后再执行；`/plan`（无参）显式退出 plan 模式 |

快捷键：

- `Shift+Tab`：切换审批模式。
- `Ctrl+J`：输入多行内容。
- `Ctrl+V`：粘贴剪贴板里的图片作为下一条输入的附件（WSL 下经 interop 读取 Windows 剪贴板；Windows Terminal 下可改用 `Alt+V`）。
- `Ctrl+L`：清空当前输入框。
- `Esc`：请求停止当前模型回复或工具调用。

## 7. Plan 模式

复杂任务建议先让 Austere 生成计划：

```text
/plan 重构配置加载逻辑，并补充测试
```

Plan 模式是一个贯穿多个用户回合的持久状态标志。进入后：

1. 规划阶段只使用 safe、read-only 和 user-input 工具，不会写文件、执行命令或调用危险工具；必要时通过 `ask_user_question` 请求澄清或决策。
2. Agent 通过 `write_plan` 起草一个命名 plan 文件（位于 `austere://plans/<name>.md`），再用 `update_plan` 做增量修订。
3. Agent 调用无参 `exit_plan_mode()` 提交——**这一步的审批面板就是计划审阅**：面板展示 plan 文件的当前内容，批准即在同一个 run 内以完整工具面执行；带反馈拒绝会把反馈作为工具结果回给模型让它继续改文件；取消则回到提示符，仍留在 plan 模式。

普通用户输入不会退出 plan 模式（澄清对话仍在 plan 模式内），只有批准的 `exit_plan_mode`、无参 `/plan`，或 SDK 的 `exit_plan_mode()` 会清除标志。已批准的计划会在其 URI 上跨 compaction 存活，执行阶段可用 `read_file` 重新读取。

除了 `/plan` 和 `@planner`，Agent 也可以在判断任务需要先规划时，通过 SAFE 的 `enter_plan_mode` 工具自行进入 plan 模式。每个用户回合最多自动进入一次；如果不希望 Agent 自主进入，可用 `--no-auto-plan` 关闭。

## 8. 工具、沙箱与审批

### 工具模式

内置文件系统和执行工具有两种模式：

- **`sandbox`（Linux/macOS 默认）**：把 shell 命令包进 OS 沙箱（macOS 用 `sandbox-exec` 的 Seatbelt，Linux 用 bubblewrap）。workspace 根加上 per-call runtime 目录、`/tmp`、`/var/tmp` 可写，其余文件系统可读但不可写。沙箱内 git 元数据只读（`git init` / `git clone` 到 workspace 会失败），git 状态变更需走 `sandbox=false` 或 host 模式。**注意：沙箱不隔离网络**，host 本地服务和外部主机仍可达。
- **`host`**：无 OS 隔离，命令直接在主机上运行。

不带 `--tool-mode` 时默认走 `sandbox`，若当前平台没有沙箱后端（如 Windows）则带一行提示自动降级为 `host`。显式 `--tool-mode sandbox` 在无后端主机上会直接报错，不降级。

额外可写目录可通过 `setting.json` 的 `sandbox.writable` 或 `--sandbox-writable`（逗号分隔）配置，它们被当作 workspace 根对待（git 元数据仍只读），并在启动时做 fail-closed 校验（仅限已存在目录，围绕 HOME/`/etc`/`~/.ssh` 等有硬性拒绝表）。host 模式会忽略该配置并给出警告。

`bash` / `shell` 支持 per-call `sandbox=false` 逃逸：当操作确实需要 host 访问且没有沙箱内替代方案时，可请求在沙箱外的主机上运行单条命令。它解析为 `DANGEROUS`（需人工审批，`auto` 仍自动放行），不应仅为图方便或绕过并非沙箱导致的失败而使用。

### 审批模式

Austere 需要写文件、执行命令、联网或调用高风险工具时，会根据审批模式请求确认。

- `manual`：高风险操作需要人工确认。
- `fs_auto`：文件系统操作可自动批准，其他高风险操作仍需确认。
- `fs_auto_safety`：在 `fs_auto` 基础上，对达到审批门槛的执行工具命令先做一次 LLM 安全审查——判定 `safe` 时一次性自动放行，`uncertain` / `dangerous` 落回人工审批；审查失败或超时始终降级为人工审批，绝不自动放行。真正被沙箱限制的 first-party bash/shell 命令会用收窄的安全画像审查（本地编辑/测试/构建更容易判为 `safe`）。该模式所用的审查模型通过 `setting.json` 的 `safety_review` 配置，缺失时降级为不可用，不会阻塞启动。
- `auto`：更宽松的自动批准模式。

审批不是 OS 级隔离的替代：即便在沙箱内，真正的防线仍是逐条审批。不可信任务建议保持默认 `sandbox` 模式，并配合谨慎的审批。

bash/shell 审批时可以选择记住命令前缀。Austere 会把规则写到项目本地：

```text
.austere/bash_approval_prefixes.local.json
```

注意：`fs_auto_safety` 的 `safe` 自动放行是一次性的，不会写入命令前缀存储。

## 9. 内置工具概览

Filesystem 工具：

```text
read_file
find_files
list_directory
search        # 检测到 ripgrep 时注册为 rg，否则为纯 Python grep
file_info
write_file
update_file
```

`update_file` 使用精确字符串替换：

```text
file_path
old_string
new_string
replace_all
```

文本搜索工具会在启动时择一注册：`PATH` 上有 `rg` 时使用 ripgrep（尊重 `.gitignore`，支持 `glob` / `file_type` / `fixed_strings` / `no_ignore` / `hidden` 等原生参数），否则使用纯 Python `grep`（`include` / `exclude` / `literal` / `no_default_exclude`）。两者都会默认排除 `.git`、`node_modules`、`.venv`、`__pycache__` 等噪声目录，TUI 中统一显示为 `search`。

只读 Git 工具：

```text
git_status
git_log       # 支持 from_ref / to_ref 区间查询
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
skill         # 内置 code-review 等按需加载的指令手册
```

Web 工具：

```text
web_search
web_fetch
```

POSIX 默认提供 `bash` 工具，Windows 默认提供 `shell` 工具。后台执行优先使用 `run_in_background`，再用 `bash_output` / `shell_output` 和 `bash_kill` / `shell_kill` 读取或停止。后台任务会记录发起它的 run，output / kill 会拒绝其他 run 拥有的任务。

## 10. Markdown Memory 和 `austere://` 资源

默认开启跨 run 的 Markdown memory，存放在：

```text
~/.austere/memory/
```

其中包括全局 memory 和按 workspace 区分的项目 memory。模型会看到 memory 根、索引和使用规则；需要读写时通过 filesystem 工具访问：

```text
austere://memory/
austere://memory/global/
austere://memory/projects/<workspace_id>/
```

如果不希望启用 memory：

```bash
austere --no-memory
```

工具输出也可能以 `austere://` resource URI 形式保留，便于在上下文中引用截断后的完整内容。plan 模式的计划文件也在 `austere://plans/` 下，可用 `read_file` 读取。

## 11. 图片附件

发送截图或图片：

```text
/attach ./screenshot.png
帮我分析这个截图里的问题
```

也可以直接用 `Ctrl+V` 把剪贴板里的图片粘贴为下一条输入的附件（WSL 下经 interop 读取 Windows 剪贴板；Windows Terminal 下可改用 `Alt+V`）。

限制：

- 当前只支持图片文件。
- 单张图片上限 10 MiB。
- 图片会进入 artifact store，历史上下文中只保留摘要。

## 12. MCP 扩展

默认不会加载外部 MCP server。需要额外工具时：

```bash
austere --mcp-config /path/to/mcp.server.json
```

MCP config 支持 `stdio`、`streamable-http` 和 SSE。外部 MCP 工具名不能和 Austere 内置工具名冲突。带 bearer token 的 server 可通过环境变量传 token。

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

限制 Agent 的工具面（例如 headless 场景下屏蔽交互式工具）：

```python
result = await austere.ask(
    "整理这个目录并生成报告",
    workspace="./my-project",
    tool_selection={"deny": ["ask_user_question"]},
)
```

`tool_selection` 支持按工具名或风险集 allow/deny（deny 优先），在 listing 层过滤，被移除的工具不会到达 LLM。headless 调用方常用它来屏蔽 `ask_user_question` 等 `USER_INPUT` 工具——这类工具永不自动放行，否则会卡住无人值守的运行。

SDK 默认审批策略是 `deny`，默认工具模式是 `host`。需要允许文件修改时：

```python
result = await austere.ask(
    "修改 README 并补充示例",
    workspace="./my-project",
    approval="fs_auto",
)
```

SDK 默认读取 `~/.austere/setting.json`。需要完全显式配置时可传 `read_settings=False`；测试或嵌入场景可用 `settings_file=...` 指向专用配置。

## 14. 注意事项

- Python 3.12 是最低版本要求。
- 发布包是 Cython platform wheel，不是 pure Python wheel。
- 内置工具模式默认在 Linux/macOS 上为 `sandbox`（无沙箱后端时自动降级为 `host`）；传 `--tool-mode host` 可强制回到旧默认。SDK/headless 默认仍为 `host`。
- 沙箱不隔离网络：host 本地服务和外部主机仍可达。受控网络隔离是后续单独的一块。
- `preview_update_file` 工具已移除；请用 `update_file`，人工仍可通过审批预览看到完整 diff。
- `--run-store file` 已移除；默认使用 SQLite，如需不落盘请用 `--run-store memory`。
- `--trust` 标志已移除。真正的防线是逐条审批，不可信任务请保持默认 `sandbox` 模式。
- Windows host 模式使用 `shell` 工具，优先 PowerShell，找不到时回退到 `cmd.exe`。
- Windows 无 OS 沙箱后端，运行在 host 模式。
- rollback 只能精确恢复 first-party filesystem `write_file` / `update_file` 记录到的文件变更；命令、网络、第三方工具副作用只会提示风险，不会自动撤销。

## 15. 常见问题

### 启动时报 API key not found

确认当前 provider 对应的环境变量已设置：

- DeepSeek：`DEEPSEEK_API_KEY`
- OpenRouter：`OPENROUTER_API_KEY`
- Anthropic：`ANTHROPIC_API_KEY`
- OpenAI：`OPENAI_API_KEY`

本地 Chat Completions 端点通常不需要真实 API key（可在 setting.json 别名里写 `"api_key": "not-needed"`），但需要别名 `base_url` 指向的服务可访问。

### 命令在沙箱里写文件失败

默认 `sandbox` 模式下只有 workspace 根、runtime 目录、`/tmp`、`/var/tmp`（及配置的额外可写根）可写，其余路径只读，git 元数据也只读。如果操作确实需要写到这些位置或访问 host：

- 把目标目录加入 `sandbox.writable` / `--sandbox-writable`；或
- 对确需 host 访问的单条命令使用 `sandbox=false`（需审批）；或
- 用 `--tool-mode host` 启动（无 OS 隔离，谨慎使用）。

失败的沙箱前台命令若匹配写拒绝特征，输出里会带 `[sandbox hint]`，模型会据此改用 `sandbox=false` 重发。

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

Agent 会起草计划文件，并在调用 `exit_plan_mode` 时弹出审批面板供你审阅；批准后才进入执行。

### 如何继续上次对话

使用：

```bash
austere --resume
```

或：

```bash
austere --resume RUN_ID
```
