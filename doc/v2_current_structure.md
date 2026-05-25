# v2 Current Structure

本文描述 `core_v2/` 当前 M4 代码结构。不同于 `v2_architecture.md` 的长期设计路线，本文只记录"现在已经有什么"。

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
│   ├── context.py                  # DispatchContextBuilder + PolicyContextBuilder + node helpers
│   ├── engine.py                   # GraphEngine
│   ├── node.py                     # Node protocol, NodeContext, NodeResult
│   └── nodes/
│       ├── context_gate_node.py    # ContextGateNode
│       ├── llm_node.py             # LLMNode
│       ├── summarize_node.py       # SummarizeNode
│       └── tool_node.py            # ToolNode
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
    │   ├── calculator.py           # local calculator tool
    │   ├── datetime_tool.py        # local time tool
    │   ├── python_exec.py          # local Python execution tool
    │   └── provider.py             # build_local_provider()
    └── providers/
        ├── base.py                 # ToolProvider, ToolDefinition, RiskLevel
        ├── local.py                # LocalToolProvider
        ├── mcp.py                  # MCPToolProvider, MCPServerConfig
        └── mcp_config.py           # default MCP server config factory

tests/v2/
├── test_m0.py
├── test_m1_graph.py
├── test_m1_plan_solve.py
├── test_m1_reflection.py
├── test_m2_tools.py
├── test_m3_context.py
├── test_runtime_v2.py
├── react_playground.py

app/                                # v2 REPL 接入（M4）
├── runtime_v2.py                   # AgentRuntimeV2（LLM + provider + executor + session Run 装配）
├── runners_v2.py                   # run_react_v2()
└── repl_v2.py                      # v2 REPL 主循环和 slash commands

tui/                                # v2 渲染接入（M4）
├── events_v2.py                    # on_event_v2 / reset_event_stream_v2 / on_tool_approval_v2
└── activity.py                     # ActivityCursor.wrap_event_v2

