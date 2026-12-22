# Austere

Austere 是 LLM agent 运行时，提供终端 CLI、Python SDK 和供其他语言应用接入的 stdio Host。
三种入口使用同一套核心，支持流式输出、异步审批／问答、停止／超时和存档恢复。
Host 通过 JSON-RPC 2.0 开放 SDK 会话，不启动终端界面。

[English](README.md)

## 快速开始

源码开发需要 Python ≥ 3.12 和 [uv](https://docs.astral.sh/uv/)。在 Austere 仓库中执行：

```bash
uv sync
```

在**目标项目**的 `.env` 或 shell 环境中配置凭据：

```dotenv
DEEPSEEK_API_KEY=replace-with-your-key
```

CLI 从当前工作目录加载 `.env`，文件值覆盖已有同名 shell 值。
模型和生成参数写在 `~/.austere/setting.json`，不再使用旧参数类环境变量；不要提交真实 key。

在希望 agent 操作的项目目录中运行：

```bash
cd /path/to/your/project
uv run --project /absolute/path/to/Austere austere
```

将路径替换为实际目录。`uv sync` 只准备仓库环境，不安装全局命令。
如果已经用 `uv tool install` 安装兼容的平台 wheel，则可直接使用 `austere`。

启动后直接对话。`/help` 列出命令和快捷键，`/exit` 退出。

> OS 沙箱限制写入，不隔离网络或所有读取；工具执行设置 `tool_mode="host"` 关闭 OS 隔离。
> 该设置与 stdio Host 进程是两个不同概念。
> 审批模式也会影响保护：`auto` 省略普通人工审批，LLM 安全审查不是安全边界。

## 嵌入 Austere

Python 应用使用 `ClientConfig` 和 `Client`，见 [SDK 示例](doc/sdk_examples.md)。
其他语言的应用可以将 `austere-host`（或 `python -m austere.host`）作为子进程启动，
通过 stdin/stdout 通信。源码开发时，使用
`uv run --project /absolute/path/to/Austere austere-host` 启动。
配置与生命周期规则见 [Host 协议](doc/host_protocol.md)，
完整会话接入见 [TypeScript 示例](doc/host_example.ts)。

## 文档

| 读者／任务 | 阅读入口 |
|---|---|
| CLI 用户 | [当前用户指南](doc/user_guide.md)：安装、命令、模型、审批、恢复与后台工作 |
| 配置 | [setting.json](doc/setting_json/README.md)、[MCP 配置](config/README.md) |
| Python 嵌入 | [SDK 示例](doc/sdk_examples.md)、[SDK 契约](doc/agent_reference.md#sdk-api) |
| 跨语言嵌入 | [Host 协议](doc/host_protocol.md)、[TypeScript 示例](doc/host_example.ts) |
| 项目开发 | [架构](doc/v2_architecture.md)、[按任务查阅的运行时参考](doc/agent_reference.md)、[AGENTS.md](AGENTS.md) |
| 前端 | [会话与事件接入](doc/frontend_integration.md)、[TUI 契约](doc/tui_contract.md) |
| Prompt 与研究 | [Prompt 治理](doc/prompt_governance.md)、[研究图](doc/research_graph.md) |
| 验证与发布 | [0.9.0 发布说明](release_note/v0.9.0/changelog.zh.md)、[测试布局](doc/test_suite_layout.md)、[GitHub Actions](doc/github_ci.md)、[GitLab CI 与 wheel 构建](doc/gitlab_ci.md) |
| 历史背景 | [版本日志与指南](release_note/)、[设计笔记](doc/notes/README.md)、[问题记录](doc/issues/README.md)；它们是快照，不代表当前行为 |

## 项目结构

```text
austere/
├─ core/   runtime · orchestration · context · llm · tools · persistence · prompts · resources · skills
├─ api/    公共 SDK：ClientConfig / ask / Client / 结果与事件
├─ host/   公共 SDK 的 stdio JSON-RPC 适配器 · 生成的 TypeScript 类型
├─ app/    CLI · REPL · 装配 · AgentSession · ports 与 view models
└─ tui/    终端适配器：Rich + prompt_toolkit，消费 typed events 与 views
```

只有 `austere/app/cli.py` 构造终端适配器。Python 应用和 stdio Host 使用公共 SDK，
不依赖终端渲染实现。

## 许可证

Austere 采用 [MIT 许可证](LICENSE)。
