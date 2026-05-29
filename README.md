# Agentic Learn

从零构建 LLM Agent 框架的学习项目。通过逐步实现工具调用、记忆管理、流式输出等核心能力，深入理解 AI Agent 的工作原理。

## 快速开始

```bash
# 安装依赖
uv sync

# 配置环境变量
cp .env.example .env
# 编辑 .env，填入你的 API Key

# 启动 v1 ReAct-only REPL
PYTHONPATH=. python main.py
PYTHONPATH=. python main.py --provider openrouter --model openai/gpt-5.4-mini
PYTHONPATH=. python main.py --provider local --stream      # 本地 vLLM（无需 API Key）

# MCP 模式（工具运行在独立子进程中；sandbox 默认只启用 safe tools）
PYTHONPATH=. python main.py --mcp                                   # sandbox 模式（safe tools only）
PYTHONPATH=. python main.py --mcp --mcp-mode host \                 # host 模式，限定工作目录
    --mcp-workspace /home/user/projects
PYTHONPATH=. python main.py --mcp --stream                          # MCP + 流式输出

# v2 ReAct REPL（M5，runtime-first graph engine + typed events + run persistence）
# 推荐：使用 `austere` CLI（默认 MCP host 模式、cwd workspace、deepseek-v4-pro）
austere
austere --resume                                                              # 恢复最近一次 run
austere --resume <RUN_ID>                                                     # 恢复指定 run
austere --no-mcp                                                                # 仅本地工具
austere --mcp-mode sandbox                                                      # MCP sandbox
austere --mcp-config config/mcp.servers.json                                   # 显式 JSON MCP server 列表
austere --token-budget 16000 --compact-threshold 0.8                            # 调 compact gate
austere --provider openrouter                                                   # 切换 provider
# Legacy 入口（与 v1 REPL 并存，相同 flags 仍然可用）：
PYTHONPATH=. python main.py --v2
PYTHONPATH=. python main.py --v2 --resume <RUN_ID>                          # legacy 入口恢复指定 run
PYTHONPATH=. python main.py --v2 --mcp                                       # v2 ReAct + MCP sandbox
PYTHONPATH=. python main.py --v2 --token-budget 16000 --compact-threshold 0.8 # 调 compact gate
PYTHONPATH=. python main.py --v2 --mcp --mcp-mode host \                     # v2 + MCP host
    --mcp-workspace /home/user/projects

# v2 测试与 playground
uv run pytest tests/v2
uv run pytest tests/tui/v2
PYTHONPATH=. uv run python tests/v2/react_playground.py

# Lint & format
uv run ruff check .
uv run ruff format .
```

## 环境变量

| 变量 | 说明 |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API 密钥 |
| `DEEPSEEK_BASE_URL` | DeepSeek 接口地址，默认 `https://api.deepseek.com/v1` |
| `OPENROUTER_API_KEY` | OpenRouter API 密钥 |
| `OPENROUTER_BASE_URL` | OpenRouter 接口地址，默认 `https://openrouter.ai/api/v1` |
| `TAVILY_API_KEY` | Tavily 搜索 API 密钥（供 `web_search` 使用；MCP safe_server 启动时会显式转发该变量） |
| `MCP_FS_TOKEN` | 可选，`config/mcp.servers.json` 中 HTTP filesystem MCP server 的 Bearer token |
| `MCP_BASH_TOKEN` | 可选，`config/mcp.servers.json` 中 HTTP bash MCP server 的 Bearer token |
| `AUSTERE_PYTHON` | 可选，JSON stdio MCP 配置里的 `${AUSTERE_PYTHON}`；未设置时解析为当前运行 `austere` 的 Python |
| （无需配置） | `--provider local` 连接本地 vLLM 服务（默认 `http://192.168.192.124:8000/v1`），无需 API Key |

## 项目结构

