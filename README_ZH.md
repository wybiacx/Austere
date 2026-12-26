# Austere

[English](README.md)

Austere 是一款运行在终端中的 Coding Agent，能够理解项目、修改代码、执行命令并验证变更。同时提供 Python SDK 和跨语言 stdio Host，支持构建自己的 Agent 应用。

## 快速开始

准备好模型服务商提供的 **API Key 和模型名称**。使用官方服务时，向导会填好接口地址。无需手写 JSON 或配置环境变量。

### 1. 安装一次

**一键安装最新版**。选择对应系统的命令，脚本会自动准备 uv、Python 和 Austere。如果[最新 Release](https://github.com/wybiacx/Austere/releases/latest) 尚未发布或缺少对应的安装脚本，请使用下方的源码安装方式。

已安装 Austere 的用户请先看 [0.10 升级指南](release_note/v0.10.0/user_guide.md#upgrade)。

macOS / Linux

```sh
curl -fsSL https://github.com/wybiacx/Austere/releases/latest/download/install.sh | sh
```

Windows PowerShell

```powershell
& ([scriptblock]::Create((New-Object Net.WebClient).DownloadString('https://github.com/wybiacx/Austere/releases/latest/download/install.ps1')))
```

**使用当前源码**时，先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，在 Austere 仓库根目录执行以下命令。它会自动准备 Python 3.12。

```sh
uv tool install --python 3.12 .
uv tool update-shell
```

### 2. 在目标项目开始对话

在希望 Austere 操作的项目目录打开新终端，运行：

```sh
austere
```

首次启动会显示英文向导。选择发放密钥的服务商，确认地址后输入 API Key（输入时不显示），再输入模型 ID，按回车保存。部分服务还需区分站点。自定义服务选择对应的 Custom 选项并填写 API 地址。

看到输入框后，试试说「你好，请只回复已连接」。收到回复就表示模型连接成功。下次在任意项目运行 `austere` 即可。

| 想做什么 | 操作 |
|---|---|
| 更换默认模型、服务商或密钥 | 在终端运行 `austere init` |
| 查看帮助、临时切换模型、退出 | 在会话中输入 `/help`、`/model`、`/exit` |
| 恢复最近的会话 | 在终端运行 `austere --resume` |

向导把密钥以明文保存在仅限当前用户访问的 `~/.austere/credentials.json`，CLI 与 Python SDK 默认共用。已有可用配置会跳过向导。详见[安装与排障](doc/user_guide.md#安装与启动)和[凭据规则](doc/setting_json/README.md#连接与鉴权)。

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
| 验证与发布 | [0.10.0 发布说明](release_note/v0.10.0/changelog.zh.md)、[测试布局](doc/test_suite_layout.md)、[GitHub Actions](doc/github_ci.md)、[GitLab CI 与 wheel 构建](doc/gitlab_ci.md) |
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
