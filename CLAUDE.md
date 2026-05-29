# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Build / Test / Run

```bash
uv sync                                     # Install dependencies (uses .venv)
uv run pytest                               # Run all unit tests
uv run pytest -m integration                # Run only integration tests (requires API keys)
uv run pytest path/to/test.py               # Run a single test file
uv run pytest tests/v2                      # Run core_v2 M0-M5 regression tests
uv run pytest tests/tui/v2                  # v2 Rich-based TUI regression (display / events / approval / tool renderers)
uv run ruff check .                         # Lint (read-only)
uv run ruff check --fix .                   # Auto-fix lint issues
uv run ruff format .                        # Format code
PYTHONPATH=. python main.py                 # Launch v1 REPL (in-process ToolRegistry)
PYTHONPATH=. python main.py --mcp           # Launch v1 REPL (MCP safe tools only, sandbox mode)
PYTHONPATH=. python main.py --mcp --stream  # Launch v1 REPL with MCP + streaming
PYTHONPATH=. python main.py --provider local --stream  # Launch v1 REPL with local vLLM (no API key needed)
# MCP host mode with workspace:
PYTHONPATH=. python main.py --mcp --mcp-mode host --mcp-workspace /home/user/projects
# v2 ReAct REPL (M5 — graph runtime + typed events + run persistence):
# Recommended: use the `austere` CLI (MCP host mode, cwd workspace, deepseek-v4-pro by default)
austere
austere --resume                                                                 # resume latest saved run
austere --resume <RUN_ID>                                                        # resume a specific run
austere --no-mcp                                                                   # local tools only
austere --mcp-mode sandbox                                                         # MCP sandbox mode
austere --token-budget 16000 --compact-threshold 0.8                               # tune compact gate
austere --provider openrouter                                                      # switch provider
austere --docker-mcp                                                                # use Docker-hosted MCP servers for filesystem and bash
# Legacy entry (v2, same flags as before):
PYTHONPATH=. python main.py --v2
PYTHONPATH=. python main.py --v2 --resume <RUN_ID>                               # legacy resume entry
PYTHONPATH=. python main.py --v2 --mcp                                              # v2 ReAct + MCP sandbox
PYTHONPATH=. python main.py --v2 --token-budget 16000 --compact-threshold 0.8       # tune compact gate
# MCP standalone tests (not pytest — MCP subprocesses conflict with pytest-asyncio):
PYTHONPATH=. uv run python tests/test_mcp/run_mcp_tests.py
# v2 playgrounds:
PYTHONPATH=. uv run python tests/v2/react_playground.py
```

Lint/format via ruff (configured in pyproject.toml: E, F, I, B, UP rulesets, line-length=120).

## Environment

Required env vars (set in `.env` or shell):

