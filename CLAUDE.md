# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Build / Test / Run

```bash
uv sync                                     # Install dependencies (uses .venv)
uv run pytest                               # Run all unit tests
uv run pytest -m integration                # Run only integration tests (requires API keys)
uv run pytest path/to/test.py               # Run a single test file
uv run pytest tests/v2                      # Run core_v2 M0-M3 regression tests
PYTHONPATH=. python main.py                 # Launch REPL (in-process ToolRegistry)
PYTHONPATH=. python main.py --mcp           # Launch REPL (MCP safe tools only, sandbox mode)
PYTHONPATH=. python main.py --mcp --stream  # Launch REPL with MCP + streaming
PYTHONPATH=. python main.py --provider local --stream  # Launch REPL with local vLLM (no API key needed)
# MCP host mode with workspace:
PYTHONPATH=. python main.py --mcp --mcp-mode host --mcp-workspace /home/user/projects
# MCP standalone tests (not pytest — MCP subprocesses conflict with pytest-asyncio):
PYTHONPATH=. uv run python tests/test_mcp/run_mcp_tests.py
# v2 playgrounds:
PYTHONPATH=. uv run python tests/v2/react_playground.py
```

There is no linter or formatter configured yet.

## Environment

Required env vars (set in `.env` or shell):

| Variable | Purpose |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API key |
| `DEEPSEEK_BASE_URL` | Optional, defaults to `https://api.deepseek.com/v1` |
| `OPENROUTER_API_KEY` | OpenRouter API key |
| `OPENROUTER_BASE_URL` | Optional, defaults to `https://openrouter.ai/api/v1` |
| `TAVILY_API_KEY` | Tavily search API key (used by `web_search`; forwarded to the MCP safe server when present) |
| (none) | Local vLLM provider (`--provider local`) needs no API key; defaults to `http://192.168.192.124:8000/v1` |

## Architecture

This is an LLM agent framework with a pluggable model layer and a tool-calling loop.

### Agent types (v1 — learning baseline, not actively developed)

`BaseAgent` (`core/agent/base.py`), `AustereReAct`, `AusterePlanSolve`, `AustereReflection` — three hand-rolled ReAct/Plan-Solve/Reflection agents using `MemoryBuffer` + `LLMFactory` + `ToolRegistry|MCPToolManager` + `on_event` callback. They are intentionally minimal and kept as learning references; new work goes into core_v2.

Event types: `Thinking`, `Tool Call`, `Tool Result`, `Tool Denied`, `Content` (non-streaming), `TextDelta` / `ReasoningDelta` (streaming).

### core_v2 runtime prototype

`core_v2/` is the v2 runtime-first prototype. It coexists with v1 `core/agent/austere_*`; do not treat it as a drop-in replacement for the current unified REPL yet.

M2/M3 currently includes:
- `runtime/`: `Run`, `RunState`, `Step`, `StepOutput`, `Usage`, `Event`, `EventKind`
- `context/`: `MemoryStore` (`ItemKind.SUMMARY`, `append_summary`, `latest_summary`, `items_after`), `ContextWindow`, `ContextBuilder`, `FullHistoryBuilder`, `AdaptiveHistoryBuilder`, `TokenCounter`, `TiktokenCounter`
- `artifacts/`: `Artifact`, `ArtifactRef`, `ArtifactStore`, `InMemoryArtifactStore`
- `tools/`: `ToolCall`, `ToolInvocation`, `ToolResult`, `ToolObservation`, `ToolApprovalResult`, `ToolExecutionOutcome`, `ToolAuditKind`, `ToolAuditEvent`, `ToolExecutor`, `ToolProvider`, `LocalToolProvider`, `MCPToolProvider`, `PolicySet`
- `orchestration/`: `Graph`, `Edge`, `ConditionalRoute`, `CompiledGraph`, `GraphEngine`, `Node`, `NodeContext`, `NodeResult` (含 `summary` 字段), `DispatchContextBuilder`, `PolicyContextBuilder`
- `orchestration/nodes/`: `ContextGateNode`, `LLMNode`, `ToolNode`, `SummarizeNode`
- `agents/`: `build_react_graph()`, `build_plan_solve_graph()`, `build_reflection_graph()`

Current v2 graph flows:
```
ReAct:            gate -> [llm|compact], llm -> [tools|END], tools/compact -> gate
PlanSolve:        planner -> executor <-> executor_tools -> summarizer
Reflection:       generator <-> generator_tools -> critic -> improver <-> improver_tools
```

