# v2 Current Structure

本文描述 `core_v2/` 当前 M5 代码结构。不同于 `v2_architecture.md` 的长期设计路线，本文只记录"现在已经有什么"。

## Directory Map

```text
core_v2/
├── agents/
│   ├── react.py                    # build_react_graph()
│   ├── plan_solve.py               # build_plan_solve_graph()
│   ├── reflection.py               # build_reflection_graph()
│   └── prompts.py                  # v2 graph prompt constants
├── artifacts/
│   ├── model.py                    # Artifact, ArtifactRef
│   └── store.py                    # ArtifactStore, InMemoryArtifactStore
├── context/
│   ├── memory_store.py             # MemoryStore, MemoryItem, ItemKind
│   ├── token_counter.py            # TokenCounter protocol, TiktokenCounter
│   ├── window.py                   # ContextWindow, TruncationReport
│   └── builders/
│       ├── adaptive.py              # AdaptiveHistoryBuilder, COMPACT_SYSTEM_PROMPT
│       ├── base.py                 # ContextBuilder protocol
│       └── full_history.py         # FullHistoryBuilder
├── llm/
│   ├── base.py                     # BaseLLM, LLMCallResult, StreamChunk
│   ├── factory.py                  # LLMFactory
│   ├── openai_compatible.py        # shared OpenAI-compatible streaming adapter
│   ├── deepseek.py                 # DeepSeek provider
│   ├── openrouter.py               # OpenRouter provider
│   └── local_llm.py                # local OpenAI-compatible provider
├── mcp/
│   └── servers/
│       ├── safe_server.py          # safe MCP tools
│       ├── filesystem_server.py    # read/write/update/list/grep/info filesystem MCP server
│       └── bash_server.py          # run_bash MCP server (sandbox/host dual-mode, layered safety: blocklist, path guardrails, resource limits, env filtering, rm target checks)
├── orchestration/
│   ├── graph.py                    # Graph, Edge, ConditionalRoute
│   ├── spec.py                     # CompiledGraph
│   ├── context.py                  # DispatchContextBuilder + PolicyContextBuilder + NullContextBuilder + node helpers
│   ├── engine.py                   # GraphEngine
│   ├── node.py                     # Node protocol, NodeContext, NodeResult
│   └── nodes/
│       ├── context_gate_node.py    # ContextGateNode
│       ├── llm_node.py             # LLMNode
│       ├── summarize_node.py       # SummarizeNode
│       └── tool_node.py            # ToolNode
├── persistence/
│   ├── __init__.py                 # public re-exports
│   ├── codec.py                    # JSON-safe value codec for snapshots
│   ├── errors.py                   # persistence error types
│   ├── snapshot.py                 # RunSnapshot, SnapshotGraph, snapshot_run(), restore_run()
│   └── store.py                    # RunStore protocol, FileRunStore
├── runtime/
│   ├── run.py                      # Run, RunState
│   ├── step.py                     # Step, StepOutput, Usage
│   └── event.py                    # Event, EventKind
└── tools/
    ├── approval.py                 # ToolApprovalResult
    ├── call.py                     # ToolCall
    ├── executor.py                 # ToolExecutor
    ├── invocation.py               # ToolInvocation
    ├── observation.py              # ToolObservation
    ├── outcome.py                  # ToolExecutionOutcome, ToolAuditEvent
    ├── result.py                   # ToolResult
    ├── policy/
    │   └── set.py                  # PolicySet, PolicyRule, PolicyResult
    ├── builtins/
    │   ├── __init__.py                # public re-exports
    │   ├── _tools.py                  # manifest aggregating shared tool definitions
    │   ├── datetime_tool.py           # local time tool
    │   └── provider.py                # build_local_provider()
    ├── shared/
    │   ├── __init__.py                # re-exports
    │   ├── calc.py                    # calculator AST evaluator (stdlib-only)
    │   ├── regex.py                   # regex_match + worker (stdlib-only)
    │   └── text_utils.py              # text_count, json_parse, date_math, hash_text (stdlib-only)
    └── providers/
        ├── base.py                 # ToolProvider, ToolDefinition, RiskLevel
        ├── local.py                # LocalToolProvider
        ├── mcp.py                  # MCPToolProvider (stdio + streamable-http transports), MCPServerConfig (includes transport/url/headers)
        └── mcp_config.py           # default MCP server config factory + create_docker_mcp_server_configs() for Docker-hosted HTTP servers with optional Bearer auth

tests/v2/
├── test_cli_v2.py
├── test_filesystem_server.py
├── test_m0.py
├── test_m1_graph.py
├── test_m1_plan_solve.py
├── test_m1_reflection.py
├── test_m2_tools.py
├── test_m3_context.py
├── test_m5_persistence.py
├── test_repl_v2_commands.py
├── test_runtime_v2.py
├── react_playground.py

app/                                # v2 REPL 接入（M5）
├── cli.py                          # austere CLI（含 --resume）
├── runtime_v2.py                   # AgentRuntimeV2（LLM/provider/executor/session Run + FileRunStore）
├── runners_v2.py                   # run_react_v2() / resume_react_v2()
└── repl_v2.py                      # v2 REPL 主循环和 slash commands（/runs /save /resume）

tui/v2/                             # v2 own Rich-based TUI（完全独立于 v1 tui/*）
├── __init__.py
├── theme.py                        # PALETTE + ATELIER_THEME (Rich Theme) + GLYPHS
├── console.py                      # singleton Rich Console with set/get/reset hooks
├── state.py                        # UI_STATUS_V2 + approval auto 切换（v2 own，不依赖 v1）
├── prompt.py                       # read_prompt_v2（带上下横线输入框）+ select_prompt_v2（approval 选项菜单）
├── layout.py                       # left_ruled / microlabel / section_rule / labeled_block / key_value_lines / status_line
├── display.py                      # DisplayManager 单 Live 协调 idle/thinking/streaming，含 markdown 增量 commit
├── tool_renderers.py               # ToolRenderer 注册表 + 内置 renderer/alias（核心扩展点）
├── events.py                       # on_event_v2 / reset_event_stream_v2 — EventKind 分发到 display + tool registry
├── markdown_stream.py              # split_committable_markdown — 代码块安全的段落边界检测
├── approval.py                     # on_tool_approval_v2 — Rich Panel + select_prompt
└── renderer.py                     # 静态屏 banner / help / messages / stats / tools / summary / error / info

tests/tui/v2/
├── conftest.py                     # recording_console + reset_v2_display 自动复位
├── test_display.py                 # DisplayManager 状态机 + 增量 commit 边界
├── test_events.py                  # EventKind 分发
├── test_approval.py                # auto / approve / deny / feedback 路径
├── test_layout.py                  # wrapped left-rule 渲染
├── test_prompt.py                  # prompt_toolkit 菜单/toolbar 样式
├── test_renderer.py                # static renderer screens
└── test_tool_renderers.py          # 注册表 + 各内置 renderer 输出
```