| Variable | Purpose |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API key |
| `DEEPSEEK_BASE_URL` | Optional, defaults to `https://api.deepseek.com/v1` |
| `OPENROUTER_API_KEY` | OpenRouter API key |
| `OPENROUTER_BASE_URL` | Optional, defaults to `https://openrouter.ai/api/v1` |
| `TAVILY_API_KEY` | Tavily search API key (used by `web_search`; forwarded to the MCP safe server when present) |
| `MCP_AUTH_TOKEN` | Optional Bearer token for Docker MCP server authentication (set to match docker_manager's `.env`) |
| (none) | Local vLLM provider (`--provider local`) needs no API key; defaults to `http://192.168.192.124:8000/v1` |

## Architecture

This is an LLM agent framework with a pluggable model layer and a tool-calling loop.

### Agent types (v1 — learning baseline, not actively developed)

`BaseAgent` (`core/agent/base.py`), `AustereReAct`, `AusterePlanSolve`, `AustereReflection` — three hand-rolled ReAct/Plan-Solve/Reflection agents using `MemoryBuffer` + `LLMFactory` + `ToolRegistry|MCPToolManager` + `on_event` callback. They are intentionally minimal and kept as learning references; new work goes into core_v2.

Event types: `Thinking`, `Tool Call`, `Tool Result`, `Tool Denied`, `Content` (non-streaming), `TextDelta` / `ReasoningDelta` (streaming).

### core_v2 runtime prototype

`core_v2/` is the v2 runtime-first prototype. It coexists with v1 `core/agent/austere_*`. As of M5 it has its own REPL entry via the `austere` CLI (recommended) or `main.py --v2`, plus local run persistence and node-boundary resume; the default v1 REPL is ReAct-only.

M2-M5 currently includes:
- `runtime/`: `Run`, `RunState`, `Step`, `StepOutput`, `Usage`, `Event`, `EventKind`; `Run.events` stores run-level typed events for replay/persistence.
- `persistence/`: `RunSnapshot`, `SnapshotGraph`, `snapshot_run()`, `restore_run()`, `RunStore`, `FileRunStore`, schema-versioned JSON codec; default local snapshots live under `~/.austere/<run_id>/snapshot.json`.
- `context/`: `MemoryStore` (`ItemKind.SUMMARY`, `append_summary`, `latest_summary`, `items_after`), `ContextWindow`, `ContextBuilder`, `FullHistoryBuilder`, `AdaptiveHistoryBuilder`, `TokenCounter`, `TiktokenCounter`
- `artifacts/`: `Artifact`, `ArtifactRef`, `ArtifactStore`, `InMemoryArtifactStore`
- `llm/`: v2-owned `BaseLLM`, `LLMFactory`, OpenAI-compatible adapter, DeepSeek, OpenRouter, and local vLLM providers
- `tools/`: `ToolCall`, `ToolInvocation`, `ToolResult`, `ToolObservation`, `ToolApprovalResult`, `ToolExecutionOutcome`, `ToolAuditKind`, `ToolAuditEvent`, `ToolExecutor`, `ToolProvider`, `LocalToolProvider`, `MCPToolProvider`, `PolicySet`
- `tools/builtins/`: v2 local calculator, get_current_time, text/json/date/hash helper tools, and `build_local_provider()`
- `mcp/servers/`: v2 safe/filesystem/bash MCP server module entrypoints used by the v2 default config factory; filesystem includes `read_file`, `write_file`, `update_file`, `list_directory`, `grep`, and `file_info`; bash exposes `run_bash` with sandbox/host dual-mode and layered safety (command blocklist, path guardrails, resource limits, env filtering, rm target checks, output truncation)
- `orchestration/`: `Graph`, `Edge`, `ConditionalRoute`, `CompiledGraph`, `GraphEngine`, `Node`, `NodeContext`, `NodeResult` (含 `summary` 字段), `DispatchContextBuilder`, `PolicyContextBuilder`, `NullContextBuilder`
- `orchestration/nodes/`: `ContextGateNode`, `LLMNode`, `ToolNode`, `SummarizeNode`
- `agents/`: `build_react_graph()`, `build_plan_solve_graph()`, `build_reflection_graph()`
- v2 REPL integration (M5): `app/cli.py` (`austere` CLI entry point, recommended, supports `--resume [RUN_ID]`), `app/runtime_v2.py` (`AgentRuntimeV2` with `FileRunStore` autosave/load/list helpers), `app/runners_v2.py` (`run_react_v2`, `resume_react_v2`), `app/repl_v2.py` (independent REPL loop with `/runs`, `/save`, `/resume [id|latest]`), v2-own Rich-based TUI under `tui/v2/*` (no overlap with v1 `tui/*`), `main.py --v2` (legacy entry)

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
- `DispatchContextBuilder` dispatches to per-node `ContextBuilder` instances (`AdaptiveHistoryBuilder`, `PolicyContextBuilder`, `FullHistoryBuilder`) by `node_id`. Missing `node_id` with no `default` raises `KeyError` — silent empty-window fallback is gone. Tool nodes that legitimately have no context use `NullContextBuilder` explicitly.
- `AdaptiveHistoryBuilder` does pure projection: system prompt + latest `ItemKind.SUMMARY` + all message/tool-observation groups after the latest summary. No LLM calls, no implicit memory writes. In compact mode (`task_message` set), history is flattened to text via `_flatten_items()` instead of structured messages.
- `SummarizeNode` is an explicit graph node that calls LLM and returns `NodeResult.summary`; `GraphEngine._persist_result()` writes it as `ItemKind.SUMMARY`.
- ReAct compact triggers: entrance `ContextGateNode` checks token threshold (`TruncationReport.overflow_tokens > 0`) or `force_compact` before normal LLM calls. `TokenCounter` estimates messages plus exposed tool schemas.
- `LLMNode` is a pure LLM API node. It consumes `ContextWindow.messages/tools` and does not own `ToolExecutor`.
- Tool schemas are placed in `ContextWindow.tools` by context builder; `ToolNode` is the only built-in node that executes `RunState.pending_tool_calls`.
- Tool calls move between nodes through `RunState.pending_tool_calls`, not through ad hoc `state.data` keys.
- `ToolExecutor.execute()` is the single strategy entry point for policy, approval, provider invocation, and audit emission. `ToolNode` stays thin: it parses arguments, delegates to the executor, adapts tools-layer `ToolAuditEvent` to runtime `EventKind`, and honors `continue_batch` / `continue_graph`.
- Tool execution returns `ToolExecutionOutcome` with a `ToolResult`; agent memory stores `ToolObservation`; context projection converts observations to OpenAI tool messages.
- Full `Artifact` objects are stored in `Run.artifacts`; memory and context store/project `ArtifactRef` values and summaries only.
- v2 LLM lives in `core_v2/llm/`; v1 `core/llm/` remains for the learning baseline.
- v2 local default tools live in `core_v2/tools/builtins/` and are registered through `build_local_provider()`.
- v2 MCP lives in `core_v2/tools/providers/mcp.py` and does not import or wrap v1 `core.mcp.client.MCPToolManager`. The v2 config factory launches `core_v2.mcp.servers.*` modules by string path.
- `GraphEngine` records typed events and steps, appends runtime events to `Run.events`, and accepts an optional checkpoint callback. `RunState.current_node` always means the next node to execute: after a successful node it is updated to the routed next node, on graph completion it is `None`, and on failure it remains at the failed node for retry.
- **v2 REPL boundaries (M5)**: the `austere` CLI (recommended) and `main.py --v2` both route to `app/repl_v2.py`; both support `--resume [RUN_ID]`. v2 TUI is a self-contained Rich-based stack under `tui/v2/` and does NOT import any module from v1 `tui/*`. `tui/v2/events.py` dispatches `EventKind` to handlers via the `DisplayManager` singleton in `tui/v2/display.py` (one Rich `Live` swapped between `idle`, `thinking` spinner, and `streaming` markdown modes). Tool rendering uses an extensible registry in `tui/v2/tool_renderers.py` — adding a new tool's visual treatment is one `register(MyToolRenderer())` call and never touches `events.py`. `gate` lifecycle is silenced, `compact` lifecycle is bordered, `POLICY_DECIDED(allow)` is silenced, and `EventKind.CONTENT` is intentionally NOT rendered because v2 `LLMNode` emits it after `TEXT_DELTA` as a summary and rendering both produces duplicates. `THINKING_DELTA` content is hidden; `DisplayManager` shows a persistent Rich Spinner with elapsed seconds. Tool display uses user-facing left-rule blocks (`tool · name` microlabel + `▎` indented body) rather than boxed panels, and `left_ruled()` prefixes every rendered/wrapped line. File tool calls put path in the microlabel and do not print call parameters; read-only filesystem results are quiet on success. `write_file` approval renders full target content with language-aware Rich `Syntax`; `update_file` approval renders the full diff plus before/after snippets with syntax highlighting; `bash` approval renders only the full command, without chars/timeout metadata. After execution, write/update tools show only a success/error status line. `ToolExecutor` preserves call arguments on completed/denied events so result renderers can still show path summaries. `AgentRuntimeV2` owns one session-scoped `Run` for the whole REPL session, autosaves node-boundary snapshots through `FileRunStore`, and lists/saves/loads runs for `/runs`, `/save`, and `/resume [id|latest]`; `run_react_v2()` rebuilds `CompiledGraph` per turn so each turn gets fresh `AdaptiveHistoryBuilder` instances bound to current tool schemas. Resume replay prefers typed `Run.events` through `on_event_v2` and inserts user prompt blocks from memory; older snapshots can fall back to a memory transcript. `on_tool_approval_v2` in `tui/v2/approval.py` calls `display.hide()` itself, so the runner no longer needs to wrap the approval callback with a cursor pause/resume. `ROLE_PROMPT` is injected by the LLM context builder, not stored as a memory item.

- **v2 streaming markdown — incremental commit (critical bug fix)**: feeding the entire growing buffer into a single Rich `Live.update(Markdown(buffer))` causes overflow snapshots to be burned into terminal scrollback when content exceeds the terminal height — scrolling back shows duplicated mid-stream renders. `DisplayManager.feed_markdown()` instead finds the latest safe paragraph boundary (a blank line outside a fenced ` ``` ` code block) via `_find_last_safe_commit_pos()` and commits everything up to that point via `console.print(Markdown(...))` (Rich automatically places the print above the active Live region), leaving only the in-progress tail paragraph inside `Live`. On `hide()`, any non-empty tail is final-committed via the same path before `Live` teardown. This pattern is the only way to stream long markdown cleanly with Rich Live. `vertical_overflow="crop"` provides a backstop so the Live region never burns into scrollback even if the commit logic mis-fires.

- **v2 theme strategy (Atelier)**: `tui/v2/theme.py` is the single source of truth for color. The palette is a warm-pigment set (terracotta `accent`, slate-blue `tool`, warm body/muted). Main content (banner, markdown, tool action blocks) uses hex values for a consistent designed look. Interactive/status surfaces now reuse the prompt accent for approval borders/titles, select-menu markers, and bottom-toolbar labels/separators; toolbar values and hints stay white for readability. No style sets an explicit background — backgrounds always follow the terminal. `prompt_toolkit`'s built-in defaults `bottom-toolbar: reverse` and `completion-menu: bg:lightgray` are explicitly overridden in `tui/v2/prompt.py:PROMPT_STYLE` with `bg:default noreverse noinherit` to prevent unwanted color blocks.

Reference docs:
- `doc/v2_direction.md`
- `doc/v2_architecture.md`
- `doc/v2_current_structure.md`

### Application and TUI layer

`main.py` is intentionally thin: it parses CLI flags, configures logging, and routes to either `app.repl.repl()` (v1, default) or `app.repl_v2.repl_v2()` (when `--v2` is set). For v2, prefer the `austere` CLI (`app/cli.py`) which defaults to MCP host mode with the current directory as workspace.

| Path | Responsibility |
|---|---|
| `app/config.py` | Default models, role prompt, provider/env resolution |
| `app/runtime.py` | v1: Tool setup, MCP lifecycle, lazy agent construction |
| `app/repl.py` | v1: Main ReAct REPL loop |
| `app/commands.py` | v1: Slash command handling (`/messages`, `/clear`, etc.) |
| `app/runners.py` | v1: Adapter that calls ReAct `run()` / `run_stream()` |
| `app/state.py` | v1: Mutable REPL state (limits, stream flags) |
| `app/runtime_v2.py` | v2 (M5): `AgentRuntimeV2` — LLM/provider/executor/session `Run`/memory assembly + compact knobs + `FileRunStore` persistence helpers |
| `app/runners_v2.py` | v2 (M5): `run_react_v2()` / `resume_react_v2()` — per-turn graph build, checkpointed single-turn run, resume continuation |
| `app/repl_v2.py` | v2 (M5): Independent v2 ReAct REPL loop + slash commands including `/runs`, `/save`, `/resume` (uses `tui/v2/*` only) |
| `tui/style.py` | v1: prompt_toolkit style, command completer, bottom toolbar state |
| `tui/prompt.py` | v1: PromptSession creation and async input |
| `tui/markdown.py` | v1: Markdown-ish terminal rendering, tables, code blocks, streaming deltas (hand-rolled) |
| `tui/renderer.py` | v1: Banner, help, result, and memory rendering |
| `tui/events.py` | v1: `on_event_styled()`, tool approval, tool-result preview, planner clarification |
| `tui/activity.py` | v1: `ActivityCursor.wrap_event()` for v1 event tuples; `wrap_async_callback()` for approval callbacks |
| `tui/v2/__init__.py` | v2 TUI namespace — does not import any v1 `tui/` module |
| `tui/v2/theme.py` | v2: `PALETTE` + Rich `ATELIER_THEME` + `GLYPHS` — single source of truth for v2 colors & glyphs |
| `tui/v2/console.py` | v2: singleton Rich `Console` (`get_console` / `set_console` / `reset_console`) bound to `ATELIER_THEME` |
| `tui/v2/state.py` | v2: `UI_STATUS_V2` + `is_approval_auto_v2 / toggle_approval_auto_v2` — independent of v1 `tui/style.py` |
| `tui/v2/prompt.py` | v2: own `PromptSession` (`read_prompt_v2`) with above/below section-rule frame, plus `select_prompt_v2` for approval choices |
| `tui/v2/layout.py` | v2: layout primitives — `left_ruled`, `microlabel`, `section_rule`, `labeled_block`, `key_value_lines`, `status_line` |
| `tui/v2/display.py` | v2: `DisplayManager` singleton (one Rich `Live`, modes `idle/thinking/streaming`, incremental paragraph commit, code-block-aware) |
| `tui/v2/tool_renderers.py` | v2: extensible tool renderer registry — base `ToolRenderer`, built-in renderers and aliases, `register()` / `get_renderer()` |
| `tui/v2/events.py` | v2: `on_event_v2()`, `reset_event_stream_v2()` — typed Event dispatch into `DisplayManager` + tool renderer registry |
| `tui/v2/markdown_stream.py` | v2: `split_committable_markdown()` — code-block-aware paragraph boundary detection for incremental commit |
| `tui/v2/approval.py` | v2: `on_tool_approval_v2()` — Rich Panel approval UI driving `select_prompt_v2` |
| `tui/v2/renderer.py` | v2: static screens — `print_banner / print_help / print_messages / print_stats / print_tools / print_summary` |

Keep `core/` free of terminal UI concerns. New v1 agent logic belongs in `core/agent/`; new v1 REPL commands belong in `app/commands.py`; v2 runtime/graph changes belong in `core_v2/`; v2 REPL changes belong in `app/*_v2.py`; v2 rendering changes belong **only** under `tui/v2/` and must not import any v1 `tui/*` module. To add a new tool's TUI rendering, subclass `ToolRenderer` in `tui/v2/tool_renderers.py` and `register()` it — no other file changes needed.

### Unified REPL (v1)

The default v1 REPL is ReAct-only. CLI flags: `--provider`, `--model`, `--stream`, plus `--mcp`, `--mcp-mode sandbox|host`, `--mcp-workspace`.

Tool approval is manual by default for `run_bash` and `write_file` in MCP mode. Approve/deny/deny-with-feedback options; deny-with-feedback cancels remaining calls in the batch and lets the model re-plan. `Shift+Tab` toggles auto-approve-all.

### v2 ReAct REPL (M5)

The `austere` CLI (`app/cli.py`) is the recommended v2 entry point, launching an independent REPL on top of `core_v2`'s graph runtime, with rendering through `tui/v2/*` (Rich + prompt_toolkit, no shared code with v1). It currently only wires `build_react_graph()`. Defaults: `--provider deepseek --model deepseek-v4-pro`, MCP enabled, host mode, workspace = current directory. CLI flags: `--provider`, `--model`, `--no-mcp`, `--mcp-mode`, `--mcp-workspace`, `--docker-mcp`, `--resume [RUN_ID]`, plus v2-specific `--token-budget`, `--compact-threshold`, `--max-steps`, `--minimal-env`, `--env-allow`. `--docker-mcp` switches filesystem and bash tools to streamable-http transport connecting to Docker-hosted MCP servers (default: `http://127.0.0.1:8081/mcp` + `http://127.0.0.1:8082/mcp`); safe server (calculator, web_search, etc.) still runs locally via stdio. Set `MCP_AUTH_TOKEN` to match the Docker container's configured token when auth is enabled. `--stream` is always on (v2 `LLMNode` always streams). Slash commands: `/help /exit /quit /messages /clear /stats /compact /summary /approval /tools /runs /save /resume [id|latest]`. Tool approval uses `core_v2.tools.ToolApprovalResult`; default policy requires approval for `RUNS_CODE | WRITES_FS | DANGEROUS` risk levels, including filesystem writes such as `write_file` and `update_file`. `Shift+Tab` and `/approval` both toggle auto-approve via `tui/v2/state.py:UI_STATUS_V2` (independent of v1's `tui/style.py:UI_STATUS`). Exit prints the current run id and an English resume hint: `You can resume this run with: austere --resume <run_id>`.

`main.py --v2` is the legacy entry point with the same flags as before.

### Playgrounds

Agent playgrounds: `tests/agent/*_playground.py` (v1) and `tests/v2/react_playground.py` (v2). LLM playgrounds: `tests/llm/*_playground.py`. All require `PYTHONPATH=. python <file>`.

### Memory (v1)

`MemoryBuffer` (`core/memory/buffer.py`) — tiktoken-based token counting (`cl100k_base`). Prunes oldest non-system messages when tokens exceed 90% of `max_tokens`.

### LLM layer

`core/llm/` and `core_v2/llm/` expose the same model API shape. `BaseLLM` defines `generate(messages, tools)` (non-streaming) and `generate_stream(messages, tools)` (streaming SSE). `StreamChunk.delta_type` is `"text"`, `"reasoning"`, `"tool_call"`, or `"done"`. DeepSeek uses `reasoning_content`, OpenAI/GPT uses `reasoning`. Tool call deltas arrive fragmented by `tool_index`. `LLMFactory.create_llm(provider, model_name, api_key, **kwargs)` dispatches by provider (`"deepseek"`, `"openrouter"`, `"local"`). Extra `**kwargs` flow into every API call. v2 runtime imports from `core_v2.llm`; v1 keeps using `core.llm`.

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

### MCP tool system (v2)

`core_v2/tools/providers/mcp.py` implements `MCPToolProvider` directly against the MCP SDK. It does not import or wrap v1 `MCPToolManager`. Supports both stdio (default) and streamable-http transports via `MCPServerConfig.transport`. `core_v2/tools/providers/mcp_config.py` starts `core_v2.mcp.servers.safe_server`, `filesystem_server`, and `bash_server` by module path for local use, plus `create_docker_mcp_server_configs()` for Docker-hosted HTTP servers with optional Bearer token auth (`MCP_AUTH_TOKEN`). The v2 filesystem server exposes `read_file`, `write_file`, `update_file`, `list_directory`, `grep`, and `file_info`; `update_file(path, old_text, new_text, expected_replacements=1, ...)` performs exact replacement, refuses mismatched counts without writing, and returns a unified diff. The v2 bash server exposes `run_bash` with sandbox/host dual-mode: sandbox runs in an isolated temp dir with tight CPU/memory/IO limits and no absolute paths; host runs in the workspace directory with HOME/TMPDIR remapped to the workspace, generous limits, a command blocklist, and workspace path guardrails. Both modes apply layered safety — network isolation (sandbox: `unshare --net`, fails to start if `unshare` is missing instead of silently downgrading), process group containment, expanded sensitive env var filtering (substring + DSN patterns), safe device path whitelist, `rm` target checks (no wildcards, no workspace root deletion), path traversal prevention including `..`, tilde, and `$...` shell expansion, indirect-execution / decode-channel blocklist (`xargs`, `base64 -d`, `xxd -r`, `bash -c`, `sh -c`, `python -c`, `perl -e`, `node -e`, `eval`, …), 50K char output truncation, and default 30s timeout (max 120s sandbox / 600s host). Approval and risk policy stay in v2 `PolicySet` / `ToolExecutor`; the server modules remain stateless tool processes. See `doc/v2_architecture.md §7 "Sandbox 威胁模型与硬化路线"` for what this blocklist does **not** close (the long-term direction is mount/pid namespace isolation).

### Test infrastructure

`tests/agent/conftest.py` — shared fixtures (`tool_registry`, `llm_config`, `sample_tool_schemas`). Unit tests under `tests/agent/`, `tests/tools/`, `tests/mcp/`, `tests/tui/`, `tests/v2/`. v2 TUI tests live under `tests/tui/v2/` (separate `conftest.py` installs a recording Rich `Console` via `set_console()` and resets `DisplayManager` between tests): `test_display.py` covers `DisplayManager` state transitions and the incremental paragraph-commit safety boundary, `test_events.py` covers `EventKind` dispatch, `test_approval.py` covers the approval flow, `test_layout.py` covers wrapped left-rule rendering, `test_prompt.py` covers prompt_toolkit styles, `test_renderer.py` covers static renderer output, and `test_tool_renderers.py` covers the registry and built-in renderers. M5 persistence/resume coverage lives in `tests/v2/test_m5_persistence.py`, `tests/v2/test_cli_v2.py`, and `tests/v2/test_repl_v2_commands.py`. E2E tests: `tests/llm/test_e2e_reasoning.py`, `tests/agent/agent_playground.py` (require API keys).

### LangGraph learning (demo/)

Task-driven learning workspace reimplementing hand-rolled agent patterns with LangGraph primitives. Workflow: Read `TaskXX.md` → write `stu_XX_*.py` → compare `tech_XX_*.py`. Run: `PYTHONPATH=. uv run python demo/<file>.py`.
