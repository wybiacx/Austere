# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Build / Test / Run

```bash
uv sync                                     # Install dependencies (uses .venv)
uv run pytest                               # Run all unit tests
uv run pytest -m integration                # Run only integration tests (requires API keys)
uv run pytest path/to/test.py               # Run a single test file
uv run pytest tests/v2                      # Run core_v2 M0/M1/M2 regression tests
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

### Agent types

**`BaseAgent`** (`core/agent/base.py`) — The generic orchestrator. Runs a tool-calling loop: calls `llm.generate()`, processes tool_calls, repeats until the LLM returns content without tool_calls or `max_iterations` is exhausted. Both `run()` and `run_with_stream()` are implemented directly in the class.

**`AustereReAct`** (`core/agent/austere_react.py`) — Minimal ReAct agent for learning the core control flow. No text-parsed ReAct mode, no logger — just the bare loop. Runs: Thought → Action → Observation → Thought → … Supports both `run()` (non-streaming) and `run_stream()` (streaming via `generate_stream`). Uses `on_event` callback with these event types: `Thinking`, `Tool Call`, `Tool Result`, `Tool Denied`, `Content` (non-streaming), plus `TextDelta` and `ReasoningDelta` (streaming increments). Supports `on_tool_approval` for tools whose registry/manager marks them as requiring approval.

**`AusterePlanSolve`** (`core/agent/austere_plan_solve.py`) — Plan → Execute → Summarize agent with three separate `MemoryBuffer` instances (one per phase). The Planner outputs XML (`<plan>` with `<step>` tags, or `<clarification>` when ambiguous). The Executor works silently in Phase 1, then writes an `<execution>` report in Phase 2 with an explicit `<done/>` marker. The Summarizer synthesizes plan + execution into a final `<summary>`. Supports `on_clarity` callback for interactive clarification. Both `run()` and `run_stream()` are provided; `run_stream()` has per-phase streaming variants (`_plan_stream`, `_executor_stream`, `_summarize_stream`) that use `generate_stream`.

**`AustereReflection`** (`core/agent/austere_reflection.py`) — Generate → Critique → Improve agent with three `MemoryBuffer` instances. Generator produces `<answer>` with separate `<reasoning>` and `<response>` tags. Critic examines the answer across accuracy/completeness/logic/precision dimensions and writes `<critique>`. Improver addresses every issue and writes a final `<answer>` with `<changes>` + `<response>`. Supports configurable `reflection_rounds` (default 2) and `on_event` callback. Both `run()` and `run_stream()` are provided; `run_stream()` has per-phase streaming variants (`_generate_stream`, `_critic_stream`, `_improver_stream`) that use `generate_stream`.

All Austere agents share the same pattern: `MemoryBuffer` for message management, `LLMFactory.create_llm()` for the LLM, `ToolRegistry | MCPToolManager` for tools (both provide `get_schemas()` + `async execute()`), and `on_event(phase, event_type, detail)` callback for streaming execution progress to the caller.

Event types: `Thinking`, `Tool Call` (emitted in both streaming and non-streaming modes). `TextDelta` / `ReasoningDelta` (streaming only, per-chunk). `Content` (non-streaming only — streaming content is covered by `TextDelta`). `Tool Result` is emitted by Austere agents and rendered in the REPL as a short preview; bash-style trailing `[exit code: N]` lines are displayed in the result label instead of the body. `BaseAgent` uses the logger (`AgentLoggerAdapter`) instead of `on_event`.

### core_v2 runtime prototype

`core_v2/` is the v2 runtime-first prototype. It coexists with v1 `core/agent/austere_*`; do not treat it as a drop-in replacement for the current unified REPL yet.

M2/M3 currently includes:
- `runtime/`: `Run`, `RunState`, `Step`, `StepOutput`, `Usage`, `Event`, `EventKind`
- `context/`: `MemoryStore` (`ItemKind.SUMMARY`, `append_summary`, `latest_summary`, `items_after`), `ContextWindow`, `ContextBuilder`, `FullHistoryBuilder`, `AdaptiveHistoryBuilder`, `TokenCounter`, `TiktokenCounter`
- `artifacts/`: `Artifact`, `ArtifactRef`, `ArtifactStore`, `InMemoryArtifactStore`
- `tools/`: `ToolCall`, `ToolInvocation`, `ToolResult`, `ToolObservation`, `ToolApprovalResult`, `ToolExecutionOutcome`, `ToolAuditKind`, `ToolAuditEvent`, `ToolExecutor`, `ToolProvider`, `LocalToolProvider`, `MCPToolProvider`, `PolicySet`
- `orchestration/`: `Graph`, `Edge`, `ConditionalRoute`, `CompiledGraph`, `GraphEngine`, `Node`, `NodeContext`, `NodeResult` (含 `summary` 字段), `DispatchContextBuilder`, `PolicyContextBuilder`
- `orchestration/nodes/`: `LLMNode`, `ToolNode`, `SummarizeNode`
- `agents/`: `build_react_graph()`, `build_plan_solve_graph()`, `build_reflection_graph()`

Current v2 graph flows:
```
ReAct:            llm -> [tools|compact] -> llm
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
- ReAct compact triggers: token threshold (`TruncationReport.overflow_tokens > 0`) or `force_compact` flag.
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

