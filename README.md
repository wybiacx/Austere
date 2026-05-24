# Agentic Learn

从零构建 LLM Agent 框架的学习项目。通过逐步实现工具调用、记忆管理、流式输出等核心能力，深入理解 AI Agent 的工作原理。

## 快速开始

```bash
# 安装依赖
uv sync

# 配置环境变量
cp .env.example .env
# 编辑 .env，填入你的 API Key

# 启动统一 REPL（默认 ReAct 模式，可随时切换）
PYTHONPATH=. python main.py
PYTHONPATH=. python main.py --provider openrouter --model openai/gpt-5.4-mini
PYTHONPATH=. python main.py --provider local --stream      # 本地 vLLM（无需 API Key）

# MCP 模式（工具运行在独立子进程中；sandbox 默认只启用 safe tools）
PYTHONPATH=. python main.py --mcp                                   # sandbox 模式（safe tools only）
PYTHONPATH=. python main.py --mcp --mcp-mode host \                 # host 模式，限定工作目录
    --mcp-workspace /home/user/projects
PYTHONPATH=. python main.py --mcp --stream                          # MCP + 流式输出

# v2 runtime-first 原型
uv run pytest tests/v2
PYTHONPATH=. uv run python tests/v2/react_playground.py
```

## 环境变量

| 变量 | 说明 |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API 密钥 |
| `DEEPSEEK_BASE_URL` | DeepSeek 接口地址，默认 `https://api.deepseek.com/v1` |
| `OPENROUTER_API_KEY` | OpenRouter API 密钥 |
| `OPENROUTER_BASE_URL` | OpenRouter 接口地址，默认 `https://openrouter.ai/api/v1` |
| `TAVILY_API_KEY` | Tavily 搜索 API 密钥（供 `web_search` 使用；MCP safe_server 启动时会显式转发该变量） |
| （无需配置） | `--provider local` 连接本地 vLLM 服务（默认 `http://192.168.192.124:8000/v1`），无需 API Key |

## 项目结构