```
agentic_learn/
├── app/                        # REPL 应用层（不含终端渲染细节）
│   ├── config.py               #   默认模型、角色提示词、provider/env 解析
│   ├── runtime.py              #   v1: Tool/MCP 生命周期 + Agent 懒加载构造
│   ├── repl.py                 #   v1: ReAct REPL loop
│   ├── commands.py             #   v1: /messages /clear /stats 等命令
│   ├── runners.py              #   v1: 调用 ReAct run/run_stream 的适配层
│   ├── state.py                #   v1: REPL 可变状态（stream 等）
│   ├── runtime_v2.py           #   v2 (M5): AgentRuntimeV2（LLM/provider/executor/session Run + persistence）
│   ├── runners_v2.py           #   v2 (M5): run_react_v2() / resume_react_v2()
│   └── repl_v2.py              #   v2 (M5): v2 ReAct REPL 主循环 + /runs /save /resume
├── tui/                        # 终端 UI 层
│   ├── style.py                #   v1: 样式、命令补全、底部状态栏
│   ├── prompt.py               #   v1: PromptSession + async input
│   ├── markdown.py             #   v1: Markdown/table/code block/stream delta 渲染
│   ├── renderer.py             #   v1: banner/help/result/memory 输出
│   ├── activity.py             #   v1: ActivityCursor + approval callback 包装
│   ├── events.py               #   v1: on_event_styled + 工具授权/结果预览 + clarification
│   └── v2/                     #   v2: Rich-based TUI（display/events/approval/prompt/tool_renderers）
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
├── core_v2/                    # v2 runtime-first 原型（M5）
│   ├── runtime/                #   Run / RunState / Step / Event
│   ├── persistence/            #   RunSnapshot / RunStore / FileRunStore / snapshot codec
│   ├── orchestration/          #   Graph / CompiledGraph / GraphEngine / Node / Dispatch / Policy builder
│   ├── context/                #   MemoryStore / ContextWindow / AdaptiveHistoryBuilder / TokenCounter
│   ├── artifacts/              #   Artifact / ArtifactRef / ArtifactStore
│   ├── llm/                    #   v2 自有 BaseLLM / LLMFactory / OpenAI-compatible providers
│   ├── mcp/                    #   v2 MCP server module entrypoints
│   ├── tools/                  #   ToolCall / ToolObservation / ToolExecutor / Policy / Provider / builtins
│   └── agents/                 #   预置 compiled graph（ReAct + compact / PlanSolve / Reflection）
├── tests/                      # 测试与 Playground
│   ├── agent/                  # Agent 测试和交互式 playground
│   ├── llm/                    # LLM 流式推理测试和 E2E 测试
│   ├── mcp/                    # MCP 配置与 safe_server 单元测试
│   ├── tui/                    # TUI 授权选择器、工具结果预览、v2 事件路由测试
│   ├── v2/                     # core_v2 M0-M5 测试和 playground
│   ├── tools/                  # 工具单元测试
│   └── test_mcp/               # MCP 独立测试脚本（不参与 pytest）
├── main.py                     # Legacy 入口：CLI 参数解析 + 调用 app.repl（v1 + v2）
├── app/cli.py                  # austere CLI（推荐 v2 入口，默认 MCP host + cwd workspace）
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

## core_v2 M5 Runtime

`core_v2/` 是 runtime-first 的 v2 原型，和 v1 `core/agent/austere_*` 并存。M5 已通过 `austere` CLI（推荐）和 `main.py --v2` 提供独立 v2 ReAct REPL，并支持本地 run snapshot、autosave 和 node-boundary resume；默认 v1 REPL 现在是 ReAct-only。

M2-M5 当前已实现：

- `Run` / `RunState` / `Step` / `Event`
- `MemoryStore` (`ItemKind.SUMMARY`, `append_summary`, `latest_summary`, `items_after`) / `ContextWindow` / `FullHistoryBuilder` / `AdaptiveHistoryBuilder`
- `TokenCounter` / `TiktokenCounter`
- `Artifact` / `ArtifactRef` / `ArtifactStore` / `InMemoryArtifactStore`
- `core_v2.persistence`：`RunSnapshot` / `SnapshotGraph` / `snapshot_run()` / `restore_run()` / `RunStore` / `FileRunStore`，默认写入 `~/.austere/<run_id>/snapshot.json`
- `core_v2.llm`：`BaseLLM` / `LLMFactory` / `OpenAICompatibleLLM` / DeepSeek / OpenRouter / local vLLM provider
- `ToolCall` / `ToolInvocation` / `ToolResult` / `ToolObservation`
- `ToolApprovalResult` / `ToolExecutionOutcome` / `ToolAuditKind` / `ToolAuditEvent`
- `ToolProvider` / `LocalToolProvider` / `MCPToolProvider` / `ToolExecutor` / `PolicySet`
- `core_v2.tools.builtins`：v2 local calculator / get_current_time / text/json/date/hash helper tools 及 `build_local_provider()`
- `core_v2.mcp.servers.*`：v2 safe / filesystem / bash MCP server module entrypoints
- `MCPServerConfig` / `create_default_mcp_server_configs()` / `load_mcp_server_configs()` / `build_mcp_provider()`（默认启动 `core_v2.mcp.servers.*`，也可加载 JSON server 列表）
- `Graph` / `Edge` / `ConditionalRoute` / `CompiledGraph` / `GraphEngine`
- `ContextGateNode` / `LLMNode` / `ToolNode` / `SummarizeNode`
- `DispatchContextBuilder` / `PolicyContextBuilder` / `NullContextBuilder`
- `build_react_graph()` (含前置 context gate + compact route) / `build_plan_solve_graph()` / `build_reflection_graph()`
- `tests/v2/react_playground.py` (含 `--token-budget` / `--compact-threshold` / `/compact` / `/summary` / `/context`)
- **v2 REPL 接入（M5）**：`app/cli.py`（`austere` CLI，推荐 v2 入口，支持 `--resume [RUN_ID]`）、`app/runtime_v2.py`（`AgentRuntimeV2`：LLM + provider + executor + session `Run`/memory + `FileRunStore` 装配，`ROLE_PROMPT` 由 LLM context builder 注入）、`app/runners_v2.py`（`run_react_v2()` / `resume_react_v2()`：每轮重建 graph，并在 node boundary checkpoint）、`app/repl_v2.py`（独立 REPL 主循环，`/runs` `/save` `/resume [id|latest]`）、`tui/v2/*`（Rich-based display/events/approval/prompt/tool renderer 栈，不 import v1 TUI）、`main.py` 仍保留 `--v2` / `--resume` 入口、`tests/tui/v2` 渲染回归。

M3 新增：adaptive context projection（system + latest_summary + 之后全量内容）、入口 `ContextGateNode` 前置 compact 判断、显式 `SummarizeNode` summary 生成、ReAct compact route（token threshold + force_compact 两种触发）、`TokenCounter` 对 messages + tools schema 的预算估算、`_flatten_items` 纯文本 dump 模式。

M4 新增：v2 typed Event → TUI 渲染路径，v2 ReAct 通过 `austere` CLI（推荐）和 `main.py --v2` 接入。事件渲染策略：`TEXT_DELTA` 走 `DisplayManager` markdown 流（`compact` 节点改用普通 print，并在后续 tool block 前补必要换行，避免和输出粘连）；`THINKING_DELTA` 不直接打印内容，而是显示 Rich Spinner + elapsed time；工具渲染改为面向用户的动作块，不再显示 `Tool Call` / `Tool Result` 标签，`read_file` / `write_file` / `update_file` 等文件工具在调用阶段只把 path 放到 `tool · name · path` 标题里，不展开参数；左侧 `▎` 会覆盖 wrapped 后的每一行。`read_file` / `list_directory` / `grep` / `file_info` 成功结果默认静默，`run_bash` 用 `bash` 别名展示命令和输出；`POLICY_DECIDED(allow)` / `gate` 节点 lifecycle / `TOOL_INVOCATION_*` 静默，require approval 显示为 review 提示；`write_file` 在审批面板展示完整待写内容，`update_file` 展示完整 diff + before/after，二者按路径推断语言并使用 Rich `Syntax` 高亮；`bash` 审批只展示完整命令，不再显示 chars/timeout；`compact` 节点 lifecycle 输出边框；`NODE_FAILED` error 样式；`RUN_COMPLETED` 收尾 markdown stream；`CONTENT` 故意不渲染（v2 `LLMNode` 在 `TEXT_DELTA` 之后还会 emit 汇总用 `CONTENT`，渲染会重复打印，已有专门测试守护）。

M5 新增：run snapshot 和断点恢复。`Run.events` 保存 run-level typed events，`GraphEngine.run(checkpoint=...)` 在 node boundary 调用 checkpoint，`RunState.current_node` 始终表示下一次要执行的节点；成功路由后写入 next node，失败时保留失败节点，完成后为 `None`。v2 REPL 默认 autosave 到 `~/.austere/`，退出时显示当前 run id 和 `austere --resume <run_id>` 恢复命令；`/resume` 和 `austere --resume` 会先按 typed events 重放已有输出，并在旧 snapshot 缺少事件时退回 memory transcript。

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
- `DispatchContextBuilder` 按 `node_id` 派发到 per-node `ContextBuilder` 实例（`AdaptiveHistoryBuilder` / `PolicyContextBuilder` / `FullHistoryBuilder`）。未注册节点且无 `default` 时抛 `KeyError`，不再静默返回空 window；工具节点显式注册 `NullContextBuilder()` 表示"无 context 需求"。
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
- v2 LLM 层位于 `core_v2/llm/`；v1 的 `core/llm/` 继续作为 learning baseline 保留。
- v2 local 默认工具位于 `core_v2/tools/builtins/`，由 `build_local_provider()` 注册到 `LocalToolProvider`。
- v2 MCP 默认启动 `core_v2.mcp.servers.*` 子进程；`MCPToolProvider` 不导入或包装 v1 `MCPToolManager`。
- `GraphEngine` 记录 typed events、steps，并把 runtime events 追加到 `Run.events`；node 成功后 `current_node` 更新为下一 node，node 失败时记录 failed step 并保留失败 node 供恢复重试。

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
| `filesystem_server` | v1: read_file, write_file；v2: read_file, write_file, update_file, list_directory, grep, file_info | 私有 temp root，仅相对路径 | workspace 白名单，`realpath` 防符号链接绕过 |
| `bash_server` | run_bash | 私有 temp cwd + 受限 env + 路径防护 + tight resource limits | workspace 为 CWD/HOME/TMPDIR + 受限 env + 命令 blocklist + workspace 路径防护 |

`safe_server` 中的 `web_search` 使用 Tavily，并在调用时懒加载客户端；如果 `TAVILY_API_KEY` 不存在会返回错误但不会影响 MCP server 启动。`core/mcp/config.py` 会把父进程中的 `TAVILY_API_KEY` 显式转发给 safe server 子进程。

`run_bash` 和 `write_file` 在 v1 MCP 配置中被标记为需要用户授权；v2 默认 policy 会对 `RUNS_CODE | WRITES_FS | DANGEROUS` 风险工具要求授权，因此 `run_bash`、`write_file`、`update_file` 都会进入审批。REPL 默认手动授权，遇到这些工具会提供“同意 / 拒绝 / 拒绝并反馈”三种选择。拒绝且无反馈会停止当前 ReAct 回合；拒绝并反馈会取消当前批次剩余工具调用，然后让模型基于反馈重新规划。按 `Shift+Tab` 可在手动授权和自动授权全部操作之间切换，底部状态栏会显示当前授权模式。

`bash_server` 提供多层安全防护：
- **网络隔离**：sandbox 模式使用 `unshare --net` 创建独立网络 namespace，即使 blocklist 漏过 curl/wget 等下载器也无法发起网络连接。`unshare` 不可用时（macOS、最小化容器镜像）server 启动会 `sys.exit(1)`，不会静默降级。
- **进程组控制**：子进程在独立进程组中运行（`os.setpgrp`），超时时全组 SIGKILL 终止，不留孤儿进程。
- **命令 blocklist**：覆盖破坏性文件系统操作（`mkfs`、`dd`、`chmod`/`chown` 等）、提权（`sudo`、`su`、`pkexec`）、系统控制（`shutdown`、`systemctl`、`modprobe`）、信号杀进程（`kill`、`pkill`）、网络外联与下载器（`nc`、`ssh`、`wget`、`curl`、`git clone`）、fork bomb、挂载、以及间接执行/解码通道（`xargs`、`base64 -d`、`xxd -r`、`bash -c`、`sh -c`、`python -c`、`perl -e`、`node -e`、`eval` 等——这些工具能在运行时把字符串转成命令，绕过静态路径分析；详见 `doc/v2_architecture.md §7 "Sandbox 威胁模型与硬化路线"`）。
- **路径防护**：禁止 `..` 穿越、tilde 展开和 `$...` shell 变量展开；sandbox 模式禁止绝对路径，host 模式要求绝对路径在 workspace 内，并将 `HOME`/`TMPDIR` 强制映射到 workspace。同时白名单放行 `/dev/null`、`/dev/std{in,out,err}`、`/proc/self/fd/` 等无害设备路径。
- **`rm` 目标检查**：允许 `rm -r build` 等明确的 workspace 子路径清理，但禁止通配符删除目标、删除当前目录/workspace 根目录/父目录/根目录、以及 workspace 外路径。
- **敏感环境变量过滤**：子串匹配 API key/token/secret/password/credential/DSN/connection string 等模式，并精确过滤 `DATABASE_URL`、`REDIS_URL`、`SENTRY_DSN` 等常见连接串变量；`--minimal-env` 模式下仅继承白名单变量，可通过 `--env-allow` 额外放行。
- **资源限制**：sandbox CPU 60s / memory 512MB / fd 256；host CPU 300s / memory 4GB / fd 1024。
- **输出截断**：stdout+stderr 超过 50,000 字符时截断。
- **超时**：默认 30s，最大 sandbox 120s / host 600s。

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

v2 也提供独立的 `MCPToolProvider`（位于 `core_v2/tools/providers/`），直接使用 MCP SDK 连接 server，不包装 v1 `MCPToolManager`。默认 config factory 用 module path 启动 `core_v2.mcp.servers.*`；也可以通过 `--mcp-config config/mcp.servers.json` 加载 JSON server 列表，混合 stdio 与 streamable-http MCP server，并为每个 server 设置独立 bearer auth、headers、`default_risk` 和 `risk_overrides`。approval 和 policy 仍由 v2 `PolicySet` / `ToolExecutor` 控制。v2 filesystem server 的 `update_file(path, old_text, new_text, expected_replacements=1, ...)` 做精确文本替换，匹配次数不符合预期时不会写文件；成功时返回 unified diff。TUI 在调用阶段只显示文件路径，审批阶段再完整展示 `write_file` 内容或 `update_file` diff/before/after，并按文件名推断语言做语法高亮；执行成功后不重复展示大块内容。v2 的 in-process local tools 位于 `core_v2/tools/builtins/`，不再从 v1 `core/tools/` 注册。

**启动方式：**

```bash
PYTHONPATH=. python main.py --mcp                      # MCP sandbox 模式（默认只启用 safe tools）
PYTHONPATH=. python main.py --mcp --mcp-mode host \     # MCP host 模式
    --mcp-workspace /home/user/projects
```

## REPL 入口

v2 的推荐入口是 `austere` CLI（`app/cli.py`），默认启用 MCP host 模式、当前目录 workspace、deepseek-v4-pro 模型。`main.py` 保留作为 legacy 入口，按 `--v2` 路由：

- `austere`：直接启动 v2 ReAct REPL（推荐），默认 MCP host + cwd workspace。
- `main.py` 不带 `--v2`：走 v1 ReAct-only REPL（`app.repl.repl`）。
- `main.py --v2`：走 v2 ReAct REPL（`app.repl_v2.repl_v2`），仅 ReAct（M5），但走 graph 引擎 + typed events + adaptive context + compact gate + run persistence。

通用：`app/` 是应用调度层，`tui/` 是终端 UI 层。

### v1 ReAct REPL

启动后进入 **AustereReAct**：

```bash
PYTHONPATH=. python main.py --provider deepseek
PYTHONPATH=. python main.py --stream                    # 启用流式输出
```

`--stream` 标志启用流式输出。

底部状态栏只保留当前模式、stream/MCP 状态和授权模式。`Tab` 用于命令补全；`Shift+Tab` 用于切换工具授权模式（manual approval / auto approve）。

| 命令 | 说明 |
|---|---|
| `/messages` | 对话历史 |
| `/clear` | 清空对话 |
| `/stats` | token 统计 |
| `/help` | 列出命令 |
| `/exit` `/quit` | 退出 |

### v2 ReAct REPL（M5）

```bash
PYTHONPATH=. python main.py --v2
PYTHONPATH=. python main.py --v2 --resume <RUN_ID>
PYTHONPATH=. python main.py --v2 --mcp
PYTHONPATH=. python main.py --v2 --mcp --mcp-config config/mcp.servers.json
PYTHONPATH=. python main.py --v2 --token-budget 16000 --compact-threshold 0.8
PYTHONPATH=. python main.py --v2 --max-steps 50
```

v2 REPL 总是流式（`--stream` 被忽略）。默认 policy 对 `RUNS_CODE | WRITES_FS | DANGEROUS` 风险工具要求授权。`Shift+Tab` 或 `/approval` 切 manual/auto。当前 session 会自动保存到 `~/.austere/`；退出时会提示 `You can resume this run with: austere --resume <run_id>`。

| 命令 | 说明 |
|---|---|
| `/messages` | 打印 MemoryStore items（message/tool_result/artifact/summary） |
| `/clear` | 重置 session run 与 memory |
| `/stats` | 打印当前 run/steps/memory/artifacts/summaries/tokens 与按节点分布 |
| `/runs` | 列出本地保存的 run snapshot |
| `/save` | 立即保存当前 run snapshot |
| `/resume [id|latest]` | 恢复指定 run 或最近一次 run；已完成 run 只重放，不重新执行 |
| `/compact` | 下一轮强制走 compact 分支 |
| `/summary` | 打印最近一次 `ItemKind.SUMMARY` |
| `/tools` | 打印当前 provider 暴露的工具 |
| `/approval` | 切换 manual / auto 授权 |
| `/help` | 列出命令 |
| `/exit` `/quit` | 退出 |

修改边界建议：

- 新 v1 Agent 行为放在 `core/agent/`
- 新 v1 CLI/REPL 命令放在 `app/commands.py`
- v1 Agent 构造、ToolRegistry/MCP 生命周期放在 `app/runtime.py`
- v2 runtime/graph/node 抽象放在 `core_v2/`
- v2 REPL/runner/装配放在 `app/*_v2.py`
- v1 终端显示、样式、Markdown 渲染放在 `tui/`
- v2 终端显示、样式、approval、prompt 和工具渲染放在 `tui/v2/`，不得 import v1 `tui/*`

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
uv run pytest                                # 运行所有单元测试
uv run pytest -m integration                 # 运行集成测试（需要 API Key）
uv run pytest tests/tools/test_bash_tool.py  # 运行单个测试文件
uv run pytest tests/v2                       # 运行 core_v2 M0-M5 回归测试
uv run pytest tests/tui/v2                   # v2 Rich-based TUI 渲染回归

# MCP 测试（独立脚本，不走 pytest——MCP 子进程生命周期与 pytest-asyncio 不兼容）
PYTHONPATH=. uv run python tests/test_mcp/run_mcp_tests.py

# Lint & format
uv run ruff check .
uv run ruff check --fix .                     # Auto-fix lint issues
uv run ruff format .
```

## 技术要点

- **事件回调**：所有 Austere Agent 统一使用 `on_event(phase, event_type, detail)` 回调，将内部执行过程实时通知调用方。支持 Thinking / Tool Call / TextDelta（流式增量）等事件类型，编排与 UI 解耦
- **LLM 抽象**：通过 `OpenAICompatibleLLM` 统一处理 DeepSeek 和 OpenRouter 的流式/非流式调用，自动处理不同模型的 reasoning 字段差异（`reasoning_content` vs `reasoning`）
- **记忆管理**：`MemoryBuffer` 基于 tiktoken (`cl100k_base`) 精确计 token，达到 90% 阈值时自动裁剪最早的非系统消息至 60%
- **工具安全**：`run_bash` 提供多层隔离（命令 blocklist、路径防护、资源限制、敏感环境变量过滤、`rm` 目标检查、输出截断、超时控制；sandbox 模式在独立 temp dir 执行，host 模式限定在 workspace 内）；显式子路径删除允许，危险删除目标仍会被拦截；`run_python` 使用受限 builtins 和白名单导入；`run_bash` / `write_file` 可由工具配置声明为需要用户授权，v2 的 `update_file` 作为 `WRITES_FS` 风险工具默认也需要审批
- **MCP 工具协议**：工具以独立进程运行，通过 JSON-RPC 通信；`get_schemas(allowlist, exclude)` 在 Agent 层按 phase 过滤工具，MCP server 无状态；`AsyncExitStack` 统一管理多 server 生命周期
- **v2 runtime 原型**：`core_v2` 以 graph/runtime 为底层抽象，`Graph` 负责拓扑，`CompiledGraph` 绑定 context builder，`GraphEngine` 使用 typed `RunState.pending_tool_calls`、结构化 `ToolObservation`、`Run.artifacts` 和 step/event trace 跑通 ReAct、PlanSolve、Reflection；M2 已补齐 policy/approval、artifact refs、tool audit event 和独立 v2 MCP provider；M3 已补齐 adaptive context（`AdaptiveHistoryBuilder` + `ContextGateNode` + `SummarizeNode` + compact route），支持 messages + tools schema token threshold 和 force_compact 两种触发；M4 已把 v2 typed Event 接入独立 Rich TUI 并通过 `main.py --v2` 提供独立 v2 ReAct REPL，当前渲染隐藏 thinking 内容、使用面向用户的工具动作块，文件工具调用阶段只展示 path，审批阶段对 `write_file` / `update_file` / `bash` 展示完整可审查内容并做语法高亮；M5 已补齐本地 run snapshot、node-boundary checkpoint/resume、`/runs` `/save` `/resume` 和 `austere --resume`；当前 v2 还拥有独立的 `core_v2.llm`、`core_v2.tools.builtins` 和 `core_v2.mcp.servers.*` 边界，v1/v2 交互入口都只保留 ReAct
- **结构化日志**：控制台 ANSI 彩色输出到 stderr；文件 JSON 行输出，便于后续分析
