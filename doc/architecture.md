# Austere 架构速览

Austere 是从 `agentic_learn` 的 v2 runtime 原型拆分出来的独立项目。当前项目只保留 runtime-first 的 agent 框架、CLI/TUI、MCP 配置和相关测试，不再包含旧 v1 learning baseline。

## 顶层结构

```text
austere/
├── core/   # runtime、graph、context、LLM、tools、MCP、persistence
├── app/    # CLI、REPL loop、runtime 装配、graph runner
└── tui/    # Rich/prompt_toolkit TUI、approval UI、tool renderer
```

## Core

`austere.core` 是可复用运行时层：

- `runtime/`：`Run`、`RunState`、`Step`、`StepOutput`、`Usage`、`Event`、`EventKind`
- `orchestration/`：`Graph`、`Edge`、`ConditionalRoute`、`CompiledGraph`、`GraphEngine`、`Node`
- `orchestration/nodes/`：`ContextGateNode`、`LLMNode`、`ToolNode`、`SummarizeNode`
- `context/`：`MemoryStore`、`ContextWindow`、`AdaptiveHistoryBuilder`、`FullHistoryBuilder`、token counter
- `artifacts/`：`Artifact`、`ArtifactRef`、`ArtifactStore`、`InMemoryArtifactStore`
- `llm/`：OpenAI-compatible adapter、DeepSeek/OpenRouter/local provider、`LLMFactory`
- `tools/`：tool schema、call、result、observation、policy、executor、local/MCP provider
- `mcp/servers/`：safe、filesystem、bash 三类本地 stdio MCP server
- `persistence/`：run snapshot codec、`RunStore`、`FileRunStore`

## App

`austere.app` 是交互应用层：

- `cli.py`：`austere` 命令入口
- `config.py`：provider/model/env 解析和 role prompt
- `runtime.py`：`AgentRuntimeV2`，装配 LLM、provider、executor、run store 和 context builder
- `runners.py`：ReAct 单轮执行和 resume 执行
- `repl.py`：slash command REPL

CLI 目前只接入 ReAct。PlanSolve 和 Reflection 保留为 `austere.core.agents` 下的 graph builder。

## TUI

`austere.tui` 负责把 typed runtime event 渲染成终端交互：

- `events.py`：按 `EventKind` 分发
- `display.py`：Rich `Live` 管理 thinking spinner 和 streaming markdown
- `approval.py`：阻塞式审批面板
- `tool_renderers.py`：工具调用和结果渲染注册表
- `prompt.py`：prompt_toolkit 输入和选择菜单
- `renderer.py`：banner、help、stats、messages、run replay 等静态屏

`EventKind.CONTENT` 不渲染，因为主输出已经通过 `TEXT_DELTA` 流式展示；再渲染会重复打印。

## 持久化和恢复

`FileRunStore` 默认写入：

```text
~/.austere/<run_id>/snapshot.json
```

恢复粒度是 node boundary：

- node 执行前，`RunState.current_node` 指向即将执行的 node
- node 成功并完成路由后，`current_node` 指向下一个 node
- graph 完成后，`current_node = None`
- node 失败后，`current_node` 保持失败 node，供恢复时重试

snapshot 不序列化 `CompiledGraph`、node callable、LLM/provider/executor 实例或 approval callback。恢复时由 app 层重新装配 graph，再把恢复出来的 `Run` 交给 `GraphEngine`。

## 工具安全

工具策略统一在 `ToolExecutor.execute()` 中执行。默认 app policy 对 `WRITES_FS`、`RUNS_CODE`、`DANGEROUS` 风险工具请求人工审批。

bash MCP server 提供多层防护：workspace path guard、命令 blocklist、资源限制、敏感环境过滤、进程组清理、输出截断，以及平台可用时的网络隔离。它不是所有平台上的完整文件系统沙箱；更强隔离需要 mount/pid namespace 或 OS-specific sandbox。