```
agentic_learn/
├── app/                        # REPL 应用层（不含终端渲染细节）
│   ├── config.py               #   默认模型、角色提示词、provider/env 解析
│   ├── runtime.py              #   Tool/MCP 生命周期 + Agent 懒加载构造
│   ├── repl.py                 #   主 REPL loop 和模式分发
│   ├── commands.py             #   /mode /messages /clear /stats 等命令
│   ├── runners.py              #   调用各 Agent run/run_stream 的适配层
│   └── state.py                #   REPL 可变状态（mode、轮数、stream 等）
├── tui/                        # 终端 UI 层（prompt_toolkit + markdown 渲染）
│   ├── style.py                #   样式、命令补全、底部状态栏
│   ├── prompt.py               #   PromptSession + async input
│   ├── markdown.py             #   Markdown/table/code block/stream delta 渲染
│   ├── renderer.py             #   banner/help/result/memory 输出
│   └── events.py               #   on_event_styled + 工具授权/结果预览 + clarification
├── core/                       # 核心框架
│   ├── agent/                  # Agent 实现
│   │   ├── base.py             #   基础 Agent：通用 tool-calling 循环
│   │   ├── austere_react.py    #   极简 ReAct：思考 → 行动 → 观察 循环
│   │   ├── austere_plan_solve.py  # Plan-Solve：规划 → 执行 → 总结 三阶段
│   │   └── austere_reflection.py  # 反思型：生成 → 批判 → 改进 多轮迭代
│   ├── llm/                    # LLM 抽象层
│   │   ├── base.py             #   抽象基类（generate / generate_stream）
│   │   ├── openai_compatible.py #  OpenAI 兼容实现（流式解析、reasoning 合并）
│   │   ├── deepseek.py         #   DeepSeek 适配
│   │   ├── openrouter.py       #   OpenRouter 适配
│   │   ├── local_llm.py        #   本地 vLLM 适配（Qwen 等）
│   │   └── factory.py          #   LLMFactory：按 provider 名称创建实例
│   ├── memory/                 # 记忆管理
│   │   └── buffer.py           #   MemoryBuffer：tiktoken 计数的滑动窗口
│   ├── tools/                  # 工具系统（手写学习版）
│   │   ├── base.py             #   ToolRegistry + Schema 管理 + 工具审批标记
│   │   ├── calculator.py       #   安全算术求值
│   │   ├── datetime_tool.py    #   获取当前 UTC 时间
│   │   ├── python_exec.py      #   沙箱化 Python 执行
│   │   ├── web_search.py       #   Tavily 网页搜索
│   │   ├── bash_tool.py        #   隔离环境 Bash 执行
│   │   └── file_ops.py         #   文件读写
│   ├── mcp/                    # MCP 工具系统（独立进程，工程化版）
│   │   ├── client.py           #   MCPToolManager：多 server 连接管理 + 工具发现
│   │   ├── config.py           #   可拔插 server 配置工厂
│   │   └── servers/            #   MCP server 独立进程
│   │       ├── safe_server.py      #   safe web/text/json/date/hash/python tools
│   │       ├── filesystem_server.py #  read_file + write_file（host/sandbox 双模式）
│   │       └── bash_server.py      #   run_bash（host/sandbox 双模式）
│   └── logger.py               # 结构化日志（彩色控制台 + JSON 文件）
├── core_v2/                    # v2 runtime-first 原型（M3）
│   ├── runtime/                #   Run / RunState / Step / Event
│   ├── orchestration/          #   Graph / CompiledGraph / GraphEngine / Node / Dispatch / Policy builder
│   ├── context/                #   MemoryStore / ContextWindow / AdaptiveHistoryBuilder / TokenCounter
│   ├── artifacts/              #   Artifact / ArtifactRef / ArtifactStore
│   ├── tools/                  #   ToolCall / ToolObservation / ToolExecutor / Policy / Provider
│   ├── llm/                    #   复用 v1 LLM 抽象
│   └── agents/                 #   预置 compiled graph（ReAct + compact / PlanSolve / Reflection）
├── tests/                      # 测试与 Playground
│   ├── agent/                  # Agent 测试和交互式 playground
│   ├── llm/                    # LLM 流式推理测试和 E2E 测试
│   ├── mcp/                    # MCP 配置与 safe_server 单元测试
│   ├── tui/                    # TUI 授权选择器和工具结果预览测试
│   ├── v2/                     # core_v2 M0-M3 测试和 playground
│   ├── tools/                  # 工具单元测试
│   └── test_mcp/               # MCP 独立测试脚本（不参与 pytest）
├── main.py                     # 薄入口：CLI 参数解析 + 调用 app.repl
├── pyproject.toml
└── CLAUDE.md                   # Claude Code 协作指南
```

## Agent 类型

### BaseAgent — 通用工具调用循环

基础 Agent，实现完整的 tool-calling 循环：LLM 生成响应 → 解析工具调用 → 执行工具 → 将结果反馈给 LLM，直到 LLM 返回纯文本或达到 `max_iterations` 上限。同时支持 `run()` 和 `run_with_stream()` 两种模式。

### AustereReAct — 极简 ReAct

刻意精简的 ReAct 实现，与 BaseAgent 结构相同但更简单直观。运行模式：Thought → Action → Observation → Thought → ...，适合学习 Agent 核心控制流。支持 `run()` / `run_stream()` 两种方法，`on_event` 回调在关键事件时触发（包含流式增量 `TextDelta` / `ReasoningDelta`）。`AustereReAct` 还支持 `on_tool_approval`，当工具层标记某个工具需要授权时，执行前会交给 UI 或调用方确认。

### AusterePlanSolve — 规划求解

三段式 Agent：**Planner** 用 XML（`<plan>` / `<step>`）制定计划；**Executor** 静默执行各步骤并生成 `<execution>` 报告；**Summarizer** 综合计划与执行结果，输出最终 `<summary>`。三个阶段各使用独立的 `MemoryBuffer`。支持 `run()` / `run_stream()`，流式模式下三个阶段均实时输出。

### AustereReflection — 反思迭代

