# Austere

**审批、回滚、恢复、计划审阅是运行时契约，不是 UI 功能。**

Austere 是一个跑在终端里的 LLM agent，也是一个 runtime-first 的 agent 框架：
同一套核心既驱动 CLI REPL，也能通过 Python SDK headless 嵌入。
公共 SDK 支持 `ClientConfig`、多轮与流式输出、异步审批／问答、停止／超时和存档恢复；
用法见独立的 [SDK 使用示例](doc/sdk_examples.md)，接口契约见 [SDK API](doc/agent_reference.md#sdk-api)。

[English → README.md](README.md)

## 快速开始

需要 Python ≥ 3.12 和 [uv](https://docs.astral.sh/uv/)。

**1. 安装 uv**

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows PowerShell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

**2. 安装依赖** —— 在 Austere 仓库目录执行：

```bash
uv sync
```

**3. 配置 API key** —— Austere 读取**当前工作目录**下的 `.env`（优先级高于 shell 环境变量）。
`.env` 只放 API key 和 base URL，模型参数写在 `~/.austere/setting.json`。

```dotenv
DEEPSEEK_API_KEY=sk-...
# OPENROUTER_API_KEY=sk-or-...   ANTHROPIC_API_KEY=sk-ant-...   OPENAI_API_KEY=sk-...
```

**4. 在你想让 agent 操作的项目目录里启动** —— 工作目录就是默认 workspace：

```bash
cd path/to/your/project
austere                                  # 或：uv run --project path/to/Austere austere
```

启动后直接对话。`/help` 列出所有命令，`/exit` 退出。

> 执行工具不是安全边界。OS 沙箱把写入限制在 workspace 内，但不隔离网络；host 模式则完全没有隔离——
> 真正的防线是逐条人工审批。

## 文档

| 文档 | 内容 |
|---|---|
| [`release_note/v0.7.0/user_guide.md`](release_note/v0.7.0/user_guide.md) | 用户指南：安装、`setting.json`、REPL 命令、快捷键、审批模式、工具、后台任务、SDK、常见问题 |
| [`doc/setting_json/README.md`](doc/setting_json/README.md) | `setting.json` 完整 schema、preset、capabilities 与可直接复制的模板 |
| [`doc/v2_architecture.md`](doc/v2_architecture.md) | 分层、图与数据流、工具策略、TUI 事件、持久化、沙箱 |
| [`doc/agent_reference.md`](doc/agent_reference.md) | 环境、LLM、SDK API、构建发布、持久化、上下文投影、工具/MCP、skills、memory |
| [`doc/frontend_integration.md`](doc/frontend_integration.md) | `RunEventSink` 生命周期、事件目录、非终端前端接入 |
| [`doc/tui_contract.md`](doc/tui_contract.md) | `austere/tui/` 分层、token 层、i18n 契约、渲染快照流程 |
| [`doc/test_suite_layout.md`](doc/test_suite_layout.md) · [`doc/gitlab_ci.md`](doc/gitlab_ci.md) | 测试归属规则 · CI 流水线与发布流程 |
| [`AGENTS.md`](AGENTS.md) | 注入给编码 agent 的仓库约束，以及常用命令 |
| [`doc/notes/`](doc/notes/) | 非权威归档：设计笔记与已完成的计划，留存当时的决策——记录历史，不代表当前行为 |
| [`release_note/`](release_note/) | 各版本更新日志（中英文） |

## 项目结构

```text
austere/
├─ core/   纯运行时：runtime · orchestration · context · llm · tools · persistence · agents · skills
├─ api/    公共 Python SDK 边界：austere.ask / austere.Client
├─ app/    装配与会话协议：CLI · REPL · runners · AgentSession
└─ tui/    终端适配器：Rich + prompt_toolkit，只消费 view models 与事件
```

只有 CLI 入口 `austere/app/cli.py` 会构造终端适配器，因此 headless、Web 和 SDK 嵌入
都能复用同一份 `app` 层。