## Runtime Layer

`runtime/` defines data produced by a run.

`Run` contains:

- `id`
- `memory: MemoryStore`
- `artifacts: ArtifactStore`
- `state: RunState`
- `events: list[Event]`

`RunState` contains:

- `iteration`
- `steps`
- `current_node`
- `done`
- `pending_tool_calls`
- `data`

`pending_tool_calls` remains the explicit protocol between `LLMNode` and `ToolNode`. `LLMNode` emits typed `ToolCall` objects, `GraphEngine` stores them on `RunState`, and `ToolNode` consumes them into `ToolObservation` objects.

`Step` records one node execution: input `ContextWindow`, `StepOutput`, usage, duration, and typed events. `StepOutput` stores text, reasoning, reasoning_details, outcome, errors, tool calls, and tool observations.

`Event` is the typed event model used by `GraphEngine`, `LLMNode`, and `ToolNode`. M2 adds policy and tool invocation lifecycle events so tool audit can be rendered through the runtime event stream without making the tools layer import runtime types.

`Run.events` stores run-level typed events in addition to per-step events. M5 uses this list for snapshot replay so resume can reconstruct the visible transcript without re-running completed nodes; older snapshots can fall back to per-step events, then memory transcript. Snapshot persistence only serializes graph-level events (`step_id == ""`, such as `RUN_COMPLETED`) at the top level — step-scoped events live inside their owning `Step` — so a long session does not double-store every emit. `restore_run()` detects legacy snapshots that carry step events at the top level and treats them as authoritative to avoid duplicating after restore.

