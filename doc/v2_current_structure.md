# v2 Current Structure

本文描述 `core_v2/` 当前 M2 代码结构。M3 尚未开始实现；本文只记录“现在已经有什么”，不同于 `v2_architecture.md` 的长期设计路线。

## Directory Map

```text
core_v2/
├── agents/
│   ├── react.py                    # build_react_graph()
│   ├── plan_solve.py               # build_plan_solve_graph()
│   ├── reflection.py               # build_reflection_graph()
│   ├── react_plan_solve.py         # ReAct 主、按需辅助 plan graph
│   └── prompts.py                  # v2 graph prompt constants
├── artifacts/
│   ├── model.py                    # Artifact, ArtifactRef
│   └── store.py                    # ArtifactStore, InMemoryArtifactStore
├── context/
│   ├── memory_store.py             # MemoryStore, MemoryItem, ItemKind
│   ├── window.py                   # ContextWindow, TruncationReport
│   └── builders/
│       ├── base.py                 # ContextBuilder protocol
│       └── full_history.py         # FullHistoryBuilder
├── llm/
│   └── __init__.py                 # re-export v1 BaseLLM / LLMFactory
├── orchestration/
│   ├── graph.py                    # Graph, Edge, ConditionalRoute
│   ├── spec.py                     # CompiledGraph
│   ├── context.py                  # GraphContextBuilder + node-aware helpers
│   ├── engine.py                   # GraphEngine
│   ├── node.py                     # Node protocol, NodeContext, NodeResult
│   └── nodes/
│       ├── llm_node.py             # LLMNode
│       ├── router_node.py          # RouterNode, react_route()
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
├── test_m1_react_plan_solve.py
├── test_m2_tools.py
├── react_playground.py
└── react_plan_solve_playground.py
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

`Step` records one node execution: input `ContextWindow`, `StepOutput`, usage, duration, and typed events. `StepOutput` stores text, reasoning, errors, tool calls, and tool observations.

`Event` is the typed event model used by `GraphEngine`, `LLMNode`, and `ToolNode`. M2 adds policy and tool invocation lifecycle events so tool audit can be rendered through the runtime event stream without making the tools layer import runtime types.

## Artifact Layer

`artifacts/` is an independent package because artifacts are not context, not provider output alone, and not graph topology. They are run-scoped data objects that can be referenced by memory, context projection, or later persistence.

- `Artifact` stores full content plus metadata and can produce an `ArtifactRef`.
- `ArtifactRef` is the lightweight reference kept in memory/context.
- `ArtifactStore` is the storage protocol.
- `InMemoryArtifactStore` is the current default attached to `Run.artifacts`.

`GraphEngine` stores full artifacts from `ToolObservation.result.artifacts` into `run.artifacts`, appends artifact refs to `MemoryStore`, and replaces the observation's artifacts with refs before appending the tool observation. This keeps large content out of LLM context while preserving traceability.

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
2. Builds a `ContextWindow` for the current node using the compiled context builder or engine default builder.
3. Emits `NODE_STARTED`.
4. Runs the node.
5. Writes assistant messages and tool observations to `MemoryStore`, tagging graph-produced items with `node_id`, `step_id`, and `run_id`.
6. Stores full tool artifacts in `Run.artifacts` and writes only artifact refs into memory/tool observations.
7. Updates `RunState.pending_tool_calls`.
8. Emits `NODE_COMPLETED`.
9. Records a `Step`.
10. Chooses the next node from `NodeResult.next_node`, then `ConditionalRoute`, then direct `Edge`.

If a node raises, `_run_node()` emits `NODE_FAILED`, records a failed `Step`, keeps `current_node` at the failed node, and re-raises the original exception.

### Nodes

`LLMNode` is intentionally pure: it only passes `ContextWindow.messages` and `ContextWindow.tools` to `BaseLLM.generate_stream()`, emits streaming deltas, assembles assistant messages, and returns typed tool calls.

`ToolNode` is the only built-in node that executes `RunState.pending_tool_calls`, but it stays thin: it parses tool call arguments, emits tool-call lifecycle events, delegates policy/approval/provider invocation to `ToolExecutor.execute()`, adapts `ToolAuditEvent` into runtime `EventKind`, and returns `ToolObservation` objects. It respects `ToolExecutionOutcome.continue_batch` and `continue_graph`.

`RouterNode` remains for the M0 ReAct graph and compatibility. M1/M2 graphs can also use `ConditionalRoute` directly.

### Graph-Aware Context

`orchestration/context.py` contains `GraphContextBuilder`, `NodeContextPolicy`, and helpers for node-aware memory projection. It lives under `orchestration/` because it depends on graph metadata such as `node_id` and `run_id`.

The neutral context layer still only defines `MemoryStore`, `ContextWindow`, `ContextBuilder`, and `FullHistoryBuilder`.

## Context Layer

`MemoryStore` stores durable run memory as ordered `MemoryItem` objects.

Current `ItemKind` values:

- `MESSAGE`
- `TOOL_RESULT`
- `ARTIFACT`

`FullHistoryBuilder` projects all message items directly and tool observations via `ToolObservation.to_message()`. Artifact items are refs, not full content. Tool observations with artifact refs project summaries into tool messages.

M3 has not implemented `AdaptiveContextBuilder`, rolling summaries, or bounded recent-context projection yet. The target direction is documented in `v2_architecture.md`: context builders should remain pure projection, while LLM-backed summarization should be explicit graph/runtime work.

Graph-specific context policy is not placed in `context/`; it is in `orchestration/context.py` so lower context abstractions do not depend on graph/node semantics.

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

`PolicySet` is no longer an allow-all stub. It supports policy rules that can allow, deny, or require approval, and policy decisions can control whether the current batch or graph continues.

`MCPToolProvider` is a v2 provider implemented against the MCP SDK. It does not import v1 `MCPToolManager`. The default config factory can still launch existing v1 MCP server modules by string path, which keeps server implementations reusable without coupling v2 to the v1 manager.

## Agent Graphs

### ReAct

`build_react_graph()` returns a `CompiledGraph` for the M0-compatible flow:

```text
llm -> router -> tools -> llm
```

It still uses `RouterNode` for the pending-tool decision. Tool schemas are exposed through the compiled graph context builder, not through `LLMNode`.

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

### ReAct + Auxiliary Plan

`build_react_plan_solve_graph()` is ReAct-first. A decider node asks the model whether the current turn needs an auxiliary plan:

```text
plan_decider
  -> planner route: plan
  -> react   route: direct

planner -> react
react
  -> react_tools route: tools
  -> END         route: no tools
react_tools -> react
```

Only when the model decides `plan` does the graph inject an auxiliary plan into the ReAct context. Direct mode skips the planner.

## Testing And Playground

Run v2 tests:

```bash
uv run pytest tests/v2
```

Run v2 playgrounds:

```bash
PYTHONPATH=. uv run python tests/v2/react_playground.py
PYTHONPATH=. uv run python tests/v2/react_plan_solve_playground.py
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider openrouter
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider local --model Qwen3.6-27B
```

The playgrounds use the v2 graph/runtime path. They do not instantiate v1 `AustereReAct`.

## Current Limitations

- M3 context strategy has not started yet; current v2 context is still full-history projection.
- No `AdaptiveContextBuilder`, rolling summary, `SummarizeNode`, recent-context builder, advanced summarization trigger, or production token counter exists yet.
- approval is currently inline callback based; there is no `HumanApprovalNode` pause/resume model yet.
- artifact store default is in-memory only.
- no v2 REPL/TUI integration yet.
- no Run persistence or resume.