The interactive REPL is split into two non-core layers:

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

The unified REPL supports all three Austere agent types with hot-switching via `/mode <react|plan|reflect>`.

CLI flags: `--provider`, `--model`, `--stream` (enables streaming via `run_stream()`), plus MCP flags:
- `--mcp` — use MCP tool servers instead of in-process `ToolRegistry`
- `--mcp-mode sandbox|host` — sandbox defaults to safe tools only; host gives filesystem/bash access to `--mcp-workspace` paths
- `--mcp-workspace /a,/b` — comma-separated allowed paths for filesystem + bash in host mode

When `--mcp` is used, `app/runtime.py` creates an `MCPToolManager` and passes it to agents instead of `ToolRegistry`. Each mode has its own command set (e.g. `/stats` in react, `/clarify N` / `/exec N` in plan, `/rounds N` in reflect).

Tool approval in the REPL is manual by default for tools marked by the tool layer, currently `run_bash` and `write_file` in MCP mode. The approval prompt offers approve, deny, or deny with feedback. Deny-without-feedback stops the current ReAct turn after adding synthetic tool results for protocol consistency; deny-with-feedback cancels the remaining tool calls in the current batch and lets the model re-plan from the feedback. Press `Shift+Tab` in the prompt to toggle between manual approval and auto-approve-all mode; the bottom toolbar shows the current approval mode.

### Agent playgrounds

Individual playgrounds for deeper testing of each agent. All accept `--provider deepseek|openrouter`, `--model`, `--max-iter`, `--stream`:

| File | Agent | Notes |
|---|---|---|
| `tests/agent/agent_playground.py` | `BaseAgent` | Runs 4 preset scenarios (calculator, multi-tool, python, no-tool); `--prompt` overrides, `--stream` |
| `tests/agent/agent_playground2.py` | `BaseAgent` | Interactive multi-turn REPL with `/messages`, `/clear`, `/stats`, `/exit` |
| `tests/agent/austere_react_playground.py` | `AustereReAct` | Interactive multi-turn REPL with styled `on_event` output; `--stream` for streaming |
| `tests/agent/austere_plan_solve_playground.py` | `AusterePlanSolve` | Interactive task runner with `--prompt` and styled `on_event` output; `--stream` for streaming |
| `tests/agent/austere_reflection_playground.py` | `AustereReflection` | Interactive task runner with `--prompt`, `/rounds N`, and styled `on_event` output; `--stream` for streaming |
| `tests/v2/react_playground.py` | `core_v2` ReAct | Interactive v2 graph/runtime playground with `/messages`, `/clear`, `/stats`, `/exit` |

All agent playgrounds require `PYTHONPATH=. python tests/agent/<playground>.py`.

LLM playgrounds: `tests/llm/deepseek_playground.py`, `tests/llm/openrouter_playground.py`.

Raw streaming observation: `PYTHONPATH=. uv run python tests/llm/test_stream_reasoning.py` (tests reasoning across GPT, DeepSeek, Claude models).

core_v2 playgrounds: `PYTHONPATH=. uv run python tests/v2/react_playground.py`.

### Memory

