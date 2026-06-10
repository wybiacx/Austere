# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Austere is a standalone runtime-first LLM agent framework and CLI REPL. See `AGENTS.md` for the full coding-agent guide and `doc/architecture.md` for the architecture overview.

## Common Commands

```bash
uv sync                              # install / refresh deps
uv run pytest                        # full test suite
uv run pytest tests/tui              # only TUI tests
uv run pytest tests/test_m1_graph.py # single file
uv run pytest -k app_views           # by keyword
uv run python tests/react_playground.py # interactive ReAct playground
uv run ruff check .
uv run ruff format .

uv run python -m austere                                # default: deepseek + plannable ReAct + first-party host tools
uv run python -m austere --resume [RUN_ID|latest]       # load a run; executable runs resume from node boundary
uv run python -m austere --tool-mode sandbox            # built-in tools in sandbox mode
uv run python -m austere --mcp-config config/mcp.servers.json  # add external MCP servers
uv run python -m austere --provider openrouter
uv run python -m austere --provider local --model Qwen3.6-27B
uv run python -m austere --minimal-env --env-allow PATH,VIRTUAL_ENV
```

The `integration` pytest marker is registered for tests that call the real DeepSeek API (requires `DEEPSEEK_API_KEY`).

The CLI loads `.env` from the current working directory before resolving
provider configuration, with `.env` values overriding existing system
environment variables. When running Austere from a separate target workspace
without activating the repo venv, use `uv run --project /path/to/Austere austere`
so uv uses Austere's environment while the target workspace stays as `cwd`.
Provider reasoning can be tuned through env vars resolved in
`austere.app.config.resolve_config`: `DEEPSEEK_THINKING_TYPE=enabled|disabled`,
`DEEPSEEK_REASONING_EFFORT=high|max` (with `low`/`medium` mapped to `high` and
`xhigh` mapped to `max`), and
`OPENROUTER_REASONING_EFFORT=none|minimal|low|medium|high|xhigh`. Invalid values
are ignored and fall back to provider defaults.

## Architecture: Three Layers

The repo is intentionally layered. Crossing these boundaries is the most common source of regressions.

- **`austere/core/`** — pure reusable runtime. No CLI or terminal code.
  - `runtime/`: `Run`, `RunState`, `Step`, typed `Event`/`EventKind`
  - `orchestration/`: `Graph` (pure topology), `CompiledGraph`, `GraphEngine`, `Node` and concrete nodes (`ContextGateNode`, `LLMNode`, `LLMStructNode`, `ToolNode`, `SummarizeNode`, `HumanNode`, `PlanDraftNode`, `PlanToolNode`, `PlanClarifyNode`, `PlanReviewNode`)
  - `context/`: `MemoryStore`, `AdaptiveHistoryBuilder` (projection only — no summarization)
  - `llm/`: OpenAI-compatible adapter with DeepSeek/OpenRouter/local providers, `LLMFactory`
  - `tools/`: schema/call/result/observation types, `PolicySet`, `ToolExecutor`, local + MCP providers
  - `mcp/servers/`: `safe_server`, `filesystem_server`, `bash_server`, `shell_server` (stdio)
  - `persistence/`: snapshot codec, `SQLiteRunStore`, `FileRunStore`, `SavedRunRecord`, persistence errors
  - `agents/`: ReAct and plannable ReAct graph builders
- **`austere/api/`** — public Python SDK boundary. Exposes `austere.ask`, `austere.Client`, structured result types, and SDK-specific errors. External embedding examples should prefer this layer instead of direct `AgentRuntimeV2` / runner / frontend assembly.
- **`austere/app/`** — CLI, REPL, runtime assembly, graph runners. Only this layer wires providers, executors, run store, and frontends together. App code depends on `austere.app.frontend.Frontend` (a Protocol), never on `austere.tui.*` directly — the **only** place `from austere.tui` appears in `austere/app/` is `cli.py`, which constructs the concrete `TerminalFrontend`. `NullFrontend` is the default for headless/SDK use. Slash-command screens cross the boundary as typed view models from `austere.app.views` (`MessagesView`, `StatsView`, `ToolsView`, `RunsView`, `SummaryView`, `ReplayView`), built in `repl.py` from runtime/memory and consumed by the frontend without further reach-back.
- **`austere/tui/`** — Rich + prompt_toolkit implementation of `Frontend` (`TerminalFrontend`), plus the streaming `DisplayManager`, tool approval panel, plan clarification/review panels, tool renderers, and static screens. Event-driven: renders typed `EventKind` payloads and `austere.app.views` dataclasses, never reaches into `runtime.*` / `memory.items()` / `executor.provider` / `list_saved_runs` / `list_saved_run_records`.