多轮改进 Agent：**Generator** 生成 `<answer>`（含 `<reasoning>` 和 `<response>`）；**Critic** 从准确性、完整性、逻辑性、精确度四个维度审查并输出 `<critique>`；**Improver** 针对每条批评逐一改进，输出最终答案。支持配置 `reflection_rounds`（默认 2 轮）。支持 `run()` / `run_stream()`，流式模式下三个子阶段均实时输出。

所有 Agent 均使用相同的 `on_event(phase, event_type, detail)` 回调模式。支持的事件类型：`Thinking` / `Tool Call`（流式和非流式均有），`TextDelta` / `ReasoningDelta`（仅流式，逐块增量），`Content`（仅非流式——流式输出由 `TextDelta` 覆盖，无需重复）。`Tool Result` 会在 REPL 中展示前几行预览；`run_bash` 这类工具尾部的 `[exit code: N]` 会被提取到标题上显示，不重复占用正文。

## core_v2 M3 Runtime

`core_v2/` 是 runtime-first 的 v2 原型，和 v1 `core/agent/austere_*` 并存。它当前不接入统一 REPL，主要用于验证 graph/runtime 抽象。

M2/M3 当前已实现：

- `Run` / `RunState` / `Step` / `Event`
- `MemoryStore` (`ItemKind.SUMMARY`, `append_summary`, `latest_summary`, `items_after`) / `ContextWindow` / `FullHistoryBuilder` / `AdaptiveHistoryBuilder`
- `TokenCounter` / `TiktokenCounter`
- `Artifact` / `ArtifactRef` / `ArtifactStore` / `InMemoryArtifactStore`
- `ToolCall` / `ToolInvocation` / `ToolResult` / `ToolObservation`
- `ToolApprovalResult` / `ToolExecutionOutcome` / `ToolAuditKind` / `ToolAuditEvent`
- `ToolProvider` / `LocalToolProvider` / `MCPToolProvider` / `ToolExecutor` / `PolicySet`
- `MCPServerConfig` / `create_default_mcp_server_configs()` / `build_mcp_provider()`
- `Graph` / `Edge` / `ConditionalRoute` / `CompiledGraph` / `GraphEngine`
- `ContextGateNode` / `LLMNode` / `ToolNode` / `SummarizeNode`
- `DispatchContextBuilder` / `PolicyContextBuilder`
- `build_react_graph()` (含前置 context gate + compact route) / `build_plan_solve_graph()` / `build_reflection_graph()`
- `tests/v2/react_playground.py` (含 `--token-budget` / `--compact-threshold` / `/compact` / `/summary` / `/context`)

M3 新增：adaptive context projection（system + latest_summary + 之后全量内容）、入口 `ContextGateNode` 前置 compact 判断、显式 `SummarizeNode` summary 生成、ReAct compact route（token threshold + force_compact 两种触发）、`TokenCounter` 对 messages + tools schema 的预算估算、`_flatten_items` 纯文本 dump 模式。

当前 v2 graph：

```text
ReAct:            gate -> [llm|compact], llm -> [tools|END], tools/compact -> gate
PlanSolve:        planner -> executor <-> executor_tools -> summarizer
Reflection:       generator <-> generator_tools -> critic -> improver <-> improver_tools
```

关键边界：