`MemoryBuffer` (`core/memory/buffer.py`) — Manages conversation context with tiktoken-based token counting (`cl100k_base` encoder). On `update_usage()`, triggers `_prune()` when tokens exceed 90% of `max_tokens`; prunes oldest non-system messages until under 60%. Missing provider usage is ignored. Token counting covers `content`, `reasoning`, `reasoning_content`, `reasoning_details`, and `tool_calls` fields.

### LLM layer

`BaseLLM` (`core/llm/base.py`) — ABC with two async interfaces:

- `generate(messages, tools) -> LLMCallResult` — non-streaming.
- `generate_stream(messages, tools) -> AsyncIterator[StreamChunk]` — streaming via SSE. Requests include `stream_options={"include_usage": True}` by default. `StreamChunk.delta_type` is one of `"text"`, `"reasoning"`, `"tool_call"`, `"done"`. Reasoning field names differ by provider: DeepSeek uses `reasoning_content`, OpenAI/GPT uses `reasoning`; probed via `getattr` and annotated in `StreamChunk.reasoning_field`. Tool call deltas arrive fragmented (id, name, arguments by `tool_index`). `usage` and `finish_reason` are yielded on one final `"done"` chunk after the stream ends; `reasoning_details` are accumulated across chunks and yielded at the end.

`OpenAICompatibleLLM` (`core/llm/openai_compatible.py`) — Shared implementation using `AsyncOpenAI` client. Handles chunk parsing for reasoning, text, tool_call deltas, and accumulates `reasoning_details`. `DeepSeekLLM`, `OpenRouterLLM`, and `LocalLLM` are thin subclasses that only supply their default `base_url`. `LLMFactory.create_llm(provider, model_name, api_key, **kwargs)` dispatches by provider (`"deepseek"`, `"openrouter"`, or `"local"`). Extra `**kwargs` flow into every API call (used for `extra_body`, `temperature`, etc.).

### Logger

(`core/logger.py`) — Structured logging under the `agentic_learn.` namespace.

- `setup_logging(level, log_file)` — configure once at startup. Colored console output to **stderr**; optional file handler writes one JSON object per line.
- `get_logger(name)` — returns `logging.getLogger(f"agentic_learn.{name}")`. Sub-loggers: `agentic_learn.agent`, `agentic_learn.tools`, `agentic_learn.memory`.
- `AgentLoggerAdapter` — injects `agent_name` and `model` into every log record. Used by `BaseAgent` and `playground2`; Austere agents use `on_event` callback instead of logging. Tool/memory loggers use plain module-level loggers.
- `log_step(logger, step_name, **ctx)` — sync context manager logging start/end/duration of a step. Used by `ToolRegistry.execute()`.
- Log output goes to **stderr**, separate from streaming `print()` output. Use `2>debug.log` to capture logs alone.

### Tool system

`ToolRegistry` (`core/tools/base.py`) — Maps tool names to callables and stores their JSON schemas (OpenAI function-calling format). `execute(name, arguments)` JSON-decodes args and dispatches. `register(..., requires_approval=True)` marks a tool for runtime approval; `requires_approval(name)` exposes that policy to agents.

Built-in tools (each in its own file under `core/tools/`):

| Tool | File | Schema | Notes |
|---|---|---|---|
| `calculator` | `calculator.py` | `CALCULATOR_SCHEMA` | Safe math evaluation via AST allowlist with size/operation limits |
| `get_current_time` | `datetime_tool.py` | `CURRENT_TIME_SCHEMA` | UTC time with optional strftime format |
| `read_file` | `file_ops.py` | `READ_FILE_SCHEMA` | Filesystem read (commented out by default) |
| `write_file` | `file_ops.py` | `WRITE_FILE_SCHEMA` | Filesystem write with parent dir creation (commented out) |
| `run_python` | `python_exec.py` | `RUN_PYTHON_SCHEMA` | Subprocess-sandboxed Python with resource limits (CPU/memory/timeout), restricted builtins, and whitelisted module imports (including numpy, pandas) |
| `web_search` | `web_search.py` | `WEB_SEARCH_SCHEMA` | Tavily API (commented out by default) |
| `run_bash` | `bash_tool.py` | `RUN_BASH_SCHEMA` | Shell execution in isolated tmpdir with resource limits, network namespace isolation, and command blocklist (commented out) |

`create_default_registry()` in `core/tools/__init__.py` currently registers `calculator`, `get_current_time`, and `run_python`; other tools exist but are commented out. Enable them by uncommenting the `registry.register()` calls.