Ordinary CLI input follows ReAct. `@planner <task>` and `/plan <task>` enter
the planner subgraph in the plannable ReAct graph, may ask the frontend for
necessary clarification, then ask the frontend to review the generated Markdown
plan, and only route into normal ReAct after approval. `austere.core.agents`
exports both `build_react_graph` and `build_plannable_react_graph`.

Plannable ReAct topology:
```text
plan_draft -> [plan_tools | plan_clarify | plan_review]
plan_tools -> plan_draft
plan_clarify -> plan_draft
plan_review -> [gate | plan_draft | stop]
gate -> [llm | compact],  llm -> [tools | human],  tools/compact/human -> gate
```

Current ReAct does not complete after a normal final LLM response. It routes
to `HumanNode`, records a graph pause, and waits for the next ordinary user
message before continuing.

## Load-Bearing Invariants

These are contracts, not preferences. Breaking them silently corrupts resume or audit:

- **`ToolExecutor.execute()` is the single tool entry point.** All policy, approval, provider invocation, and audit events flow through it. Don't bypass it from nodes or the app layer.
- **`Frontend` Protocol is the only app→tui contract.** App-layer files (`runners.py`, `repl.py`, `runtime.py`) must not import `austere.tui.*`. Only `cli.py` constructs `TerminalFrontend`. Headless callers pass `NullFrontend()` (or omit — it's the default for `run_react_v2`/`run_plan_v2`/`resume_react_v2` where applicable).
- **Public SDK stays under `austere/api/`.** Keep the top-level `austere` re-exports stable. SDK modules may use `austere.app.factory` and runners, but should not leak CLI/TUI concepts or require embedders to construct `AgentRuntimeV2`, `Frontend`, or `PolicySet` manually for common use.
- **Plan clarification/review are separate from tool approval.** `Frontend.request_plan_clarification()` returns `PlanClarificationResult`; `NullFrontend` defers so headless runs pause at clarification. `Frontend.request_plan_review()` returns `PlanReviewResult`; `NullFrontend` cancels so headless runs never execute an unreviewed plan. TUI clarification/review maps empty input/Esc/Ctrl-C to `defer` (pause for later resume) without toggling `PolicySet.auto_approve` or reuse tool approval semantics.
- **TUI renderers consume view models, not runtime objects.** `austere/tui/renderer.py` may not read `runtime.*`, `memory.items()`, `executor.provider`, `list_saved_runs`, or `list_saved_run_records`. Slash commands build a typed view model in `repl.py` (via `austere.app.views.build_*_view`) and pass it through `frontend.print_*`. `tests/test_app_views.py::test_tui_renderer_does_not_reach_into_runtime_or_memory_objects` greps the renderer source for forbidden tokens and fails if any reach-back returns.
- **User stop stays UI-neutral.** `Frontend.wait_for_stop_signal()` returns `StopSignal`; `repl.py` races it against the active runner and records `InterruptStateKey.USER_STOP_REQUESTED` / `InterruptStateKey.CANCEL_REASON` in `RunState.data` before canceling the graph task. `LLMNode` and `ToolNode` read only `austere.core.runtime.interrupts`; never thread TUI key names or terminal details into core/app runtime code.
- **Approval mode is a `PolicySet` field, not UI state.** `ToolExecutor._approve()` uses `policy.should_auto_approve(invocation)`, backed by `PolicySet.approval_mode` (`manual`, `fs_auto`, `auto`; `auto_approve` is compatibility sugar). Frontends cycle that same shared `PolicySet`. Never reintroduce a UI-side global for this.
- **`RunState.current_node` is the node-boundary resume contract.** Before a node runs it points to that node; after successful routing it points to the next; on graph pause it points to the paused node; on graph completion it's `None`; on failure it stays at the failed node.
- **ReAct waiting-human pause is not completion.** A normal final LLM response routes to `HumanNode`, which sets `awaiting_human` and returns `NodeResult(pause=True)`. Snapshots show `done=False` and `current_node="human"`; `/runs` reports this as `waiting`. `/resume` continues executable incomplete runs, but waiting runs need the next ordinary user message. `AgentRuntimeV2.begin_turn()` then marks `human_input_ready` and resumes through `human -> gate`. Bare `/resume` first continues the current loaded run when `runtime.can_resume()` is true; otherwise it shows a frontend selection of resumable saved runs for the current workspace.
- **Saved-run metadata drives listing and latest selection.** Snapshots/records store graph metadata for `cwd`, full workspaces, and tool mode. `load_latest_run()` prefers the newest saved run whose recorded workspaces intersect the current workspaces, then falls back to global latest with a REPL warning. `/runs` uses `SavedRunRecord` from `RunStore.list_records()` so corrupted snapshots/records are reported without blocking the list; bare `/resume` saved-run selection uses `RunStore.list_resumable_records(workspace_keys, limit=...)` so SQLite can query indexed metadata without loading every run; direct `load()` still raises `SnapshotDecodeError` / `SnapshotVersionError`. SQLite is the default run store and serves records from indexed metadata; `FileRunStore` remains the explicit JSON snapshot backend.
- **Plan internals do not enter ReAct context.** Planner request/drafts/clarification answers/feedback/tool observations use `plan_internal=True`; `ReactPlanFilterContextBuilder` removes them from gate/llm/compact context. Approval emits a user-shaped message with `react_context=True` / `plan_approved=True` so the executor sees the approved plan and not the review history.
- **`RunState.pending_tool_calls` is the LLM→tool-node contract.** If a turn is interrupted after the LLM emits tool calls but before observations are recorded, `AgentRuntimeV2.begin_turn()` must synthesize denied `ToolObservation`s before accepting a redirecting user prompt — otherwise the OpenAI-shaped chat history becomes invalid.
- **Tool invocation journal is the tool crash-recovery contract.** `ToolNode` records planned calls before execution and `ToolExecutor.execute()` records policy, approval, started, and terminal states. SQLite stores journal rows in `runs.sqlite3`; `FileRunStore` stores an append-only `tool_invocations.jsonl` sidecar. Recovery may restore missing terminal observations or mark started calls `unknown_after_crash`, but must not blindly retry an unknown side-effecting call.
- **Message metadata belongs in memory metadata.** `NodeResult.message_metadata` maps result message indexes to metadata that `GraphEngine` merges into `MemoryStore`. Keep provider-shaped message dicts provider-shaped; do not add wrapper objects or embed metadata into message payloads.
- **Snapshots never serialize callables.** No `CompiledGraph`, node callable, LLM/provider/executor instance, or approval callback. The app layer reassembles the graph on resume.
- **Step-scoped events live on `Step.events`.** Keep top-level snapshot events graph-level only; restore logic must remain backwards-compatible with older full event lists.
- **`AdaptiveHistoryBuilder` only projects context.** LLM-backed summarization belongs in `SummarizeNode`.
- **`Graph` stays pure topology.** Runtime config belongs in `CompiledGraph` or the app assembly layer.

## Tools / MCP Notes

- First-party tools are always built in-process (no MCP subprocess) and composed via `CompositeToolProvider`: safe tools (`calculator`, `get_current_time`, `text_count`, `regex_match`, `json_parse`, `date_math`, `hash_text`, `web_search`), filesystem tools, and the execution tool (`bash`/`shell`). `--mcp-config` adds external MCP servers alongside them. `web_search` is `NETWORK` risk and requires approval under the default policy.
- Planner mode wraps the runtime provider in a read-only view: only `SAFE` and `READS_FS` tools are listed/invoked, and all allowed planner calls still pass through the same `PolicySet`. Never let planner mode write files, run code, perform network calls, or bypass policy because a tool exists in the base provider.
- `--tool-mode` (default `host`) selects host vs sandbox for the first-party filesystem and execution tools; safe tools are always available. The bash/shell MCP servers under `austere.core.mcp.servers.*` are now thin adapters that delegate to the same first-party modules.
- Filesystem read tools are `read_file`, `find_files`, `list_directory`, `grep`, `file_info`, and `preview_update_file`; write tools are `write_file` and `update_file`. `preview_update_file` and `update_file` share the same exact `old_text` edit validation (the count must equal `expected_replacements`), reject overlapping matches, and on a 0-match miss return a recovery `Hint:` (closest existing line / CRLF mismatch) to help the model self-correct. `preview_update_file` returns the diff without writing; `update_file` writes atomically (temp file + `os.replace`, preserving mode).
- First-party tool module paths: safe tools under `austere.core.tools.safe_tools.*`, filesystem under `austere.core.tools.filesystem.*`, execution under `austere.core.tools.execution.*`; the matching MCP adapters live under `austere.core.mcp.servers.*`.
- The POSIX execution tool is named **`bash`**. The Windows execution tool is named **`shell`**. The TUI keeps a `run_bash` renderer alongside `bash` for compatibility with the older/local name, and has a dedicated `shell` renderer for Windows commands.
- Execution tools support `run_in_background`: when true, the command starts and returns a task id immediately instead of blocking for the timeout. Companion tools `bash_output`/`shell_output` (`READS_FS`) read incremental output and report status; `bash_kill`/`shell_kill` (`RUNS_CODE`) stop a task. Background tasks live in a module-level registry with a stable log dir cleaned up at process exit (`atexit`) or on kill. Use this for dev servers, watchers, and other long-running processes instead of the `cmd & > log` workaround. Background processes run without the `RLIMIT_CPU` cap (it would wrongly kill CPU-heavy long runners) and with `PYTHONUNBUFFERED=1` forced so logs appear promptly; non-Python programs that block-buffer stdout to a non-tty may still need `stdbuf -oL`.
- Bash sandbox mode requires Linux `unshare --net`; on macOS or environments without it, use `--tool-mode host` (the execution tool intentionally fails to start rather than running without isolation).
- `shell_server` is Windows-only and supports host mode only; it intentionally exits for sandbox mode because it does not provide OS-level isolation.
- Bash/shell subprocesses close stdin, capture stdout/stderr through runtime temp files, and use bounded cleanup after timeouts; do not reintroduce direct PIPE+`communicate()` output handling or unbounded `wait()` calls in timeout paths. A foreground timeout now returns the partial output captured so far (with a `[timed out after Ns; ...]` tail), not just an error. Synchronous tool execution is offloaded via `asyncio.to_thread` in `LocalToolProvider.invoke`, so a blocking command never freezes the event loop (the user stop signal stays responsive); keep blocking tools synchronous and let the provider thread them. For processes that should outlive the call, prefer `run_in_background` over `cmd & > log`.
- The bash/shell blocklist is tiered. `_HARD_RED_LINE` (irreversible disk/boot damage, privilege escalation, fork bombs, mount/chroot, system-config overwrite) is refused unconditionally — match by **command name** when an `.exe`/path/quote variant could dodge a pattern (e.g. `cipher`). `_GUARDED` (networking, downloads, permission/service tweaks, indirect-execution channels) is refused by default but relaxed by `--trust` (CLI `--trust` → runtime `tool_trust` → execution toolset). `--trust` is **not** a security boundary: once it allows inline interpreters the workspace path guardrail is best-effort (under `--trust` it also stops rejecting shell/env-var expansion — `$(...)`/`$VAR` on POSIX, `%VAR%`/`$env:` on Windows — so ordinary shell usage works, but it still rejects literal `$`-free out-of-workspace paths while runtime-constructed paths slip through), and host mode has no OS isolation — so real safety under trust is per-command human approval; sandbox mode still bounds the blast radius (`unshare --net` + isolated tmpdir) and stays strict on expansion. CLI `--trust` applies to the first-party execution tool; external `--mcp-config` servers carry their own per-server `--trust` in their args. The TUI `TRUST` toolbar marker is derived from `AgentRuntimeV2.execution_trust_active()` (resolved trust plus any trusted execution server args), not the raw CLI flag.
- The bash/shell workspace path guard is role-aware static analysis, not a complete shell parser or filesystem sandbox. It distinguishes command-position executables, ordinary arguments, redirect targets, fd redirects, and non-path tokens. Command-position executables may be workspace launchers such as `.venv/bin/python` / `node_modules/.bin/*` even when they symlink to system interpreters, and host mode also permits literal absolute executables in command position. Ordinary file arguments, redirect targets, remove targets, and literal out-of-workspace absolute paths still stay workspace-checked. HTTP(S) URLs, fd redirects, and safe platform devices are not local file paths; `file://` URLs are local file access.
- Default policy requires human approval for `WRITES_FS`, `RUNS_CODE`, `NETWORK`, and `DANGEROUS` tools. Approval UI shows reviewable content for `write_file`, `update_file`, `bash`/`run_bash`, and `shell`.
- **Approval preview channel.** When a call needs approval, `ToolExecutor` attaches a read-only `ToolPreview` (`austere.core.tools.preview`) via the provider's optional `preview(name, args)` hook before invoking the frontend. It is best-effort (a failed/missing preview falls back gracefully), approval-only, and never serialized into snapshots. `update_file`/`write_file` previews (`FilesystemToolset.preview_update`/`preview_write`) reuse the tool's own argument validation and diff logic, so the previewed match count / line numbers / diff can never disagree with what execution does. The TUI renders the preview as a line-numbered, GitHub-style review diff (single line-number gutter; removed lines on a dark-red background, added lines on a dark-green background, text in its original color) grounded in the real file; `update_file` results also surface the diff in the timeline so auto-approved edits still leave a record. Without a preview (e.g. external MCP write tools) the renderer falls back to an argument-level diff labeled "no file context".

## Persistence

`SQLiteRunStore` is the default persistence backend and writes `~/.austere/runs.sqlite3`. It stores run metadata, state, memory items, artifacts, steps, events, and tool invocation journal rows in separate tables; autosave checkpoints use `IncrementalRunStore.save_checkpoint()` to append new runtime rows while updating state and indexed run metadata. `FileRunStore` remains available via `--run-store file` and writes JSON snapshots under `~/.austere/<run_id>/snapshot.json`; its tool invocation journal is the sidecar `~/.austere/<run_id>/tool_invocations.jsonl`. SQLite and file backends are independent; there is no automatic JSON-to-SQLite migration path.

Resume is node-boundary based (see invariants above). ReAct waiting-human pauses and active plan clarification/review pauses are persisted as incomplete waiting runs, not completed runs; canceled plans must not auto-resume into review. `SavedRunRecord` is the lightweight list projection for `/runs`, bare `/resume` saved-run selection, `/delete-run <run_id>`, `/prune-runs --done`, and workspace-aware latest selection; use it instead of restoring every snapshot/run for list screens.

The tool invocation journal records `planned`, policy decision, approval required/approved/denied, `started`, terminal result, cancel, and `unknown_after_crash`. On load, `STARTED` calls are marked unknown and surfaced to the user instead of retried; terminal journal results missing from memory are restored as `ToolObservation`s; recovered denials preserve `continue_batch` / `continue_graph`. This improves audit and recovery clarity, but external side effects still cannot be guaranteed exactly-once.

## Verification Policy

Run `uv run pytest` for any core/app/TUI change. Add `uv run ruff check .` for import, packaging, or style changes. Smaller focused runs are fine during iteration, but always finish with the full suite when touching package layout, persistence, tool policy, or TUI event dispatch. On Windows, symlink-specific filesystem tests may skip when Developer Mode or elevated privileges are unavailable; treat other Windows failures as real regressions unless the test requires an unavailable platform capability.
