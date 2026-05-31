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
uv run python -m austere --provider local --model Qwen3.6-27B --no-mcp
uv run python -m austere --token-budget 16000 --compact-threshold 0.8
uv run python -m austere --minimal-env --env-allow PATH,VIRTUAL_ENV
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

REPL 内置命令：

```text
/help
/messages
/clear
/stats
/compact
/summary
/tools
/save
/runs
/resume [RUN_ID|latest]
/approval
/exit
```

`Shift+Tab` 可以切换审批模式；在审批菜单中切到 auto 时会批准当前工具调用。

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
│   └── frontend.py    # Frontend Protocol + NullFrontend（app↔UI 的唯一契约）
├── tui/               # TerminalFrontend (Rich/prompt_toolkit)、display、tool renderer
│   └── frontend.py    # TerminalFrontend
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
- `Frontend` Protocol / `NullFrontend` / `TerminalFrontend`

ReAct 当前图结构：

```text
gate -> [llm | compact]
llm -> [tools | END]
tools -> gate
compact -> gate
```

`gate` 会在普通 LLM 调用前检查上下文 token 预算；溢出或用户强制 compact 时进入 `compact`，由 `SummarizeNode` 生成 summary，再回到 `gate`。

## 工具和 MCP

`--no-mcp` 使用 `austere.core.tools.builtins` 中的本地安全工具：

```text
calculator
get_current_time
text_count
regex_match
json_parse
date_math
hash_text
```

MCP Provider 位于 `austere.core.tools.providers.mcp`。默认 stdio server module path 是：

```text
austere.core.mcp.servers.safe_server
austere.core.mcp.servers.filesystem_server
austere.core.mcp.servers.bash_server
```

host 模式默认启用 `safe`、`filesystem`、`bash` 三组 MCP server；sandbox 模式默认只启用 `safe`。`--mcp-config` 可以加载 JSON 配置，支持 `stdio`、`streamable-http`、headers、bearer auth、环境变量占位、server default risk 和 per-tool risk override。

工具执行统一经过 `ToolExecutor.execute()`，默认策略会对 `WRITES_FS`、`RUNS_CODE`、`DANGEROUS` 风险工具请求人工审批。当前 MCP shell 工具名是 `bash`；TUI 同时保留 `run_bash` 渲染器兼容旧命名。审批面板会对 `write_file`、`update_file`、`bash`/`run_bash` 展示可审查内容。

## 恢复语义

`RunState.current_node` 是 node-boundary resume contract。每个 node 执行前写入即将运行的 node，路由成功后写入下一个 node，图完成后置为 `None`。

`RunState.pending_tool_calls` 是 `LLMNode` 和 `ToolNode` 之间的协议。如果一次运行在模型已经输出 tool calls、但工具结果尚未写入时被 `Ctrl+C`、`max_steps` 或异常打断，runtime 会记录 `cancel_reason`。下一次新用户输入会先把未完成 tool calls 补成 synthetic denied `ToolObservation`，再把新输入作为 redirect 追加进 memory。使用 `/resume` 则继续从保存的 node boundary 往下跑。

## 当前限制

- resume 粒度是 node boundary，不保证 LLM stream 中途恢复。
- 危险工具调用还没有完整 invocation journal，因此不保证 mid-tool crash 的 exactly-once 语义。
- bash sandbox 依赖 Linux `unshare --net` 做网络隔离；没有 `unshare` 时会启动失败。host bash 具备路径检查、命令 blocklist、资源限制、敏感环境过滤和输出截断，但不是完整文件系统沙箱。