- `MemoryStore` 存结构化 memory item；`ContextBuilder` 负责投影成模型 messages。
- `Graph` 只描述拓扑；`CompiledGraph` 携带 graph-level `context_builder`、`initial_state` 和 metadata。
- direct edge 用 `Edge`；多分支条件路由用 `ConditionalRoute`，route 返回 path label 后由 `path_map` 映射到 node 或 END。
- `DispatchContextBuilder` 按 `node_id` 派发到 per-node `ContextBuilder` 实例（`AdaptiveHistoryBuilder` / `PolicyContextBuilder` / `FullHistoryBuilder`）。
- `AdaptiveHistoryBuilder` 纯投影：system + latest `ItemKind.SUMMARY` + summary 之后的所有 message/tool-observation group。不调 LLM，不写 memory。compact 模式下 history 转为纯文本。
- `SummarizeNode` 显式调用 LLM 生成 summary，返回 `NodeResult.summary`；`GraphEngine._persist_result()` 写入 `ItemKind.SUMMARY`。
- ReAct compact 触发：入口 `ContextGateNode` 在普通 LLM 调用前检查 `TruncationReport.overflow_tokens > 0`（messages + tools schema token 超阈值）或 `force_compact` flag。
- `LLMNode` 是纯 LLM 调用节点，只消费 `ContextWindow.messages/tools`，不持有 `ToolExecutor`。
- 工具 schema 由 context builder 放入 `ContextWindow.tools`；`ToolNode` 是唯一执行 `pending_tool_calls` 的节点。
- tool call 在节点间通过 `RunState.pending_tool_calls` 传递。
- `ToolExecutor.execute()` 是 policy、approval、provider invoke 的单一入口，返回 `ToolExecutionOutcome`。
- tools 层 audit event 用 `ToolAuditKind` / `ToolAuditEvent` 表达，由 `ToolNode` 适配成 runtime `EventKind`。
- tool execution 产出 `ToolResult`，agent 侧保存为 `ToolObservation`。
- full artifact 存在 `Run.artifacts`；memory/context 只保留 `ArtifactRef` 和 summary。
- `GraphEngine` 记录 typed events、steps，并在 node 失败时记录 failed step 后重新抛出异常。

更多细节见 `doc/v2_direction.md`、`doc/v2_architecture.md`、`doc/v2_current_structure.md`。

## MCP 工具系统

项目提供两套工具架构：

| | `core/tools/` | `core/mcp/` |
|---|---|---|
| **定位** | 手写学习版 | 工程化 MCP 版 |
| **运行方式** | Agent 进程内调用 | 独立子进程，JSON-RPC over stdio |
| **通信协议** | Python 函数调用 | MCP (Model Context Protocol) |
| **安全隔离** | 进程内沙箱 | 独立子进程 + host/sandbox 双模式 |
| **配置方式** | 代码中 register | `create_default_configs()` 可拔插 |

**MCP Server 类型：**

| Server | 工具 | sandbox 模式 | host 模式 |
|---|---|---|---|
| `safe_server` | calculate, get_current_time, web_search, text_count, regex_match, json_parse, date_math, hash_text, run_python | 始终相同（无文件/命令副作用；web_search 是只读网络请求） | — |
| `filesystem_server` | read_file, write_file | 私有 temp root，仅相对路径 | workspace 白名单，`realpath` 防符号链接绕过 |
| `bash_server` | run_bash | 私有 temp cwd + 受限 env + 路径防护 | workspace 为 CWD + 受限 env + 命令/路径防护 |

`safe_server` 中的 `web_search` 使用 Tavily，并在调用时懒加载客户端；如果 `TAVILY_API_KEY` 不存在会返回错误但不会影响 MCP server 启动。`core/mcp/config.py` 会把父进程中的 `TAVILY_API_KEY` 显式转发给 safe server 子进程。

`run_bash` 和 `write_file` 在 MCP 配置中被标记为需要用户授权。REPL 默认手动授权，遇到这些工具会提供“同意 / 拒绝 / 拒绝并反馈”三种选择。拒绝且无反馈会停止当前 ReAct 回合；拒绝并反馈会取消当前批次剩余工具调用，然后让模型基于反馈重新规划。按 `Shift+Tab` 可在手动授权和自动授权全部操作之间切换，底部状态栏会显示当前授权模式。

`bash_server` 的删除策略是目标级检查而不是简单禁止 `rm -r`：允许 `rm -r build` 这类明确的 workspace 子路径清理，但禁止删除当前目录、workspace 根目录、父目录、根目录、通配符目标和 workspace 外路径。

**工具过滤在 Agent 层完成：**

```python
# Plan 阶段 — 只暴露只读工具
manager.get_schemas(allowlist=["calculate", "read_file", "get_current_time"])

# Execute 阶段 — 暴露当前已连接的全部工具
manager.get_schemas()

# 排除危险工具
manager.get_schemas(exclude=["write_file", "run_bash"])
```

