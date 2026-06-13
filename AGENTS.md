# AGENTS.md

Coding-agent guidance for the standalone Austere repository. Keep this file compact:
it is injected into agent context. Details live in `doc/agent_reference.md`,
`doc/v2_architecture.md`, and `doc/llm_record_replay.md`.

## Build / Test / Run

```bash
uv sync
uv run pytest
uv run pytest tests
uv run pytest tests/tui
uv run ruff check .
uv run ruff format .
uv run python scripts/build_wheel.py
uv run python scripts/build_wheel.py --out-dir build/wheel-check
uv run python scripts/check_platform_wheel.py dist
uv run python scripts/clean_build.py --dry-run --include-dist
uv run python scripts/clean_build.py --include-dist

uv run python -m austere
uv run python -m austere --resume [RUN_ID]
uv run python -m austere --tool-mode sandbox
uv run python -m austere --mcp-config config/mcp.servers.json
uv run python -m austere --provider openrouter
uv run python -m austere --provider local --model Qwen3.6-27B
uv run python -m austere --minimal-env --env-allow PATH,VIRTUAL_ENV
uv run python -m austere --trust
```

After installation, `uv run austere --help` should match `uv run python -m austere --help`.
Release builds should use `scripts/build_wheel.py` and publish only platform
wheels. Keep default MCP stdio server modules as `.py` because they are started
with `python -m austere.core.mcp.servers.*`; imported implementation modules may
be compiled extensions. Release metadata uses `PACKAGE_README.md`; keep full
architecture and environment details out of wheel metadata.

## Environment

- Provider keys: `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`, optional
  `TAVILY_API_KEY`.
- Provider/base config: `DEEPSEEK_BASE_URL`, `OPENROUTER_BASE_URL`,
  `LOCAL_BASE_URL`, `AUSTERE_PYTHON`.
- Reasoning config: `DEEPSEEK_THINKING_TYPE`,
  `DEEPSEEK_REASONING_EFFORT`, `OPENROUTER_REASONING_EFFORT`.
- MCP bearer tokens: `MCP_FS_TOKEN`, `MCP_BASH_TOKEN`.
- At CLI startup, `.env` is loaded from the current working directory with
  override enabled. When checking API keys, report only set/unset; never print
  the value or length.
- Default models are resolved in `austere.app.config.DEFAULT_MODELS`.

## Package Layout

```text
austere/core/         # runtime, graph, context, LLM, tools, MCP, persistence
austere/api/          # public Python SDK
austere/app/          # CLI, REPL, runtime assembly, graph runners
austere/app/factory   # headless runtime factory
austere/app/frontend  # Frontend protocol + NullFrontend
austere/app/views     # typed slash-command view models
austere/tui/          # terminal frontend and renderers
config/               # MCP config examples
doc/                  # architecture and design notes
tests/                # core/app regression tests
tests/tui/            # TUI regression tests
```

## Architecture Rules

- Runtime, graph, context, tools, LLM, MCP, artifacts, and persistence belong
  under `austere/core/`.
- Public SDK code belongs under `austere/api/`; prefer `austere.ask` and
  `austere.Client` in external embedding examples.
- CLI parsing, REPL commands, runtime assembly, and graph runners belong under
  `austere/app/`.
- Headless runtime assembly shared by SDK/embedding belongs in
  `austere/app/factory.py`.
- Terminal rendering, approval panels, prompt input, static screens, and tool
  renderers belong under `austere/tui/`.
- App code depends on `austere.app.frontend.Frontend`, not `austere.tui.*`.
  The only `austere/app/` file allowed to import TUI is `cli.py`.
- Slash-command screens cross the app/TUI boundary as dataclasses from
  `austere.app.views`. `austere/tui/renderer.py` must not import or call
  runtime/provider/store internals.
- User stop is a frontend signal. App/runtime/orchestration code must not
  import TUI constants or key names.
- Plan clarification/review are frontend protocols, not tool approval shortcuts.
  Do not use tool approval callbacks to clarify or approve plans.
- Approval mode lives on `PolicySet.approval_mode`; frontends mutate the same
  `PolicySet` instance that `ToolExecutor` uses.