## Persistence Layer

`persistence/` defines the M5 snapshot boundary.

- `RunSnapshot` is a schema-versioned representation of one run: graph identity, state, memory items, artifacts, steps, and run-level events.
- `snapshot_run()` projects a live `Run` into a snapshot; `restore_run()` rebuilds a `Run` from a snapshot in a fresh process.
- `RunStore` is the persistence protocol; `FileRunStore` is the default local backend and writes `~/.austere/<run_id>/snapshot.json` with atomic replace.
- `codec.py` preserves JSON-safe values and bytes, and degrades un-serializable Python objects to metadata plus `None` on restore. The snapshot never stores `CompiledGraph`, nodes, route callables, LLM/provider/executor instances, or approval callbacks.

## Artifact Layer

`artifacts/` is an independent package because artifacts are not context, not provider output alone, and not graph topology. They are run-scoped data objects that can be referenced by memory, context projection, or later persistence.

- `Artifact` stores full content plus metadata and can produce an `ArtifactRef`.
- `ArtifactRef` is the lightweight reference kept in memory/context.
- `ArtifactStore` is the storage protocol.
- `InMemoryArtifactStore` is the current default attached to `Run.artifacts`.

`GraphEngine` stores full artifacts from `ToolObservation.result.artifacts` into `run.artifacts`, appends artifact refs to `MemoryStore`, and replaces the observation's artifacts with refs before appending the tool observation. This keeps large content out of LLM context while preserving traceability.

## LLM Layer

`core_v2/llm/` owns the model abstraction used by v2 runtime and graph nodes. It mirrors the v1 provider shape (`BaseLLM.generate()`, `BaseLLM.generate_stream()`, `StreamChunk`, `LLMFactory`) but lives under `core_v2` so v2 app/runtime code does not import from `core.llm`.

Current providers are OpenAI-compatible adapters for DeepSeek, OpenRouter, and local vLLM. The v1 `core/llm/` package remains available for v1 agents and playgrounds.

## Orchestration Layer

`orchestration/` runs graphs and owns graph-aware composition helpers.

### Graph And CompiledGraph

`Graph` is pure topology:

- `nodes: dict[str, Node]`
- `entry: str`
- `edges: list[Edge]`
- `conditional_routes: list[ConditionalRoute]`
- `metadata`

`Edge` is direct-only: `source -> target`.

`ConditionalRoute` models multi-branch routing. Its route function returns a path label, and `path_map` maps labels to target node ids or `None` for END. This avoids mixing direct fallback edges and boolean conditional edges.

`CompiledGraph` wraps runtime composition concerns:

- `graph`
- `context_builder`
- `initial_state`
- `metadata`

Agent builders return `CompiledGraph` so callers can pass one object to `GraphEngine.run()`, while the low-level `Graph` type stays independent of context/runtime configuration.

### GraphEngine

`GraphEngine.run()` accepts `Graph | CompiledGraph` and repeatedly:

1. Applies `CompiledGraph.initial_state` into `RunState.data` using `setdefault`.
2. Builds a `ContextWindow` for the current node via `DispatchContextBuilder.build(store, node_id=..., run_id=...)`.
3. Emits `NODE_STARTED`.
4. Runs the node.
5. Writes assistant messages, tool observations, and summaries to `MemoryStore`, tagging graph-produced items with `node_id`, `step_id`, and `run_id`. If `NodeResult.summary` is non-empty, calls `memory.append_summary()` instead of `memory.append_message()`.
6. Stores full tool artifacts in `Run.artifacts` and writes only artifact refs into memory/tool observations.
7. Updates `RunState.pending_tool_calls`.
8. Emits `NODE_COMPLETED`.
9. Records a `Step`.
10. Chooses the next node from `ConditionalRoute`, then direct `Edge`. A node can set `NodeResult.stop` to terminate the run early regardless of routing.
11. Updates `RunState.current_node` to the next node or `None` when complete, appends runtime events to `Run.events`, and calls an optional checkpoint callback.

If a node raises, `_run_node()` emits `NODE_FAILED`, records a failed `Step`, keeps `current_node` at the failed node, and re-raises the original exception.