MCP server 保持无状态，不感知 Agent 的 phase 概念。让 LLM 看不到某工具，比在 server 层拦截更彻底。

v2 也提供独立的 `MCPToolProvider`（位于 `core_v2/tools/providers/`），直接使用 MCP SDK 连接 server，不包装 v1 `MCPToolManager`。默认 config factory 可以用 module path 启动现有 `core.mcp.servers.*`，但 approval 和 policy 仍由 v2 `PolicySet` / `ToolExecutor` 控制。

**启动方式：**

```bash
PYTHONPATH=. python main.py --mcp                      # MCP sandbox 模式（默认只启用 safe tools）
PYTHONPATH=. python main.py --mcp --mcp-mode host \     # MCP host 模式
    --mcp-workspace /home/user/projects
```

## 统一 REPL

`main.py` 现在只负责 CLI 参数解析和日志初始化，随后委托给 `app.repl.repl()`。实际 REPL 被拆成两层：

- `app/`：应用调度层，负责配置解析、MCP/ToolRegistry 生命周期、Agent 懒加载、slash command 分发和模式切换
- `tui/`：终端 UI 层，负责 prompt_toolkit 输入、底部状态栏、事件输出、Markdown/table/code block 渲染

启动后支持在三种 Agent 模式之间热切换：

```bash
PYTHONPATH=. python main.py --provider deepseek
PYTHONPATH=. python main.py --stream                    # 启用流式输出
```

启动后默认进入 **AustereReAct** 模式，使用 `/mode <react|plan|reflect>` 随时切换。`--stream` 标志启用流式输出（所有模式均适用）。每种模式有独立的命令集：

底部状态栏只保留当前模式、stream/MCP 状态和授权模式。`Tab` 用于命令补全；`Shift+Tab` 用于切换工具授权模式（manual approval / auto approve）。

| 命令 | react | plan | reflect |
|---|---|---|---|
| `/messages` | 对话历史 | Plan/Executor/Summary 三个 memory | Generate/Critic/Improver 三个 memory |
| `/clear` | 清空对话 | 清空所有 memory | 清空所有 memory |
| `/stats` | token 统计 | — | — |
| `/rounds N` | — | — | 设置反思轮数 |
| `/clarify N` | — | 最大澄清轮数 | — |
| `/exec N` | — | 最大执行迭代数 | — |
| `/mode <x>` | 切换模式 | 切换模式 | 切换模式 |

修改边界建议：

- 新 Agent 行为放在 `core/agent/`
- 新 CLI/REPL 命令放在 `app/commands.py`
- Agent 构造、ToolRegistry/MCP 生命周期放在 `app/runtime.py`
- 终端显示、样式、Markdown 渲染放在 `tui/`

## Playground 交互测试

所有 Agent 均提供交互式 playground，位于 `tests/agent/` 下：

| Playground | Agent | 用法 |
|---|---|---|
| `agent_playground.py` | BaseAgent | 4 个预设场景；`--prompt` 自定义，`--stream` 开启流式 |
| `agent_playground2.py` | BaseAgent | 多轮对话 REPL，支持 `/messages` `/clear` `/stats` `/exit` |
| `austere_react_playground.py` | AustereReAct | 交互式多轮 REPL，`--stream` 开启流式 |
| `austere_plan_solve_playground.py` | AusterePlanSolve | `--prompt` 传入任务，`--stream` 开启流式 |
| `austere_reflection_playground.py` | AustereReflection | `--prompt` 传入任务，`/rounds N` 调整反思轮数，`--stream` 开启流式 |
| `../v2/react_playground.py` | core_v2 ReAct (M3) | v2 graph/runtime playground，支持 `/messages` `/clear` `/stats` `/compact` `/summary` `/context` `/exit`，`--token-budget` / `--compact-threshold` 控制 adaptive context |

所有 Agent Playground 均支持 `--provider deepseek|openrouter`、`--model`、`--max-iter`、`--stream` 参数。LLM Playground 位于 `tests/llm/` 下，用于测试模型的流式输出和 reasoning 能力。

运行示例：

