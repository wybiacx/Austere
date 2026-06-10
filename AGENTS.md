# AGENTS.md

This file gives coding-agent guidance for the standalone Austere repository.

## Build / Test / Run

```bash
uv sync
uv run pytest
uv run pytest tests
uv run pytest tests/tui
uv run ruff check .
uv run ruff format .

uv run python -m austere
uv run python -m austere --resume
uv run python -m austere --resume <RUN_ID>
uv run python -m austere --tool-mode sandbox
uv run python -m austere --mcp-config config/mcp.servers.json
uv run python -m austere --provider openrouter
uv run python -m austere --provider local --model Qwen3.6-27B
uv run python -m austere --token-budget 16000 --compact-threshold 0.8
uv run python -m austere --minimal-env --env-allow PATH,VIRTUAL_ENV
uv run python -m austere --trust   # relax the bash/shell blocklist to the hard red line only
```

After package installation or a refreshed editable install, the console script `austere` maps to `austere.app.cli:main`; `uv run austere --help` should print the same CLI help.

## Environment

| Variable | Purpose |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek provider API key |
| `DEEPSEEK_BASE_URL` | Optional DeepSeek-compatible base URL |
| `DEEPSEEK_THINKING_TYPE` | Optional DeepSeek thinking type, `enabled` or `disabled`; defaults to `enabled`; `disabled` omits reasoning effort |
| `DEEPSEEK_REASONING_EFFORT` | Optional DeepSeek reasoning effort; defaults to `high`; supports `high`/`max`, with `low`/`medium` mapped to `high` and `xhigh` mapped to `max` |
| `OPENROUTER_API_KEY` | OpenRouter provider API key |
| `OPENROUTER_BASE_URL` | Optional OpenRouter-compatible base URL |
| `OPENROUTER_REASONING_EFFORT` | Optional OpenRouter reasoning effort; defaults to `medium`; supports `none`, `minimal`, `low`, `medium`, `high`, or `xhigh` |
| `LOCAL_BASE_URL` | Optional local OpenAI-compatible base URL, defaults to `http://127.0.0.1:8000/v1` |
| `TAVILY_API_KEY` | Optional key for the MCP `web_search` tool |
| `MCP_FS_TOKEN` | Optional bearer token for HTTP filesystem MCP configs |
| `MCP_BASH_TOKEN` | Optional bearer token for HTTP bash/shell MCP config examples |
| `AUSTERE_PYTHON` | Optional Python command/path for JSON stdio MCP configs |

The CLI parser leaves `--model` unset by default and resolves provider-specific
defaults via `austere.app.config.DEFAULT_MODELS`: DeepSeek uses `deepseek-v4-pro`,
OpenRouter uses `openai/gpt-5.4-mini`, and local uses `Qwen3.6-27B`.
Provider reasoning overrides are resolved in `austere.app.config.resolve_config`.
Invalid reasoning env values are ignored and fall back to provider defaults. For DeepSeek, the app default is thinking `enabled` with reasoning effort `high`; thinking `disabled` sends no reasoning effort. For OpenRouter, the app default reasoning effort is `medium`.

At CLI startup, Austere loads `.env` from the current working directory with
override enabled, so `.env` values take precedence over already-set system
environment variables. This matters when launching from a target workspace via
`uv run --project /path/to/Austere austere`: the target workspace remains the
current working directory, and its `.env` is the one loaded.

## Package Layout

```text
austere/core/         # runtime, graph orchestration, context, LLM (adapter/router/recording), tools, MCP, persistence
austere/api/          # public Python SDK (ask, Client, result types, errors)
austere/app/          # CLI, REPL loop, runtime assembly, graph runners
austere/app/factory   # headless runtime factory used by SDK / embedding
austere/app/frontend  # Frontend Protocol (EventSink/PromptIO/RunSelectionUI/ApprovalUI/…) + NullFrontend
austere/app/views     # Typed view models for slash-command screens (MessagesView, StatsView, ...)
austere/tui/          # TerminalFrontend (Rich/prompt_toolkit), display, renderers
config/               # MCP config examples
doc/                  # architecture and design notes
tests/                # core/app regression tests
tests/tui/            # TUI regression tests
```

## Architecture Boundaries