Resume semantics are node-boundary only. `current_node` always means “the next node to execute”: after successful routing it points to the next node, after completion it is `None` with `done=True`, and after failure it remains at the failed node. A completed run is replayed but not executed again.

### Nodes

`ContextGateNode` is the ReAct entry node. It inspects the `ContextWindow` built with the same context policy as `LLMNode`, routes to `compact` when `TruncationReport.overflow_tokens > 0` or `force_compact` is set, and otherwise routes to `llm`. It does not call LLM, execute tools, or write memory. Its token estimate includes messages and exposed tool schemas.

`LLMNode` is intentionally pure: it only passes `ContextWindow.messages` and `ContextWindow.tools` to `BaseLLM.generate_stream()`, emits streaming deltas, assembles assistant messages, and returns typed tool calls. It accepts an optional `outcome_extractor` (pure `str -> str` function) that maps output text to a structured outcome label, which `ConditionalRoute` can use for routing decisions.

`ToolNode` stays thin: it parses tool call arguments, emits tool-call lifecycle events, delegates policy/approval/provider invocation to `ToolExecutor.execute()`, adapts `ToolAuditEvent` into runtime `EventKind`, and returns `ToolObservation` objects. It respects `ToolExecutionOutcome.continue_batch` and `continue_graph`.

`SummarizeNode` calls LLM with its `ContextWindow` (configured with `COMPACT_SYSTEM_PROMPT` and `COMPACT_TASK_MESSAGE`), emits streaming deltas, and returns `NodeResult.summary` with the generated text. Its output is persisted as `ItemKind.SUMMARY` by `GraphEngine._persist_result()`.

### Graph-Aware Context

`orchestration/context.py` provides per-node context dispatch:

`DispatchContextBuilder` dispatches `ContextBuilder.build()` calls to per-node `ContextBuilder` instances by `node_id`. Each node can have a completely different context strategy (e.g., Planner vs Executor in PlanSolve; LLM vs compact in ReAct). If a `node_id` is not registered and no `default` is provided, it raises `KeyError` instead of silently returning an empty window — typos and missing registrations surface immediately. `NullContextBuilder` is the explicit "this node has no context" choice and is used for `ToolNode` instances in every built-in graph (`tools`, `executor_tools`, `generator_tools`, `improver_tools`).

`PolicyContextBuilder` adapts `build_messages` / `build_tools` callables into `ContextBuilder` instances. Used by PlanSolve and Reflection graphs for phase-specific message filtering and tool schemas.

Helper functions (`full_history_messages`, `latest_user_text`, `latest_node_text`, `phase_history_messages`, `static_tools`) are used by agent build functions to construct per-phase message builders. They live under `orchestration/` because they depend on graph metadata such as `node_id` and `run_id`.

## Context Layer

`MemoryStore` stores durable run memory as ordered `MemoryItem` objects.

Current `ItemKind` values:

- `MESSAGE`
- `TOOL_RESULT`
- `ARTIFACT`
- `SUMMARY`

`MemoryStore` supports `append_summary()`, `latest_summary()`, and `items_after()` for adaptive context.

`AdaptiveHistoryBuilder` is the default context builder for ReAct. It projects:

1. System prompt (if configured)
2. Task message (for compact mode; if configured)
3. Latest `ItemKind.SUMMARY` (if exists) as a user message
4. All message/tool-observation groups after the latest summary (or all items if no summary)

It has two output modes:
- **Standard mode** (`task_message` empty): projects items to structured OpenAI messages via `_project_items()`
- **Compact mode** (`task_message` set): flattens items to a text transcript via `_flatten_items()`

Token counting is integrated via `TokenCounter`; when `estimated_tokens > token_budget * compact_threshold`, `TruncationReport.overflow_tokens` is set to the overflow amount. The estimate includes projected messages and exposed tool schemas. The builder does not truncate messages itself — it reports the overflow, and the graph route decides whether to route to the compact node.

`AdaptiveHistoryBuilder` is pure projection: no LLM calls, no implicit memory writes. LLM-backed summarization is the responsibility of `SummarizeNode`.

`FullHistoryBuilder` projects all message and tool-observation items without compression logic.

`PolicyContextBuilder` adapts `build_messages` / `build_tools` callables into `ContextBuilder` instances, with optional token counting and overflow reporting.

