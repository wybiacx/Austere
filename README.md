# Austere

Austere 是一个 runtime-first 的 LLM agent 框架和命令行 REPL。它把 agent 执行拆成清晰的运行时、图编排、上下文投影、工具策略、MCP Provider、TUI 渲染和本地持久化层，而不是把所有逻辑塞进一个大型 Agent 类。

当前默认交互入口是 `Austere` CLI，内置 ReAct 图运行；PlanSolve 和 Reflection 图也保留在 `austere.core.agents` 中，可作为可复用 graph builder 使用。

## 安装

```bash
uv sync
```

## 环境变量

| 变量 | 用途 |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API key |
| `DEEPSEEK_BASE_URL` | 可选，默认 `https://api.deepseek.com/v1` |
| `OPENROUTER_API_KEY` | OpenRouter API key |
| `OPENROUTER_BASE_URL` | 可选，默认 `https://openrouter.ai/api/v1` |
| `TAVILY_API_KEY` | 可选，MCP `web_search` 工具使用 |
| `MCP_FS_TOKEN` | 可选，HTTP filesystem MCP server bearer token |
| `MCP_BASH_TOKEN` | 可选，HTTP bash MCP server bearer token |
| `AUSTERE_PYTHON` | 可选，JSON MCP 配置中 stdio server 使用的 Python 命令；未设置时使用当前解释器 |

本地 vLLM provider 不需要真实 API key，默认 base URL 在 `austere/app/config.py` 中配置。

## 运行

在源码目录中，推荐使用模块入口启动；这个方式不依赖当前虚拟环境是否已经刷新 console script：

```bash
uv run python -m austere
uv run python -m austere --resume
uv run python -m austere --resume <RUN_ID>
uv run python -m austere --no-mcp
uv run python -m austere --mcp-mode sandbox
uv run python -m austere --mcp-config config/mcp.servers.json
uv run python -m austere --provider openrouter
uv run python -m austere --token-budget 16000 --compact-threshold 0.8
```

安装为包或激活已同步的 `.venv` 后，也可以直接执行 `austere`。`pyproject.toml` 中的 console script 入口是 `austere = "austere.app.cli:main"`。

```bash
uv run austere
uv run austere --resume
```

默认行为：

- provider: `deepseek`
- model: `deepseek-v4-pro`
- MCP: 启用
- MCP mode: `host`
- workspace: 当前目录
- run snapshot: `~/.austere/<run_id>/snapshot.json`

## 测试和格式化

```bash
uv run pytest
uv run pytest tests
uv run pytest tests/tui
uv run ruff check .
uv run ruff format .
```

## 项目结构

```text
austere/
├── core/              # runtime、graph、context、LLM、tools、MCP、persistence
├── app/               # CLI、REPL loop、runtime 装配、graph runner
├── tui/               # Rich/prompt_toolkit TUI、approval UI、tool renderer
└── logging.py         # logging 配置

config/
├── mcp.servers.json   # 混合 MCP server 配置示例
└── README.md          # MCP 配置说明

doc/
├── architecture.md          # 当前独立项目架构速览
├── v2_direction.md          # 设计方向和迁移背景
├── v2_architecture.md       # 分层架构和关键机制
└── v2_current_structure.md  # 当前代码结构说明

tests/
├── test_*.py          # core/app 回归测试
└── tui/               # TUI 回归测试
```

## 核心模型

Austere 的核心抽象包括：

- `Run` / `RunState` / `Step` / `Event`
- `Graph` / `CompiledGraph` / `GraphEngine`
- `Node` / `LLMNode` / `ToolNode` / `ContextGateNode` / `SummarizeNode`
- `MemoryStore` / `ContextBuilder` / `ContextWindow`
- `ToolProvider` / `ToolExecutor` / `PolicySet` / `ToolObservation`
- `Artifact` / `ArtifactRef` / `ArtifactStore`
- `RunSnapshot` / `FileRunStore`

ReAct 当前图结构：

```text
gate -> [llm | compact]
llm -> [tools | END]
tools -> gate
compact -> gate
```

`gate` 会在普通 LLM 调用前检查上下文 token 预算；溢出或用户强制 compact 时进入 `compact`，由 `SummarizeNode` 生成 summary，再回到 `gate`。

## 工具和 MCP

默认 local tools 位于 `austere.core.tools.builtins`。MCP Provider 位于 `austere.core.tools.providers.mcp`，默认 stdio server module path 是：

```text
austere.core.mcp.servers.safe_server
austere.core.mcp.servers.filesystem_server
austere.core.mcp.servers.bash_server
```

工具执行统一经过 `ToolExecutor.execute()`，默认策略会对 `WRITES_FS`、`RUNS_CODE`、`DANGEROUS` 风险工具请求人工审批。TUI 审批面板会对 `write_file`、`update_file`、`run_bash` 展示可审查内容。

## 当前限制

- resume 粒度是 node boundary，不保证 LLM stream 中途恢复。
- 危险工具调用还没有完整 invocation journal，因此不保证 mid-tool crash 的 exactly-once 语义。
- bash sandbox 具备路径检查、命令 blocklist、资源限制、敏感环境过滤、输出截断和部分平台上的网络隔离，但不是所有平台上的完整文件系统沙箱。