**`run_python`** (`core/tools/python_exec.py`) — Executes Python code in a subprocess with defense-in-depth:
- `multiprocessing.Process` with `"spawn"` context for process isolation
- Resource limits: 30s CPU, 1GB virtual memory
- Wall-clock timeout: 30s
- Restricted `__builtins__` (no `open`, `eval`, `exec`, `__import__` bypass, etc.)
- Whitelisted module imports via `_safe_import`; allows submodules of whitelisted top-level packages
- Whitelist includes `numpy`, `pandas` for data analysis
- OpenBLAS/OpenMP forced to single-thread to limit memory footprint
- Signal-aware exit reporting (distinguishes timeout, signal kill, exception)

**`run_bash`** (`core/tools/bash_tool.py`) — Executes shell commands with defense-in-depth:
- Runs in a unique `tempfile.mkdtemp` working directory (cleaned after)
- Resource limits: 60s CPU, 512MB virtual memory, 256 file descriptors
- Command/path guardrails: privilege escalation, system control, network backdoors/downloaders, unsafe absolute paths, wildcard deletion targets, and deletion of `.`/`..`/root are blocked. Deleting an explicit relative child path such as `rm -r build` is allowed so normal cleanup can proceed after user approval.
- Max timeout 120s, output truncated to 10K chars

### MCP tool system

`core/mcp/` provides an alternative to `ToolRegistry` for tool management. Instead of running tools in-process, MCP servers run as independent subprocesses communicating via JSON-RPC over stdin/stdout (MCP protocol).

**Architecture:**
```
Agent ──> MCPToolManager ──stdio──> safe_server       (calculate, get_current_time, web_search, text/json/date/hash helpers, run_python)
                           ──stdio──> filesystem_server  (read_file, write_file)
                           ──stdio──> bash_server        (run_bash)
```

**Key files:**

| File | Role |
|---|---|
| `core/mcp/client.py` | `MCPToolManager` — manages multiple MCP server connections via `AsyncExitStack`. `connect()` starts servers + discovers tools; `get_schemas(allowlist, exclude)` filters tools at the Agent layer; `execute()` is async (unlike `ToolRegistry.execute()` which was made async for interface compatibility). |
| `core/mcp/config.py` | Pluggable server config factory. `create_default_configs(servers, mode, workspace)` builds config lists; `build_manager(configs)` connects and returns a ready `MCPToolManager`. Safe server config forwards `TAVILY_API_KEY` when present; filesystem/bash configs mark write/command tools as approval-required. |
| `core/mcp/servers/safe_server.py` | Self-contained implementations of `calculate`, `get_current_time`, `web_search`, `text_count`, `regex_match`, `json_parse`, `date_math`, `hash_text`, and `run_python`. No dependency on `core/tools/`. `web_search` uses Tavily lazily and returns an error if `TAVILY_API_KEY` is missing; `calculate` uses an internal AST allowlist; `regex_match` runs with a timeout; `run_python` uses subprocess sandbox with whitelisted imports. |
| `core/mcp/servers/filesystem_server.py` | `read_file`, `write_file`. Two modes: `sandbox` (private temp root, relative paths only), `host` (workspace-bound via `--workspace`, uses `os.path.realpath` to prevent symlink escapes, resolves relative paths against workspace root). |
| `core/mcp/servers/bash_server.py` | `run_bash`. Two modes: `sandbox` (private temp CWD, restricted env, command/path guardrails), `host` (workspace as CWD, restricted env, command/path guardrails). Resource limits in both modes. Host mode allows explicit workspace-child cleanup such as `rm -r build` but blocks deletion of workspace root/current dir, parent traversal, wildcard deletion, and out-of-workspace paths. OS-level isolation still requires an external container/sandbox. |

All servers use `FastMCP(..., log_level="WARNING")` to suppress INFO-level MCP protocol logs (`Processing request of type ...`). The default `log_level="INFO"` causes noisy stderr output.

**MCPToolManager interface (compatible with ToolRegistry):**
- `get_schemas(allowlist=None, exclude=None)` — sync, returns OpenAI function-calling format. `allowlist`/`exclude` filter tool names at the Agent layer; MCP servers themselves are stateless and unaware of Agent phases.
- `execute(name, arguments)` — async, calls the tool via MCP. `arguments` is a JSON string (same interface as `ToolRegistry`).
- `requires_approval(name)` — sync, returns whether the tool config marked that tool as requiring user approval before execution.