`DispatchContextBuilder` dispatches to per-node `ContextBuilder` instances by `node_id`. Unregistered nodes without a `default` raise `KeyError`; `NullContextBuilder` is the explicit "no context" registration for tool nodes.

## Tools Layer

The M2 tools layer contains:

- `ToolDefinition`
- `RiskLevel`
- `ToolProvider`
- `LocalToolProvider`
- `MCPToolProvider`
- `ToolExecutor`
- `ToolInvocation`
- `ToolCall`
- `ToolResult`
- `ToolObservation`
- `ToolApprovalResult`
- `ToolExecutionOutcome`
- `ToolAuditKind` / `ToolAuditEvent`
- `PolicySet` / `PolicyRule` / `PolicyResult`

Data flow:

```text
LLM stream chunks
  -> ToolCall
  -> RunState.pending_tool_calls
  -> ToolNode
  -> ToolInvocation
  -> ToolExecutor.execute()
  -> PolicySet
  -> optional approval_callback
  -> ToolProvider.invoke()
  -> ToolExecutionOutcome
  -> ToolObservation
  -> GraphEngine stores artifact refs
  -> MemoryStore
  -> ContextBuilder projects observation.to_message()
```

`ToolResult` represents provider/runtime execution result and contains `status`, `text`, `data`, `artifacts`, `error`, `exit_code`, `duration_ms`, and `metadata`. `artifacts` may contain full `Artifact` objects before graph storage or `ArtifactRef` objects after storage.

`PolicySet` supports policy rules that can allow, deny, or require approval, and policy decisions can control whether the current batch or graph continues.

`core_v2.tools.builtins` owns the default in-process local tools for v2 (`calculator`, `get_current_time`, `text_count`, `regex_match`, `json_parse`, `date_math`, `hash_text`) and exposes `build_local_provider()` for `AgentRuntimeV2` and the playground. v2 no longer imports these tool implementations from `core/tools/`.

`MCPToolProvider` is a v2 provider implemented against the MCP SDK. It does not import v1 `MCPToolManager`. The default config factory launches `core_v2.mcp.servers.*` modules by string path, keeping server process wiring under v2.

## Agent Graphs

### ReAct

`build_react_graph()` returns a `CompiledGraph` for a ReAct loop with adaptive context and compact support:

```text
gate -> [llm|compact]
llm -> [tools|END]
tools -> gate
compact -> gate
```

Routing: `gate` first builds the same adaptive context that `llm` would see. If the context exceeds token budget (`TruncationReport.overflow_tokens > 0`, including messages and exposed tool schemas) or `force_compact` is set, it routes to `compact`; otherwise it routes to `llm`. `llm` routes to `tools` only when `pending_tool_calls` is non-empty; otherwise it ends. The `compact` node uses `SummarizeNode` with `COMPACT_SYSTEM_PROMPT` and `COMPACT_TASK_MESSAGE`; `gate` and `llm` share the same `AdaptiveHistoryBuilder`, while `compact` uses its own compact-mode builder through `DispatchContextBuilder`.

Compact cycle: `gate` detects overflow before any normal LLM call → route to `compact` → `SummarizeNode` generates summary → `GraphEngine` persists as `ItemKind.SUMMARY` → route back to `gate` → `AdaptiveHistoryBuilder` reads latest summary and only includes post-summary items.

### PlanSolve

`build_plan_solve_graph()` returns:

```text
planner
  -> executor        route: plan
  -> END             route: clarification

executor
  -> executor_tools  route: tools
  -> summarizer      route: done
  -> executor        route: loop

executor_tools -> executor
summarizer -> END
```

The current graph does not implement interactive clarification. If the planner outputs `<clarification>`, the graph stops and preserves the planner output in memory/steps.

### Reflection

`build_reflection_graph()` returns:

```text
generator
  -> generator_tools route: tools
  -> critic          route: done and rounds > 0
  -> END             route: done and rounds == 0
  -> generator       route: loop

critic -> improver

improver
  -> improver_tools route: tools
  -> critic         route: done and more rounds
  -> END            route: done and rounds complete
  -> improver       route: loop
```

The route functions derive completed rounds from recorded steps and do not mutate `RunState.data`.

## TUI Integration (M5)