- `ToolExecutor.execute()` is the single entry point for policy, approval,
  provider invocation, and audit events.
- Provider/tool policy belongs in `austere/core/tools/`; TUI renders typed
  runtime events instead of importing provider internals.
- `Graph` should stay pure topology. Runtime configuration belongs in
  `CompiledGraph` or app assembly.
- `AdaptiveHistoryBuilder` only projects context. LLM-backed summarization
  belongs in `SummarizeNode`.

## Runtime Contracts

- ReAct graph: `gate -> [llm|compact]`, `llm -> [tools|human]`,
  `tools/compact/human -> gate`.
- Plannable ReAct starts at `plan_draft`, may route through plan tools,
  clarification, review, stop, then normal ReAct.
- `RunState.current_node` is a persistence/resume contract: next node to run,
  paused node, failed node, or `None` when complete.
- `RunState.pending_tool_calls` is the LLM-to-tool-node contract. If a turn
  stops after tool calls are emitted but before observations are recorded,
  `AgentRuntimeV2.begin_turn()` must synthesize denied observations before
  accepting a redirecting user prompt.
- `NodeResult.message_metadata` attaches metadata to messages by index.
  Do not create a parallel message abstraction or put memory metadata inside
  provider-shaped message dicts.
- Plan-mode internals must use memory metadata `plan_internal=True` and stay
  out of ReAct context. Reintroduce approved plans through a user message with
  `react_context=True` and `plan_approved=True`.
- SQLite is the default run store; use `RunStore.list_records()` /
  `SavedRunRecord` for listings, and `list_resumable_records()` for bare
  `/resume` selection.
- SQLite root `~/.austere/runs.sqlite3` is an index only. Real run data belongs
  under `~/.austere/runs/<run_id>/run.sqlite3` plus content-addressed object
  files; do not store memory, steps, events, artifacts, or tool results in the
  root index database.
- SQLite node-boundary autosave updates the current resume projection only; it
  does not create rollback checkpoint rows. SQLite step inputs keep
  token/truncation metadata but omit historical input messages and tool schemas.
- Streaming `text_delta` / `thinking_delta` events are live UI events and must
  not be persisted. Replay should use memory, tool journal rows, and durable
  events instead of token-by-token stream events.
- Rollback checkpoints (`turn_start`, `manual_save`, `rollback_result`, plus
  file-backed `node_boundary` autosave checkpoints) are separate from the
  node-boundary resume contract. `/rollback` restores checkpoint snapshots and
  only exactly reverts first-party filesystem `write_file` / `update_file`
  workspace mutations.
- Tool invocation journal is the crash-recovery contract. Never blindly retry a
  started call after a crash; recover it as unknown and restore terminal results
  that reached the journal but not memory.
- Do not serialize graph callables, LLM instances, providers, or approval
  callbacks into snapshots.

## Tools / MCP

- Built-in tools default to safe, filesystem, and bash/shell depending on
  platform. MCP is enabled only when an explicit config is supplied.
- Planning tools may only expose read-only/safe capabilities. Writes, code
  execution, network, and dangerous tools must be denied in plan mode.
- Filesystem writes are `write_file` and `update_file`; `preview_update_file`
  must remain read-only and use the same validation path as execution.
  Successful first-party filesystem writes must record rollback mutation data
  through `ToolExecutor.execute()`'s active tool execution context.
- Tool previews must be side-effect free and best-effort.
- Bash/shell sandbox mode requires Linux `unshare --net`; if unavailable, fail
  rather than silently running without network isolation.
- `--trust` relaxes the guarded command blocklist but is not a security boundary.
- Bash/shell workspace path guard is static analysis, not a full shell sandbox.
- Prefer background execution support (`run_in_background`,
  `bash_output`/`shell_output`, `bash_kill`/`shell_kill`) for dev servers and
  watchers instead of shell backgrounding.

## Verification Policy

- For core/app/TUI changes, run `uv run pytest`.
- For import, packaging, or style changes, also run `uv run ruff check .`.
- Focused checks are fine during iteration, but finish with the full suite when
  changing package layout, persistence, tool policy, or TUI event dispatch.