tests/tui/
└── test_events_v2.py               # M4 事件路由回归
```

## Runtime Layer

`runtime/` defines data produced by a run.

`Run` contains:

- `id`
- `memory: MemoryStore`
- `artifacts: ArtifactStore`
- `state: RunState`

`RunState` contains:

- `iteration`
- `steps`
- `current_node`
- `done`
- `pending_tool_calls`
- `data`

`pending_tool_calls` remains the explicit protocol between `LLMNode` and `ToolNode`. `LLMNode` emits typed `ToolCall` objects, `GraphEngine` stores them on `RunState`, and `ToolNode` consumes them into `ToolObservation` objects.

`Step` records one node execution: input `ContextWindow`, `StepOutput`, usage, duration, and typed events. `StepOutput` stores text, reasoning, errors, tool calls, tool observations, and outcome.

`Event` is the typed event model used by `GraphEngine`, `LLMNode`, and `ToolNode`. M2 adds policy and tool invocation lifecycle events so tool audit can be rendered through the runtime event stream without making the tools layer import runtime types.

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

If a node raises, `_run_node()` emits `NODE_FAILED`, records a failed `Step`, keeps `current_node` at the failed node, and re-raises the original exception.

### Nodes

`ContextGateNode` is the ReAct entry node. It inspects the `ContextWindow` built with the same context policy as `LLMNode`, routes to `compact` when `TruncationReport.overflow_tokens > 0` or `force_compact` is set, and otherwise routes to `llm`. It does not call LLM, execute tools, or write memory. Its token estimate includes messages and exposed tool schemas.

`LLMNode` is intentionally pure: it only passes `ContextWindow.messages` and `ContextWindow.tools` to `BaseLLM.generate_stream()`, emits streaming deltas, assembles assistant messages, and returns typed tool calls. It accepts an optional `outcome_extractor` (pure `str -> str` function) that maps output text to a structured outcome label, which `ConditionalRoute` can use for routing decisions.

`ToolNode` stays thin: it parses tool call arguments, emits tool-call lifecycle events, delegates policy/approval/provider invocation to `ToolExecutor.execute()`, adapts `ToolAuditEvent` into runtime `EventKind`, and returns `ToolObservation` objects. It respects `ToolExecutionOutcome.continue_batch` and `continue_graph`.

`SummarizeNode` calls LLM with its `ContextWindow` (configured with `COMPACT_SYSTEM_PROMPT` and `COMPACT_TASK_MESSAGE`), emits streaming deltas, and returns `NodeResult.summary` with the generated text. Its output is persisted as `ItemKind.SUMMARY` by `GraphEngine._persist_result()`.

### Graph-Aware Context

`orchestration/context.py` provides per-node context dispatch:

`DispatchContextBuilder` dispatches `ContextBuilder.build()` calls to per-node `ContextBuilder` instances by `node_id`. Each node can have a completely different context strategy (e.g., Planner vs Executor in PlanSolve; LLM vs compact in ReAct).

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

`DispatchContextBuilder` dispatches to per-node `ContextBuilder` instances by `node_id`.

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

`core_v2.tools.builtins` owns the default in-process local tools for v2 (`calculator`, `get_current_time`, `run_python`) and exposes `build_local_provider()` for `AgentRuntimeV2` and the playground. v2 no longer imports these tool implementations from `core/tools/`.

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

## TUI Integration (M4)

v2 ReAct 已经接入 REPL，和 v1 REPL 并存。入口由 `main.py --v2` 路由：

| Path | 职责 |
|---|---|
| `app/runtime_v2.py` | `AgentRuntimeV2`：装配 LLM、`LocalToolProvider \| MCPToolProvider`、`ToolExecutor`、默认 `PolicySet`（risky 工具 require_approval）、`AdaptiveHistoryBuilder` × 2、session-scoped `Run` / `MemoryStore`；`ROLE_PROMPT` 由普通 LLM context builder 注入，不作为 memory item 存储。 |
| `app/runners_v2.py` | `run_react_v2()`：每轮 append user message，重建 `CompiledGraph`，把 cursor 包装后的 approval callback 临时注入 `ToolExecutor`，跑 `GraphEngine.run` 并 flush markdown。 |
| `app/repl_v2.py` | v2 REPL 主循环：`/exit /quit /help /messages /clear /stats /compact /summary /approval /tools`。复用 `read_prompt` / `print_banner` / `print_fragments`。 |
| `tui/events_v2.py` | `on_event_v2(event: Event)` 按 `EventKind` 路由；`on_tool_approval_v2(invocation)` 是 `ToolExecutor.approval_callback` 兼容签名。 |
| `tui/activity.py` | 新增 `ActivityCursor.wrap_event_v2(callback)`，pause/resume 逻辑与 `wrap_event` 一致。 |

事件渲染策略（`tui/events_v2.py`）：

- `TEXT_DELTA` 进 markdown stream；`node_id == "compact"` 时改用普通 print 避免和 LLM 主输出粘连。
- `THINKING_DELTA` 不显示原文；`ActivityCursor` 维持动态颜色的 `Thinking` 状态，字段本身不闪烁。
- `TOOL_CALL_STARTED` / `TOOL_CALL_COMPLETED` / `TOOL_DENIED` 渲染为用户可读动作块，不再显示 `Tool Call` / `Tool Result` 标签。
- `read_file` / `list_directory` / `grep` / `file_info` 成功结果静默，只保留动作提示；`run_bash` / `run_python` / `calculator` 展示输出；`write_file` / `update_file` 展示摘要或错误。
- `update_file` 的 diff 只在 `on_tool_approval_v2()` 审批面板展示，且审批阶段不省略 diff；执行成功后不重复显示 diff。
- `POLICY_DECIDED` 在 allow 时静默；deny 显示 `Policy denied`，require approval 显示 `Review required`。
- `APPROVAL_REQUIRED` / `TOOL_INVOCATION_STARTED/COMPLETED/FAILED` 静默（与 policy/tool call 展示重叠）。
- `NODE_STARTED` / `NODE_COMPLETED` 对 `gate` 节点静默；`compact` 节点输出边框。
- `NODE_FAILED` 用 error 样式。
- `RUN_COMPLETED` 调 `flush_markdown_stream` 收尾。
- `CONTENT` **故意不渲染**：v2 `LLMNode` 在流式输出 `TEXT_DELTA` 后还会 emit `CONTENT` 携带完整文本作为汇总事件，再渲染一次会重复打印。该约定有 `tests/tui/test_events_v2.py::test_content_event_is_silent_to_avoid_duplicate_with_text_delta` 守护。

v1 `tui/events.py`、`app/repl.py`、`app/runtime.py`、`app/runners.py` 均保持原样，v2 接入是叠加而非替换。

## Testing And Playground

Run v2 tests:

```bash
uv run pytest tests/v2
uv run pytest tests/tui/test_events_v2.py    # v2 事件渲染回归
```

Run v2 playgrounds:

```bash
PYTHONPATH=. uv run python tests/v2/react_playground.py
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider openrouter
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider local --model Qwen3.6-27B
```

Launch v2 REPL (M4):

```bash
PYTHONPATH=. python main.py --v2
PYTHONPATH=. python main.py --v2 --mcp                                                # v2 ReAct + MCP sandbox
PYTHONPATH=. python main.py --v2 --token-budget 16000 --compact-threshold 0.8         # 调 compact gate
PYTHONPATH=. python main.py --v2 --mcp --mcp-mode host --mcp-workspace /tmp/scratch    # MCP host 模式
```

The playgrounds and `--v2` REPL use the v2 graph/runtime path. They do not instantiate v1 `AustereReAct`.

## Current Limitations

- `AdaptiveHistoryBuilder` + `ContextGateNode` + `SummarizeNode` + compact route 已实现（M3 minimal loop）。Token estimate includes exposed tool schemas. Rolling multi-summary（嵌套 compaction）和更高级的 summarization 触发策略仍待处理。
- PlanSolve 和 Reflection 尚未接入 compact 支持。
- `AdaptiveHistoryBuilder` 和 `PolicyContextBuilder` 只报告 token 超限（`TruncationReport.overflow_tokens`），不做硬截断。超限消息可能到达 LLM API 导致 400 错误。
- approval 当前基于 inline callback；尚无 `HumanApprovalNode` 暂停/恢复模型。
- artifact store 默认为仅内存实现。
- v2 REPL/TUI 集成（M4）只接入 `build_react_graph()`；PlanSolve / Reflection 暂不接入当前 REPL。`--v2` 与默认 v1 ReAct REPL 并存，未来再考虑是否合并。
- 无 Run 持久化或恢复（M5）。