**Pluggable configs:**
```python
from core.mcp import create_default_configs, build_manager

# Sandbox default: safe tools only
configs = create_default_configs()

# Host mode: filesystem + bash restricted to workspace
configs = create_default_configs(mode="host", workspace=["/home/user/projects"])

# Explicitly opt into all sandbox servers
configs = create_default_configs(servers=["safe", "filesystem", "bash"], mode="sandbox")

manager = await build_manager(configs)
```

MCP configs may carry `env` and `approval_required_tools`. The stdio client passes `env` to the child server process, so any required environment such as `TAVILY_API_KEY` must be forwarded explicitly by config rather than assumed to exist in the server.

**Tool filtering at the Agent layer:**
```python
# Plan phase: only safe/read tools
schemas = manager.get_schemas(allowlist=["calculate", "read_file", "get_current_time"])

# Execute phase: all connected tools
schemas = manager.get_schemas()

# Exclude dangerous tools
schemas = manager.get_schemas(exclude=["write_file", "run_bash"])
```

**Test note:** MCP tests live in `tests/test_mcp/run_mcp_tests.py` as a standalone script (not pytest). The MCP subprocess lifecycle conflicts with pytest-asyncio's event-loop management. Pytest is configured to skip `tests/test_mcp/` via `norecursedirs` in `pyproject.toml`.

### Test infrastructure

`tests/agent/conftest.py` — Shared fixtures:
- `tool_registry` — `ToolRegistry` with `echo` and `add` test tools
- `llm_config` — `{"provider": "deepseek", "model_name": "deepseek-chat", "api_key": "sk-test"}`
- `sample_tool_schemas` — schemas from the test registry

Unit tests: `tests/agent/test_base_agent.py` (init, messages, run loop with mocked LLM), `tests/agent/test_austere_react.py` (tool approval and denied-call control flow), `tests/tools/test_bash_tool.py`, `tests/tools/test_calculator.py`, `tests/mcp/test_config.py`, `tests/mcp/test_safe_server.py`, `tests/tui/` for approval UI/tool-result preview behavior, and `tests/v2/` for core_v2 M0/M1/M2 graph/runtime, policy/approval, artifact, audit, and MCP provider paths.

E2E tests (require API keys): `tests/llm/test_e2e_reasoning.py` (tests reasoning_details round-trip), `tests/agent/agent_playground.py` (preset scenarios).

### LangGraph learning (demo/)

`demo/` is a task-driven LangGraph learning workspace. Each task reimplements a hand-rolled agent pattern from `core/agent/` using LangGraph primitives (`StateGraph`, `ToolNode`, conditional edges, etc.).

**Workflow:** Read `TaskXX.md` → write `stu_XX_*.py` → compare against `tech_XX_*.py` reference.

| Task | File(s) | Concepts |
|---|---|---|
| Task01 | `stu_01_react_loop.py` / `tech_01_react_loop.py` | First `StateGraph`: State, nodes, edges, conditional edges, `compile()` / `invoke()` — mock ReAct loop without real LLM |
| Task02 | `stu_02_real_llm.py` / `tech_02_real_llm.py` | Real LLM via `ChatAnthropic`/`ChatOpenAI`, `@tool` decorator, `bind_tools()`, `ToolNode` — full ReAct agent |
| Task03 | `stu_03_plan_solve.py` | Multi-phase Plan-Solve: planner → executor → summarizer, three independent message channels, `make_tool_route` factory, counter-based transitions |
| Task04 | `Task04.md` | Reflection agent: generator → critic → improver loop with round-counter routing |

**Key takeaways:**
- `ChatAnthropic` + DeepSeek Anthropic-compatible endpoint preserves `thinking` blocks; `ChatOpenAI` drops `reasoning_content`/`reasoning_details` for thinking models
- Anthropic message format: `AIMessage.content` is a list of blocks (`thinking`, `text`, `tool_use`); OpenAI format: `content` is a plain string, tool calls in separate `.tool_calls`
- `ToolNode(messages_key=...)` binds tool execution to a specific state key for multi-channel graphs

Run demo files: `PYTHONPATH=. uv run python demo/<file>.py`.
