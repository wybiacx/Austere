# v2 Current Structure

本文是 `core_v2/` 当前 M0 代码结构说明。它描述“现在已经有什么”，不同于 `v2_architecture.md` 的设计方向。

## Directory Map

```text
core_v2/
├── agents/
│   └── react.py                    # build_react_graph()
├── context/
│   ├── memory_store.py             # MemoryStore, MemoryItem, ItemKind
│   ├── window.py                   # ContextWindow, TruncationReport
│   └── builders/
│       ├── base.py                 # ContextBuilder protocol
│       └── full_history.py         # FullHistoryBuilder
├── llm/
│   └── __init__.py                 # re-export v1 BaseLLM / LLMFactory
├── orchestration/
│   ├── graph.py                    # Graph, Edge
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
    ├── call.py                     # ToolCall
    ├── executor.py                 # ToolExecutor
    ├── invocation.py               # ToolInvocation
    ├── observation.py              # ToolObservation
    ├── result.py                   # ToolResult
    ├── policy/
    │   └── set.py                  # PolicySet, PolicyDecision
    └── providers/
        ├── base.py                 # ToolProvider, ToolDefinition, RiskLevel
        └── local.py                # LocalToolProvider

tests/v2/
├── test_m0.py                      # M0 regression tests
└── react_playground.py             # v2 ReAct interactive playground
```

## Runtime Layer

`runtime/` defines data produced by a run.

### Run

`Run` is the top-level object for one execution. It currently holds:

- `id`
- `memory`
- `state`

`RunState` holds mutable execution state:

- `iteration`
- `steps`
- `current_node`
- `done`
- `pending_tool_calls`
- `data`

`pending_tool_calls` is the explicit M0 protocol between `LLMNode`, `RouterNode`, and `ToolNode`.

### Step

`Step` records one node execution:

- `id`
- `node_id`
- `inputs: ContextWindow`
- `output: StepOutput`
- `usage`
- `duration_ms`
- `events`

`StepOutput` currently stores:

- text and reasoning
- error text for failed nodes
- typed `ToolCall` objects
- structured `ToolObservation` objects

### Event

`Event` is the typed event model. Current event kinds cover:

- text/reasoning deltas
- tool call lifecycle
- node started/completed/failed
- run completed
- content fallback

## Orchestration Layer

`orchestration/` runs graphs.

### Graph

`Graph` contains:

- `nodes`
- `entry`
- `edges`

`Edge.condition` exists but is not evaluated yet. Conditional behavior in M0 is implemented through `RouterNode`.

### GraphEngine

`GraphEngine.run()` repeatedly:

1. Builds a `ContextWindow` for the current node.
2. Emits `NODE_STARTED`.
3. Runs the node.
4. Writes messages and tool observations to `MemoryStore`.
5. Updates `RunState.pending_tool_calls`.
6. Emits `NODE_COMPLETED`.
7. Records a `Step`.
8. Moves to the next node or marks the run done.

If a node raises, `_run_node()` emits `NODE_FAILED`, records a failed `Step`, keeps `current_node` at the failed node, and re-raises the original exception.

### Nodes

`LLMNode` calls `BaseLLM.generate_stream()`, emits streaming deltas, assembles assistant messages, and converts streamed tool-call fragments into typed `ToolCall` objects.

`RouterNode` chooses the next node. `react_route()` returns the tool node when `RunState.pending_tool_calls` is non-empty; otherwise it returns `None` to stop.

`ToolNode` consumes `RunState.pending_tool_calls`, executes each call through `ToolExecutor`, and returns `ToolObservation` objects.

## Context Layer

`MemoryStore` stores durable run memory as ordered `MemoryItem` objects.

Current `ItemKind` values:

- `MESSAGE`
- `TOOL_RESULT`
- `ARTIFACT`
- `SUMMARY`

M0 uses:

- `MESSAGE` for user/system/assistant messages.
- `TOOL_RESULT` for structured `ToolObservation` objects.

`FullHistoryBuilder` projects memory into model context:

- message items are appended directly.
- tool observations are converted via `ToolObservation.to_message()`.

This is the first concrete split between memory and context: memory stores structured objects, context contains provider-facing messages.

## Tools Layer

The M0 tools layer is split into definitions, providers, executor, invocation, result, and observation.

### ToolDefinition And Provider

`ToolDefinition` stores name, description, JSON schema, risk level, provider name, and metadata. It can render itself as OpenAI function schema.

`ToolProvider` exposes:

- `list()`
- `schemas()`
- `invoke(name, arguments)`

`LocalToolProvider` is the current provider implementation. It maps tool names to Python callables.

### ToolExecutor

`ToolExecutor` is the single execution entrypoint:

1. Build a policy `Invocation`.
2. Ask `PolicySet.decide()`.
3. Optionally deny before execution.
4. Invoke provider.
5. Normalize exceptions into `ToolResult(status="error")`.

`PolicySet` currently defaults to `ALLOW`.

### ToolCall / ToolInvocation / ToolResult / ToolObservation

`ToolCall` is the typed form of an LLM-requested tool call. It preserves the raw OpenAI-shaped dict and can project itself back into OpenAI format.

`ToolInvocation` is the executor-facing call request.

`ToolResult` is the provider/runtime execution result:

- `status`
- `text`
- `data`
- `artifacts`
- `error`
- `exit_code`
- `duration_ms`
- `metadata`

`ToolObservation` is the agent-facing observation of a completed tool call:

- `tool_call_id`
- `tool_name`
- `arguments`
- `result`

It projects into an LLM tool message with `to_message()`.

## ReAct M0 Flow

The current ReAct graph is built by `build_react_graph()`:

```text
llm -> router -> tools -> llm
```

Detailed flow:

1. User/system messages already exist in `MemoryStore`.
2. `GraphEngine` enters `LLMNode`.
3. `FullHistoryBuilder` builds messages.
4. `LLMNode` streams response chunks.
5. If tool calls appear, `LLMNode` returns typed `ToolCall` objects.
6. `GraphEngine` writes assistant message and sets `RunState.pending_tool_calls`.
7. `RouterNode` sees pending calls and routes to `ToolNode`.
8. `ToolNode` executes calls and returns `ToolObservation` objects.
9. `GraphEngine` stores observations and clears `pending_tool_calls`.
10. Edge routes back to `LLMNode`.
11. The next LLM call sees tool messages via context projection.
12. If no tool calls appear, `RouterNode` stops the graph.

## Testing And Playground

Run v2 tests:

```bash
uv run pytest tests/v2/test_m0.py
```

Run v2 ReAct playground:

```bash
PYTHONPATH=. uv run python tests/v2/react_playground.py
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider openrouter
PYTHONPATH=. uv run python tests/v2/react_playground.py --provider local --model Qwen3.6-27B
```

The playground uses the v2 graph/runtime path. It does not instantiate v1 `AustereReAct`.

## Current Limitations

- `PolicySet` is only an allow-all stub.
- approval/denial control flow is not implemented.
- `Edge.condition` is not evaluated.
- only `FullHistoryBuilder` exists.
- no artifact store yet.
- no MCP provider yet.
- no v2 REPL/TUI integration yet.
- no Run persistence or resume.