- Runtime, graph, context, tools, LLM, MCP, artifacts, and persistence code belongs under `austere/core/`.
- Public Python SDK code belongs under `austere/api/`; keep top-level `austere` exports stable and prefer `austere.ask` / `austere.Client` for external embedding examples.
- CLI parsing, REPL commands, runtime assembly, and graph runners belong under `austere/app/`.
- Headless runtime assembly shared by SDK / embedding belongs in `austere/app/factory.py`, not in TUI or public SDK modules.
- Terminal rendering, approval panel, prompt input, static screens, and tool renderers belong under `austere/tui/`.
- MCP local server module paths use `austere.core.mcp.servers.*`.
- Provider/tool policy belongs in `austere/core/tools/`; TUI code should render typed runtime events instead of importing provider internals.
- `ToolExecutor.execute()` is the single entry point for policy, approval, provider invocation, and audit events.
- **App layer depends on `austere.app.frontend.Frontend` (a Protocol), not on `austere.tui.*` directly.** The only file in `austere/app/` allowed to `from austere.tui import …` is `cli.py`, which instantiates `TerminalFrontend`. `run_react_v2` / `run_plan_v2` / `resume_react_v2` default their `frontend` parameter to `NULL_FRONTEND` or an `EventSink` default so headless / SDK callers work with zero UI coupling. A subprocess-isolated test (`tests/test_runners_headless.py`) asserts this invariant. `Frontend` composes sub-Protocols: `EventSink`, `PromptIO`, `RunSelectionUI`, `ApprovalUI`, `PlanClarificationUI`, `PlanReviewUI`, `Screens`, `StatusBar`.
- **Plan clarification/review are frontend protocols, not tool approval shortcuts.** `Frontend.request_plan_clarification()` returns `PlanClarificationResult`; `NullFrontend` returns `defer` so headless runs pause at clarification. `Frontend.request_plan_review()` returns `PlanReviewResult`; `NullFrontend` returns `cancel` so headless runs never execute an unreviewed plan, and the TUI clarification/review prompts map empty input/Esc/Ctrl-C to `defer` without toggling `PolicySet.auto_approve`. Do not reuse tool approval callbacks for clarifying or approving plans.
- **Slash-command screens cross the boundary as typed view models.** `Screens.print_messages` / `print_stats` / `print_tools` / `print_runs` / `print_summary` / `print_run_replay` take dataclasses from `austere.app.views` (`MessagesView`, `StatsView`, `ToolsView`, `RunsView`, `SummaryView`, `ReplayView`). Slash-command handlers in `repl.py` call `build_*_view(runtime|memory)` and pass the result through. `austere/tui/renderer.py` must not import or call `runtime.*` / `memory.items()` / `executor.provider` / `list_saved_runs` / `list_saved_run_records` — `tests/test_app_views.py` greps the renderer source to enforce this.
- **User stop is a frontend signal, not a TUI dependency.** `Frontend.wait_for_stop_signal()` returns `StopSignal`; `repl.py` races it with the active runner, writes `InterruptStateKey.USER_STOP_REQUESTED` / `InterruptStateKey.CANCEL_REASON` into `RunState.data`, and cancels the graph task. Core nodes may read `austere.core.runtime.interrupts`, but app/runtime/orchestration code must not import TUI constants or key names.
- **Approval mode is a `PolicySet.approval_mode` field**, not a UI global. `ToolExecutor._approve` uses `policy.should_auto_approve(invocation)`; frontends cycle `manual` / `fs_auto` / `auto` against the same `PolicySet` instance the executor holds. `auto_approve` remains compatibility sugar for `approval_mode == auto`.
- `RunState.current_node` is a persistence/resume contract: it means the next node to execute, the node that paused, or `None` when complete.
- `RunState.pending_tool_calls` is the LLM-to-tool-node contract. If a turn stops after tool calls are emitted but before tool results are recorded, `AgentRuntimeV2.begin_turn()` must synthesize denied `ToolObservation`s before accepting a redirecting user prompt.
- Tool invocation journal is the tool-node crash-recovery contract. `ToolNode` records planned calls before execution and `ToolExecutor.execute()` records policy, approval, started, and terminal states. SQLite stores this in `tool_invocations` / `tool_invocation_events`; `FileRunStore` uses `tool_invocations.jsonl` beside `snapshot.json`. On load, started calls become `unknown_after_crash`, completed terminal results missing from memory are restored as tool observations, and recovered denied calls must preserve `continue_batch` / `continue_graph` semantics.
- Saved-run listing should use `RunStore.list_records()` / `SavedRunRecord`, not eager full restore. Bare `/resume` saved-run selection should use `RunStore.list_resumable_records(workspace_keys, limit=...)` so SQLite can query indexed metadata instead of loading every run. SQLite is the default run store and should serve `/runs` from indexed metadata; `FileRunStore` remains the explicit JSON snapshot backend. `/runs` displays recent records, including `corrupted` snapshots/records; `list()` skips corrupted snapshots, while direct `load()` surfaces `SnapshotDecodeError` / `SnapshotVersionError`.
- `NodeResult.message_metadata` is the lightweight way for a node to attach metadata to its own `messages` by index; `GraphEngine` merges that into `MemoryStore` metadata. Do not wrap messages in a parallel message abstraction or put memory metadata inside provider-shaped message dicts.
- Plan-mode internals must stay marked as memory metadata (`plan_internal=True`) and filtered out of the ReAct context. The approved plan is reintroduced via a user message with `react_context=True` / `plan_approved=True`.
- `AdaptiveHistoryBuilder` only projects context. LLM-backed summarization belongs in `SummarizeNode`.
- `Graph` should stay pure topology. Runtime configuration belongs in `CompiledGraph` or app assembly.