v2 ReAct 已经接入 REPL，和 v1 REPL 并存。推荐入口是 `austere` CLI（`app/cli.py`），默认 MCP host 模式 + cwd workspace + deepseek-v4-pro；`austere --resume [RUN_ID]` 可恢复最近或指定 run，`main.py --v2 --resume [RUN_ID]` 仍可用作 legacy 入口。v2 TUI 是
基于 Rich 的独立栈（`tui/v2/*`），**不 import 任何 v1 `tui/*` 模块**；v1 的
`tui/markdown.py / events.py / activity.py / style.py / renderer.py / prompt.py`
全部保持原样供 v1 REPL 使用。

| Path | 职责 |
|---|---|
| `app/runtime_v2.py` | `AgentRuntimeV2`：装配 LLM、`LocalToolProvider \| MCPToolProvider`、`ToolExecutor`、默认 `PolicySet`（risky 工具 require_approval）、`AdaptiveHistoryBuilder` × 2、session-scoped `Run` / `MemoryStore`、`FileRunStore`；`ROLE_PROMPT` 由普通 LLM context builder 注入，不作为 memory item 存储；提供 save/load/list/latest/autosave helpers。 |
| `app/runners_v2.py` | `run_react_v2()`：每轮 append user message，重建 `CompiledGraph`，跑 `GraphEngine.run(checkpoint=...)`，finally 中 `display.reset()`。`resume_react_v2()` 从恢复 run 的 `current_node` 继续，已完成 run 只 replay 不重跑。approval callback 由 `AgentRuntimeV2.start()` 一次性注入 `ToolExecutor`，runner 不再做 cursor 包装（`on_tool_approval_v2` 内部自己 `display.hide()`）。 |
| `app/repl_v2.py` | v2 REPL 主循环：`/exit /quit /help /messages /clear /stats /compact /summary /approval /tools /runs /save /resume [id|latest]`。只从 `tui/v2/*` 取 banner/prompt/render/approval，退出时显示 run id 和 `You can resume this run with: austere --resume <run_id>`。 |
| `tui/v2/theme.py` | `PALETTE` + `ATELIER_THEME` + `GLYPHS` — Atelier 暖色调色板（terracotta accent + slate-blue tool）；approval/menu/toolbar 复用 prompt accent，所有样式保持默认背景。 |
| `tui/v2/console.py` | 单例 Rich `Console`（绑定 `ATELIER_THEME`），`set_console()` 是测试 hook。 |
| `tui/v2/state.py` | `UI_STATUS_V2` + `toggle_approval_auto_v2` / `is_approval_auto_v2`，v2 own。 |
| `tui/v2/prompt.py` | `read_prompt_v2()`（输入区上下各一条 section_rule 形成「输入框」）+ `select_prompt_v2()`（approval 三选一菜单）；`PROMPT_STYLE` 显式覆盖 prompt_toolkit 自带的 `bottom-toolbar: reverse` / `completion-menu: bg:lightgray`，使用 `bg:default noreverse noinherit` 避免反色白底；toolbar label/separator 使用 prompt accent，value/hint 保持白色。 |
| `tui/v2/layout.py` | 布局原语：`left_ruled`、`microlabel`、`section_rule`、`labeled_block`、`key_value_lines`、`status_line`。tool 块靠 `▎` 左竖条 + 缩进做视觉分组，`left_ruled()` 会对 Rich wrapped 后的每一行补左竖条，**不画方框**（approval 是唯一例外）。 |
| `tui/v2/display.py` | `DisplayManager` 单例 — 持有唯一一个 Rich `Live`，三态 `idle/thinking/streaming` 切换；流式 markdown 采用**增量段落 commit**避免长内容 burning into scrollback（详见下方 bug fix 节）。 |
| `tui/v2/tool_renderers.py` | **核心扩展点**：`ToolRenderer` 基类 + `register()` / `get_renderer()` 注册表。内置 renderer 覆盖 filesystem、bash alias、run_bash、calculator、calculate、get_current_time 等，并用 Generic 兜底。 |
| `tui/v2/events.py` | `on_event_v2(event)` 按 `EventKind` 分发：streaming deltas 进 `DisplayManager`，工具事件走注册表，其它先 `display.hide()` 再 Rich `console.print()`。 |
| `tui/v2/approval.py` | `on_tool_approval_v2(invocation)` 是 `ToolExecutor.approval_callback` 兼容签名。先 `display.hide()`，再用 Rich `Panel` 渲染 detail；panel title 可追加 renderer 提供的 path/summary，最后 `select_prompt_v2()` 取用户决策。 |
| `tui/v2/renderer.py` | 静态屏：`print_banner / print_help / print_messages / print_stats / print_tools / print_summary / print_error / print_info`；`print_run_replay()` 优先按 `Run.events` replay，并按时间插入 user prompt block。 |