```bash
PYTHONPATH=. uv run python tests/agent/austere_react_playground.py --provider deepseek
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider deepseek
PYTHONPATH=. uv run python tests/v2/react_playground.py --token-budget 4000 --compact-threshold 0.5
```

## LangGraph 学习 (demo/)

`demo/` 是通过 Task 驱动方式学习 LangGraph 的工作区。每个 Task 用 LangGraph 原语（`StateGraph`、`ToolNode`、条件边等）重写 `core/agent/` 中手写的 agent 模式。

**工作流：** 阅读 `TaskXX.md` → 写 `stu_XX_*.py` → 与 `tech_XX_*.py` 参考实现对比。

| Task | 文件 | 核心概念 |
|---|---|---|
| Task01 | `stu_01_react_loop.py` / `tech_01_react_loop.py` | 第一个 `StateGraph`：State 定义、节点、条件边、`compile()` / `invoke()`（mock ReAct，无真实 LLM） |
| Task02 | `stu_02_real_llm.py` / `tech_02_real_llm.py` | 真实 LLM（`ChatAnthropic` / `ChatOpenAI`），`@tool` 装饰器，`bind_tools()`，`ToolNode` |
| Task03 | `stu_03_plan_solve.py` | 多阶段 Plan-Solve：planner → executor → summarizer，三条独立消息通道，`make_tool_route` 工厂 |
| Task04 | `Task04.md` | Reflection agent：generator → critic → improver 循环，基于计数器的路由 |

运行：`PYTHONPATH=. uv run python demo/<file>.py`

## 运行测试

```bash
uv run pytest                          # 运行所有单元测试
uv run pytest -m integration           # 运行集成测试（需要 API Key）
uv run pytest tests/tools/test_bash_tool.py  # 运行单个测试文件
uv run pytest tests/v2                 # 运行 core_v2 M0-M3 回归测试

# MCP 测试（独立脚本，不走 pytest——MCP 子进程生命周期与 pytest-asyncio 不兼容）
PYTHONPATH=. uv run python tests/test_mcp/run_mcp_tests.py
```

## 技术要点

- **事件回调**：所有 Austere Agent 统一使用 `on_event(phase, event_type, detail)` 回调，将内部执行过程实时通知调用方。支持 Thinking / Tool Call / TextDelta（流式增量）等事件类型，编排与 UI 解耦
- **LLM 抽象**：通过 `OpenAICompatibleLLM` 统一处理 DeepSeek 和 OpenRouter 的流式/非流式调用，自动处理不同模型的 reasoning 字段差异（`reasoning_content` vs `reasoning`）
- **记忆管理**：`MemoryBuffer` 基于 tiktoken (`cl100k_base`) 精确计 token，达到 90% 阈值时自动裁剪最早的非系统消息至 60%
- **工具安全**：`run_bash` 提供多层隔离（资源限制、命令/路径防护，host 模式在 workspace 内执行）；显式子路径删除允许，危险删除目标仍会被拦截；`run_python` 使用受限 builtins 和白名单导入；`run_bash` / `write_file` 可由工具配置声明为需要用户授权
- **MCP 工具协议**：工具以独立进程运行，通过 JSON-RPC 通信；`get_schemas(allowlist, exclude)` 在 Agent 层按 phase 过滤工具，MCP server 无状态；`AsyncExitStack` 统一管理多 server 生命周期
- **v2 runtime 原型**：`core_v2` 以 graph/runtime 为底层抽象，`Graph` 负责拓扑，`CompiledGraph` 绑定 context builder，`GraphEngine` 使用 typed `RunState.pending_tool_calls`、结构化 `ToolObservation`、`Run.artifacts` 和 step/event trace 跑通 ReAct、PlanSolve、Reflection；M2 已补齐 policy/approval、artifact refs、tool audit event 和独立 v2 MCP provider；M3 已补齐 adaptive context（`AdaptiveHistoryBuilder` + `ContextGateNode` + `SummarizeNode` + compact route），支持 messages + tools schema token threshold 和 force_compact 两种触发
- **结构化日志**：控制台 ANSI 彩色输出到 stderr；文件 JSON 行输出，便于后续分析