## Current Graphs

```text
ReAct:             gate -> [llm|compact], llm -> [tools|human], tools/compact/human -> gate
Plannable ReAct:  plan_draft -> [plan_tools|plan_clarify|plan_review],
                  plan_tools/plan_clarify -> plan_draft,
                  plan_review -> [gate|plan_draft|stop], then normal ReAct
```

Ordinary CLI input follows the ReAct path. `@planner <task>` and
`/plan <task>` call `AgentRuntimeV2.begin_plan_turn()`, start at `plan_draft`,
may pause for frontend clarification, and require frontend review before
execution.
`austere.core.agents` exposes both `build_react_graph` and
`build_plannable_react_graph`.

## Prompt & Instructions

`austere.core.prompts` stores static prompt catalog, profiles, and the assembler
that renders profile layers into OpenAI-compatible messages. Three profiles exist:
`react`, `compact`, and `planner`, each composed of ordered `PromptLayer`s.

`austere.core.instructions` normalizes runtime environment and project context
into `PromptLayer`s via `InstructionSource` / `InstructionBundle`. Default sources
include: current working directory, workspaces, OS/Python version, date, tool mode,
external MCP status, and the contents of `CLAUDE.md` / `AGENTS.md` from the
workspace roots. Shell environment strategy is only injected when bash/shell tools
are actually enabled. Environment variable values and API keys are never injected
into prompts.

`AgentRuntimeV2` resolves the `InstructionBundle` before building context builders.
ReAct `gate` / `llm` receive instructions via `AdaptiveHistoryBuilder(instruction_layers=...)`;
planner's `PlanDraftContextBuilder` receives the same layers separately since it
strips prior ReAct system messages. Compact context does not inject project instructions
— after summarization the next turn re-injects the current static instructions.

## LLM Layer

### ModelRouter

Nodes acquire their LLM through a `ModelRouter` rather than holding a direct
`BaseLLM` reference:

```python
class ModelRouter(Protocol):
    async def acquire(self, node_id: str, purpose: str) -> BaseLLM: ...
```

`SingleModelRouter` always returns the same LLM, preserving the single-model
behavior. `node_id` and `purpose` (e.g. `"react"`, `"compact"`, `"planner"`)
are reserved for future multi-model routing (compact on a cheap model, planner
on a JSON-mode-strong model, main ReAct on a high-capability model).

`BaseLLM` now exposes a `capabilities: ModelCapabilities` property covering
`tool_calling`, `json_mode`, `reasoning`, `vision`, `stream_usage`, and
`context_window`. Nodes and graph builders should consult capabilities rather
than hard-coding provider-specific assumptions.

### Raw Record/Replay

`austere.core.llm.recording.OpenAICompatibleRecordingLLM` wraps an
`OpenAICompatibleLLM` and intercepts at the raw SDK `model_dump()` boundary:

- **record** mode saves raw `chat.completion` responses or streaming chunks to a
  JSON fixture while forwarding them to the real provider.
- **replay** mode consumes a fixture without accessing the real API, feeding raw
  dicts through the same parser functions (`parse_chat_completion_response`,
  `parse_chat_completion_stream_chunk`, `finish_chat_completion_stream`).

This is test infrastructure, not a user-facing feature. Fixtures store request
summaries (roles, counts, tool names, kwarg keys, JSON mode flag) and raw provider
output; they never store API keys, base URLs, user messages, system prompts, tool
results, or tool schemas. Strict replay validates `provider` / `model` / `method` /
`request_hash` per entry and errors on mismatch or exhaustion.

CLI: `--llm-record <NAME>` / `--llm-replay <NAME>` / `--llm-fixture-dir <DIR>` /
`--llm-record-overwrite`. Detailed format and testing patterns in
`doc/llm_record_replay.md`.

## SDK API

External embedding should prefer `austere.ask` / `austere.Client` over direct
`AgentRuntimeV2` / runner / frontend assembly:

```python
import austere

# One-shot
result = await austere.ask("analyze this project", workspace="./my-project")
print(result.answer, result.status, result.tool_calls)

# Multi-turn
async with austere.Client(workspace="./my-project", provider="deepseek") as client:
    first = await client.ask("analyze the structure")
    second = await client.ask("now check test coverage")
    print(first.run_id == second.run_id)  # True — same underlying run
```

`austere.api.types` defines frozen dataclasses: `AskResult`, `SDKMessage`,
`SDKToolCall`, `SDKArtifact`, `SDKUsage`. `austere.api.errors` defines
`AustereAPIError` → `AustereConfigurationError` / `AustereExecutionError`.
The SDK layer uses `austere.app.factory.build_headless_runtime()` for assembly
and must not leak CLI/TUI concepts.

## Persistence

`SQLiteRunStore` is the default persistence backend and writes
`~/.austere/runs.sqlite3`; `FileRunStore` remains available via
`--run-store file` and writes JSON snapshots under
`~/.austere/<run_id>/snapshot.json`. SQLite stores run metadata, state, memory
items, artifacts, steps, events, and tool invocation journal rows in separate
tables. `FileRunStore` stores the same journal as an append-only sidecar at
`~/.austere/<run_id>/tool_invocations.jsonl`. Autosave checkpoints use
`IncrementalRunStore.save_checkpoint()` so new runtime rows are appended while
state and indexed run metadata are updated. SQLite and file backends are
independent; there is no automatic JSON-to-SQLite migration path.

Snapshots/records include graph metadata for the current `cwd`, the full
workspace list, and the effective tool mode. `AgentRuntimeV2.load_latest_run()`
first looks for the newest saved run whose recorded workspaces intersect the
current workspaces; if no workspace match exists, it falls back to the global
latest run and records that fallback for the REPL warning.

`SavedRunRecord` is the lightweight projection for `/runs`, latest selection,
bare `/resume` saved-run selection, `/delete-run <run_id>`, and
`/prune-runs --done`. Records include status
(`done`, `waiting`, `incomplete`, or `corrupted`), current node, summary,
primary workspace, all workspaces, snapshot path, and any decode/version error.

Resume is node-boundary based:

- before node execution, `current_node` points to the node about to run
- after successful routing, `current_node` points to the next node
- after graph pause, `current_node` points to the paused node
- after graph completion, `current_node` is `None`
- after node failure, `current_node` remains at the failed node

For ReAct, a normal final LLM response routes to `HumanNode`, which marks
`awaiting_human` and returns `NodeResult(pause=True)`. This is a waiting state,
not graph completion: snapshots show `done=False` and `current_node="human"`.
`/resume` continues executable incomplete runs, but waiting runs need the next
ordinary user message; `AgentRuntimeV2.begin_turn()` marks `human_input_ready`
and resumes through `human -> gate`. Bare `/resume` first continues the current
loaded run when `runtime.can_resume()` is true; otherwise it shows a frontend
selection of resumable saved runs for the current workspace.

For plan mode, planner JSON decisions either enter `current_node="plan_clarify"`
for frontend clarification or store a Markdown draft and enter
`current_node="plan_review"`. Clarification answers, reject feedback, and chat
feedback are stored as plan-internal memory and route back to `plan_draft`;
approve stores `state.data["plan"]["approved_plan"]` and resumes through
`gate`. A normal new user prompt cancels an active plan as "redirected by
ordinary user input". Frontend defer pauses at the current clarification/review
node; frontend cancel marks the plan canceled and stops the graph. Headless
`NullFrontend` defers clarification and cancels review.

Do not serialize graph callables, LLM instances, providers, or approval callbacks into snapshots.

Step-scoped events are stored on `Step.events`. Top-level snapshot events should stay graph-level only, with restore logic remaining backwards-compatible with older full event lists.

Tool invocation journal records `planned`, policy decision, approval required/approved/denied, `started`, terminal result, cancel, and `unknown_after_crash`. Recovery must never blindly retry a `STARTED` call after a crash; it marks the call unknown and emits a warning event. If a terminal result reached the journal but not memory, load recovery appends the missing `ToolObservation` and clears only matching pending calls from the current unfinished batch.

## Tools / MCP Notes