事件渲染策略（`tui/v2/events.py`）：

- `TEXT_DELTA` 进 `DisplayManager.feed_markdown()`，自动 transition 到 streaming Live；`node_id == "compact"` 时改走 `print_compact_text()` 普通 print，避免和 LLM 主输出粘连。
- `THINKING_DELTA` 不显示原文；`DisplayManager.show_thinking()` 用 Rich `Spinner` + 异步 timer 显示带 elapsed time 的「thinking · 1.2s」单行。
- `TOOL_CALL_STARTED` / `TOOL_CALL_COMPLETED` / `TOOL_DENIED` 经注册表渲染：tool head 是 `tool · name` 微标签，body 是 `▎` 左竖条 + 缩进内容，**全部用 Atelier 灰边规则**（不再画 `╭─ ─╯` 方框）。
- 文件工具调用阶段只在 microlabel 中展示路径（例如 `tool · read_file · src/main.rs`），不展开 path/offset/limit/expected 等参数；`grep` 保留 pattern/path，因为它是查询动作本身。
- `read_file` / `list_directory` / `grep` / `file_info` 成功结果静默（`quiet_result_on_ok = True`）；`run_bash` / `bash` 用 Rich `Syntax` 展示带高亮的输出；`calculator` 展示表达式结果；`write_file` / `update_file` 成功后只展示 status_line（`tool · update_file · ok · path`）。
- `write_file` 的完整待写内容 **只在 `on_tool_approval_v2()` 审批面板展示**，并按 path 推断 lexer 走 Rich `Syntax`；执行结果阶段不重复展示内容。
- `update_file` 的 unified diff **只在 `on_tool_approval_v2()` 审批面板展示**（用 `diff.add/remove/hunk/header/context` 的 ANSI 命名色），并额外展示 before/after 的 syntax-highlighted old/new 文本；执行结果阶段不重复展示 diff。
- `bash`/`run_bash` 审批面板只展示完整命令（`Syntax(..., "bash")`），不显示 chars/timeout 这类实现参数。
- `POLICY_DECIDED` 在 allow 时静默；deny 显示 `policy denied`，require approval 显示 `review required`，复用 `labeled_block` + danger/warning 色。
- `APPROVAL_REQUIRED` / `TOOL_INVOCATION_STARTED/COMPLETED/FAILED` 静默（与 policy/tool call 展示重叠）。
- `NODE_STARTED` / `NODE_COMPLETED` 对 `gate` 等节点静默；`compact` 节点用 `section_rule("compact · summarizing")` / `section_rule("compact · done")` 围起。
- `NODE_FAILED` 用 `labeled_block` + danger 样式。
- `RUN_COMPLETED` 调 `display.hide()` 收尾，自动 commit 任何剩余 markdown 尾段并追加 1 空行作与 read_prompt 上横线的视觉间隔。
- `CONTENT` **故意不渲染**：v2 `LLMNode` 在流式 `TEXT_DELTA` 后还会 emit `CONTENT` 携带完整文本作为汇总事件，再渲染一次会重复打印。有 `tests/tui/v2/test_events.py::test_content_event_is_silent` 守护。

### Streaming markdown — 增量 commit（关键 bug 修复）

把整个累积 buffer 持续灌进单个 `Live.update(Markdown(buffer))` 时，当内容
超过终端高度，每次 update 的「完整快照」会被 Rich Live 推入 scrollback 历史，
用户向上滚就看到一堆重复的中间快照。

`DisplayManager.feed_markdown(delta)` 因此采用「增量提交」策略：