Important v2 boundaries:
- `MemoryStore` stores structured memory items; `ContextBuilder` projects them into provider-facing messages.
- `Graph` is pure topology. `CompiledGraph` carries graph-level `context_builder`, `initial_state`, and metadata.
- Direct edges use `Edge`; multi-branch routing uses `ConditionalRoute`, whose route function returns a path label mapped to a node id or END.
- `DispatchContextBuilder` dispatches to per-node `ContextBuilder` instances (`AdaptiveHistoryBuilder`, `PolicyContextBuilder`, `FullHistoryBuilder`) by `node_id`.
- `AdaptiveHistoryBuilder` does pure projection: system prompt + latest `ItemKind.SUMMARY` + all message/tool-observation groups after the latest summary. No LLM calls, no implicit memory writes. In compact mode (`task_message` set), history is flattened to text via `_flatten_items()` instead of structured messages.
- `SummarizeNode` is an explicit graph node that calls LLM and returns `NodeResult.summary`; `GraphEngine._persist_result()` writes it as `ItemKind.SUMMARY`.
- ReAct compact triggers: entrance `ContextGateNode` checks token threshold (`TruncationReport.overflow_tokens > 0`) or `force_compact` before normal LLM calls. `TokenCounter` estimates messages plus exposed tool schemas.
- `LLMNode` is a pure LLM API node. It consumes `ContextWindow.messages/tools` and does not own `ToolExecutor`.
- Tool schemas are placed in `ContextWindow.tools` by context builder; `ToolNode` is the only built-in node that executes `RunState.pending_tool_calls`.
- Tool calls move between nodes through `RunState.pending_tool_calls`, not through ad hoc `state.data` keys.
- `ToolExecutor.execute()` is the single strategy entry point for policy, approval, provider invocation, and audit emission. `ToolNode` stays thin: it parses arguments, delegates to the executor, adapts tools-layer `ToolAuditEvent` to runtime `EventKind`, and honors `continue_batch` / `continue_graph`.
- Tool execution returns `ToolExecutionOutcome` with a `ToolResult`; agent memory stores `ToolObservation`; context projection converts observations to OpenAI tool messages.
- Full `Artifact` objects are stored in `Run.artifacts`; memory and context store/project `ArtifactRef` values and summaries only.
- v2 MCP lives in `core_v2/tools/providers/mcp.py` and does not import or wrap v1 `core.mcp.client.MCPToolManager`. The v2 config factory may launch existing `core.mcp.servers.*` modules by string path.
- `GraphEngine` records typed events and steps. If a node raises, it emits `NODE_FAILED`, records a failed step, keeps `current_node` at the failing node, and re-raises.

Reference docs:
- `doc/v2_direction.md`
- `doc/v2_architecture.md`
- `doc/v2_current_structure.md`

### Application and TUI layer

`main.py` is intentionally thin: it parses CLI flags, configures logging, and delegates to `app.repl.repl()`.

| Path | Responsibility |
|---|---|
| `app/config.py` | Default models, role prompt, provider/env resolution |
| `app/runtime.py` | Tool setup, MCP lifecycle, lazy agent construction |
| `app/repl.py` | Main REPL loop and mode dispatch |
| `app/commands.py` | Slash command handling (`/mode`, `/messages`, `/clear`, etc.) |
| `app/runners.py` | Adapters that call each agent's `run()` / `run_stream()` |
| `app/state.py` | Mutable REPL state (`current_mode`, limits, stream flags) |
| `tui/style.py` | prompt_toolkit style, command completer, bottom toolbar state |
| `tui/prompt.py` | PromptSession creation and async input |
| `tui/markdown.py` | Markdown-ish terminal rendering, tables, code blocks, streaming deltas |
| `tui/renderer.py` | Banner, help, result, and memory rendering |
| `tui/events.py` | `on_event_styled()`, tool approval, tool-result preview, and planner clarification callback |

Keep `core/` free of terminal UI concerns. New agent logic belongs in `core/agent/`; new REPL commands belong in `app/commands.py`; rendering changes belong under `tui/`.

### Unified REPL

Supports all three Austere agent types with hot-switching via `/mode <react|plan|reflect>`. CLI flags: `--provider`, `--model`, `--stream`, plus `--mcp`, `--mcp-mode sandbox|host`, `--mcp-workspace`.

Tool approval is manual by default for `run_bash` and `write_file` in MCP mode. Approve/deny/deny-with-feedback options; deny-with-feedback cancels remaining calls in the batch and lets the model re-plan. `Shift+Tab` toggles auto-approve-all.

### Playgrounds