- Built-in safe tools expose calculator, current time, text count, regex, JSON parse, date math, text hashing, and optional web search.
- Planning tools are a read-only view of the runtime provider. The planner may see/invoke only `SAFE` and `READS_FS` tools, and those calls still pass through the original `PolicySet`; writes, code execution, network, and dangerous tools must be denied in plan mode even if present in the base provider.
- Austere defaults to built-in first-party `safe`, `filesystem`, and `bash` tools on POSIX, or `safe`, `filesystem`, and `shell` on Windows. MCP is enabled only when an explicit config is supplied.
- Filesystem read tools are `read_file`, `find_files`, `list_directory`, `grep`, `file_info`, and `preview_update_file`; write tools are `write_file` and `update_file`. `preview_update_file` and `update_file` accept the same `edits` shape (each with exact `old_text`, `new_text`, and optional `expected_replacements`), validate all edits against the original file, reject overlapping matches, and return a recovery `Hint:` (closest line / CRLF) on a 0-match miss. `preview_update_file` returns the diff without writing; `update_file` writes atomically (temp file + rename, preserving mode).
- Mutating tools may expose a read-only `preview(name, args)` hook returning a `ToolPreview` (`austere.core.tools.preview`). `ToolExecutor` attaches it to the invocation before the approval prompt (best effort, approval-only, never persisted). The filesystem provider implements it for `update_file`/`write_file` by reusing the tool's own validation + diff, so the preview cannot disagree with execution; the TUI renders it as a line-numbered, GitHub-style review diff grounded in the real file. Keep previews read-only and side-effect free.
- User MCP config JSON supports `stdio` and `streamable-http`, bearer auth, env placeholders, server default risk, and per-tool risk overrides.
- MCP bash tool name is `bash`; MCP Windows shell tool name is `shell`; TUI also has a `run_bash` renderer for compatibility with older/local tool names.
- Bash sandbox mode requires Linux `unshare --net`. If `unshare` is missing, the bash server exits instead of silently running without network isolation.
- The bash/shell command blocklist is tiered. A hard red line (irreversible disk/boot/backup damage, privilege escalation, fork bombs, mount/chroot, system-config overwrite) is always refused — red-line commands are matched by normalized command name so `.exe`/`.com`/full-path/quoted variants cannot dodge a pattern. A guarded tier (networking, downloads, permission/service tweaks, indirect-execution channels) is refused by default but relaxed by `--trust`. `--trust` is **not** a security boundary: inline interpreters make the path guardrail best-effort and host mode has no OS isolation, so safety then relies on per-command approval; use sandbox mode for untrusted work. The TUI `trust` / `non-trust` marker is derived from the resolved built-in execution config plus external MCP execution server args, not the raw flag alone.
- The bash/shell workspace path guard is role-aware static analysis, not a full shell sandbox. Command-position executables may be workspace launchers such as `.venv/bin/python` / `node_modules/.bin/*` even when they symlink to system interpreters, and host mode also permits literal absolute executables in command position. Ordinary file arguments, redirect targets, remove targets, and literal out-of-workspace absolute paths still stay workspace-checked. HTTP(S) URLs, fd redirects, and safe platform devices are not treated as local file paths; `file://` URLs are treated as local file access.
- Bash/shell subprocesses run with `stdin` closed, stdout/stderr captured via
  runtime temp files, and bounded timeout cleanup. Timeout handling must not
  block forever while waiting for process shutdown; shell-wrapper timeouts clean
  the process group/process tree and return the partial output captured so far.
  Synchronous tools run off the event loop via `asyncio.to_thread` in
  `LocalToolProvider.invoke`, so a blocking command never freezes the loop and
  the user stop signal stays responsive — keep blocking tools synchronous and
  let the provider thread them.
- Execution tools support `run_in_background`: the command starts and returns a
  task id immediately instead of blocking. `bash_output`/`shell_output`
  (`READS_FS`) read incremental output and report status; `bash_kill`/
  `shell_kill` (`RUNS_CODE`) stop a task. Tasks live in a module-level registry
  with a stable log dir cleaned at process exit (`atexit`) or on a confirmed
  kill (a still-terminating task is kept so it can be retried/inspected/reaped).
  Background processes drop the CPU-time rlimit (it would wrongly kill CPU-heavy
  long runners) and force `PYTHONUNBUFFERED=1`. Prefer this over the
  `cmd & > log` workaround for dev servers and watchers.
- Windows test runs may skip symlink-specific filesystem coverage when Developer
  Mode/elevated privileges are unavailable. Keep platform behavior tests
  explicit: skip only tests that require real platform capabilities, and use
  mocks for cross-platform logic.

## Verification Policy

For core/app/TUI changes, run:

```bash
uv run pytest
```

For import, packaging, or style changes, also run:

```bash
uv run ruff check .
```

For focused work, the smallest useful checks are acceptable during iteration, but finish with the full test suite when changing package layout, persistence, tool policy, or TUI event dispatch.