1. delta 累积到 `_md_buffer`。
2. `_find_last_safe_commit_pos(buffer)` 找出最靠后的「安全段落边界」——空行
   边界，且**不在 ` ``` ` 围栏内**。返回的位置即可 commit 的字节末尾。
3. 已完成的前段通过 `get_console().print(Markdown(...))` 提交到正常
   scrollback；Rich 自动让这种 print 出现在 Live 区域**之上**。
4. 只把剩余的「正在写的尾段」放进 `Live.update(Markdown(tail))`。
5. `hide()` 时如果 buffer 还有未到边界的尾段，先 `live.update(Text(""))`
   清掉 Live 区，然后 `console.print(Markdown(tail))` 提交，再 teardown
   Live，最后 `console.line(1)` 与下一块（输入框、tool call、approval）
   形成 1 空行间隔。
6. Live 创建时 `vertical_overflow="crop"` 作为防御性 backstop。

代码块（` ``` `）和尚未闭合的 fence 都会被正确保护，单测
`tests/tui/v2/test_display.py::test_commit_pos_skips_blank_lines_inside_code_block`
和 `test_commit_pos_handles_unclosed_code_fence` 守住边界。

v1 `tui/events.py`、`tui/markdown.py`、`tui/activity.py`、`app/repl.py`、
`app/runtime.py`、`app/runners.py` 均保持原样，v2 接入是叠加而非替换。

## Testing And Playground

Run v2 tests:

```bash
uv run pytest tests/v2
uv run pytest tests/tui/v2                   # v2 Rich-based TUI 回归（display / events / approval / layout / prompt / tool renderers）
```

Run v2 playgrounds:

```bash
PYTHONPATH=. uv run python tests/v2/react_playground.py
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider openrouter
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider local --model Qwen3.6-27B
```

Launch v2 REPL (M5):

```bash
# Recommended: `austere` CLI (MCP host mode, cwd workspace, deepseek-v4-pro)
austere
austere --resume                                                                     # resume latest saved run
austere --resume <RUN_ID>                                                            # resume a specific run
austere --no-mcp                                                                     # local tools only
austere --mcp-mode sandbox                                                           # MCP sandbox
austere --token-budget 16000 --compact-threshold 0.8                                 # tune compact gate
austere --provider openrouter                                                        # switch provider
austere --docker-mcp                                                                # Docker-hosted MCP servers for filesystem and bash (streamable-http + optional Bearer auth via MCP_AUTH_TOKEN)

# Legacy entry:
PYTHONPATH=. python main.py --v2
PYTHONPATH=. python main.py --v2 --resume <RUN_ID>                                    # legacy resume entry
PYTHONPATH=. python main.py --v2 --mcp                                                # v2 ReAct + MCP sandbox
PYTHONPATH=. python main.py --v2 --token-budget 16000 --compact-threshold 0.8         # 调 compact gate
PYTHONPATH=. python main.py --v2 --mcp --mcp-mode host --mcp-workspace /tmp/scratch    # MCP host 模式
```

The playgrounds, `austere` CLI, and `--v2` REPL use the v2 graph/runtime path. They do not instantiate v1 `AustereReAct`.

## Current Limitations

- `AdaptiveHistoryBuilder` + `ContextGateNode` + `SummarizeNode` + compact route 已实现（M3 minimal loop）。Token estimate includes exposed tool schemas. Rolling multi-summary（嵌套 compaction）和更高级的 summarization 触发策略仍待处理。
- PlanSolve 和 Reflection 尚未接入 compact 支持。
- `AdaptiveHistoryBuilder` 和 `PolicyContextBuilder` 只报告 token 超限（`TruncationReport.overflow_tokens`），不做硬截断。超限消息可能到达 LLM API 导致 400 错误。
- approval 当前基于 inline callback；尚无 `HumanApprovalNode` / graph-level pause-resume 模型。
- artifact store 默认为仅内存实现；snapshot 可以保存当前 artifact 内容，但还没有文件/对象存储后端。
- v2 REPL/TUI 集成只接入 `build_react_graph()`；PlanSolve / Reflection 暂不接入当前 REPL。`austere` CLI 与 `main.py --v2` 均称为 v2 REPL，与默认 v1 ReAct REPL 并存。
- M5 resume 是 node-boundary 级别；不保证 LLM stream 中途恢复，也不保证危险工具 invocation 崩溃后的 exactly-once 语义。M5d 需要补 tool invocation journal / 人工确认策略。