Agent playgrounds: `tests/agent/*_playground.py` (v1) and `tests/v2/react_playground.py` (v2). LLM playgrounds: `tests/llm/*_playground.py`. All require `PYTHONPATH=. python <file>`.

### Memory (v1)

`MemoryBuffer` (`core/memory/buffer.py`) — tiktoken-based token counting (`cl100k_base`). Prunes oldest non-system messages when tokens exceed 90% of `max_tokens`.

### LLM layer

`BaseLLM` — `generate(messages, tools)` (non-streaming) and `generate_stream(messages, tools)` (streaming SSE). `StreamChunk.delta_type` is `"text"`, `"reasoning"`, `"tool_call"`, or `"done"`. DeepSeek uses `reasoning_content`, OpenAI/GPT uses `reasoning`. Tool call deltas arrive fragmented by `tool_index`. `LLMFactory.create_llm(provider, model_name, api_key, **kwargs)` dispatches by provider (`"deepseek"`, `"openrouter"`, `"local"`). Extra `**kwargs` flow into every API call.

### Logger

(`core/logger.py`) — Structured logging under `agentic_learn.` namespace. `setup_logging()` once at startup; colored console to stderr; optional JSON file handler. Sub-loggers: `agentic_learn.agent`, `.tools`, `.memory`. `AgentLoggerAdapter` injects `agent_name`/`model` per record. Logs go to stderr, separate from streaming output — use `2>debug.log` to capture.

### Tool system (v1)

`ToolRegistry` (`core/tools/base.py`) — Maps tool names to callables with OpenAI function-calling JSON schemas. `execute(name, arguments)` JSON-decodes and dispatches. `register(..., requires_approval=True)` marks tools for runtime approval.

Built-in tools (each in its own file under `core/tools/`):

| Tool | File | Notes |
|---|---|---|
| `calculator` | `calculator.py` | Safe math via AST allowlist |
| `get_current_time` | `datetime_tool.py` | UTC time with optional strftime |
| `read_file` | `file_ops.py` | Filesystem read (commented out by default) |
| `write_file` | `file_ops.py` | Filesystem write (commented out) |
| `run_python` | `python_exec.py` | Subprocess-sandboxed Python with resource limits, restricted builtins, whitelisted imports |
| `web_search` | `web_search.py` | Tavily API (commented out) |
| `run_bash` | `bash_tool.py` | Shell in isolated tmpdir with resource limits and command blocklist (commented out) |

`create_default_registry()` currently registers `calculator`, `get_current_time`, `run_python`; other tools are commented out.

### MCP tool system (v1)

`core/mcp/` — MCP servers run as independent subprocesses communicating via JSON-RPC over stdin/stdout.

```
Agent ──> MCPToolManager ──stdio──> safe_server       (calculate, get_current_time, web_search, helpers, run_python)
                           ──stdio──> filesystem_server  (read_file, write_file)
                           ──stdio──> bash_server        (run_bash)
```

| File | Role |
|---|---|
| `core/mcp/client.py` | `MCPToolManager` — multi-server connection via `AsyncExitStack`, tool discovery, filtering |
| `core/mcp/config.py` | Pluggable config factory; safe/filesystem/bash server configs with risk & approval metadata |
| `core/mcp/servers/safe_server.py` | Safe tools (calculate, web_search, run_python, text/json/date/hash helpers) |
| `core/mcp/servers/filesystem_server.py` | read_file/write_file; sandbox (temp root) or host (workspace-bound) modes |
| `core/mcp/servers/bash_server.py` | run_bash; sandbox or host mode with command/path guardrails |

`MCPToolManager` interface matches `ToolRegistry`: `get_schemas(allowlist, exclude)`, `execute(name, arguments)`, `requires_approval(name)`. MCP tests are standalone scripts, not pytest (subprocess lifecycle conflicts with pytest-asyncio).

### Test infrastructure

`tests/agent/conftest.py` — shared fixtures (`tool_registry`, `llm_config`, `sample_tool_schemas`). Unit tests under `tests/agent/`, `tests/tools/`, `tests/mcp/`, `tests/tui/`, `tests/v2/`. E2E tests: `tests/llm/test_e2e_reasoning.py`, `tests/agent/agent_playground.py` (require API keys).

### LangGraph learning (demo/)

Task-driven learning workspace reimplementing hand-rolled agent patterns with LangGraph primitives. Workflow: Read `TaskXX.md` → write `stu_XX_*.py` → compare `tech_XX_*.py`. Run: `PYTHONPATH=. uv run python demo/<file>.py`.
