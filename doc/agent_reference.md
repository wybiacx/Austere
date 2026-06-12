# Agent Reference

This document holds detailed background that was previously embedded in
`AGENTS.md`. Keep `AGENTS.md` focused on rules that must always be present in
agent context; keep explanatory or rarely needed detail here.

## Environment Details

The CLI parser leaves `--model` unset by default and resolves provider-specific
defaults via `austere.app.config.DEFAULT_MODELS`: DeepSeek uses
`deepseek-v4-pro`, OpenRouter uses `openai/gpt-5.4-mini`, and local uses
`Qwen3.6-27B`.

Provider reasoning overrides are resolved in `austere.app.config.resolve_config`.
Invalid reasoning env values are ignored and fall back to provider defaults. For
DeepSeek, the app default is thinking `enabled` with reasoning effort `high`;
thinking `disabled` sends no reasoning effort. For OpenRouter, the app default
reasoning effort is `medium`.

At CLI startup, Austere loads `.env` from the current working directory with
override enabled, so `.env` values take precedence over already-set system
environment variables. This matters when launching from a target workspace via
`uv run --project /path/to/Austere austere`: the target workspace remains the
current working directory, and its `.env` is the one loaded.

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
execution. `austere.core.agents` exposes both `build_react_graph` and
`build_plannable_react_graph`.

## Prompt And Instructions

`austere.core.prompts` stores the static prompt catalog, profiles, and assembler
that renders profile layers into OpenAI-compatible messages. Three profiles
exist: `react`, `compact`, and `planner`, each composed of ordered
`PromptLayer`s.

`austere.core.instructions` normalizes runtime environment and project context
into `PromptLayer`s via `InstructionSource` / `InstructionBundle`. Default
sources include the current workspace, workspace roots, OS/Python version,
date, tool mode, external MCP status, and the contents of `AGENTS.md` from the
workspace roots. Shell environment strategy is only injected when
bash/shell tools are enabled. Environment variable values and API keys are
never injected into prompts.

`AgentRuntimeV2` resolves the `InstructionBundle` before building context
builders. ReAct `gate` / `llm` receive instructions via
`AdaptiveHistoryBuilder(instruction_layers=...)`; planner's
`PlanDraftContextBuilder` receives the same layers separately because it strips
prior ReAct system messages. Compact context does not inject project
instructions; after summarization the next turn re-injects the current static
instructions.

## LLM Layer

Nodes acquire their LLM through a `ModelRouter` rather than holding a direct
`BaseLLM` reference:

```python
class ModelRouter(Protocol):
    async def acquire(self, node_id: str, purpose: str) -> BaseLLM: ...
```

`SingleModelRouter` always returns the same LLM, preserving single-model
behavior. `node_id` and `purpose` values such as `react`, `compact`, and
`planner` are reserved for future multi-model routing.

`BaseLLM` exposes a `capabilities: ModelCapabilities` property covering
`tool_calling`, `json_mode`, `reasoning`, `vision`, `stream_usage`, and
`context_window`. Nodes and graph builders should consult capabilities rather
than hard-coding provider-specific assumptions.

For raw record/replay details, see `doc/llm_record_replay.md`.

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
    print(first.run_id == second.run_id)  # True: same underlying run
```

`austere.api.types` defines frozen dataclasses: `AskResult`, `SDKMessage`,
`SDKToolCall`, `SDKArtifact`, and `SDKUsage`. `austere.api.errors` defines
`AustereAPIError`, `AustereConfigurationError`, and `AustereExecutionError`.
The SDK layer uses `austere.app.factory.build_headless_runtime()` for assembly
and must not leak CLI/TUI concepts.

## Build And Release

Release artifacts are Cython platform wheels. The supported local build path is:

```bash
uv run python scripts/build_wheel.py
```

The build helper cleans stale build outputs, runs `uv build --wheel --out-dir
dist`, then validates the result with `scripts/check_platform_wheel.py`.
Temporary builds can use `--out-dir build/wheel-check`. Raw `uv build --wheel`
is still valid, but follow it with:

```bash
uv run python scripts/check_platform_wheel.py dist
```

`scripts/clean_build.py` removes `build/`, `*.egg-info`, and editable Cython
extensions under `austere/**/*.so` or `austere/**/*.pyd`. It only removes
`dist/` when passed `--include-dist`.

Packaging intentionally keeps only thin Python entry modules. Top-level
`austere.__init__`, `austere.__main__`, and the default MCP stdio server modules
remain `.py`; other package `__init__` files and implementation modules are
compiled. The MCP server modules are launched by default config via
`python -m austere.core.mcp.servers.safe_server` and siblings; Cython extension
modules can be imported, but should not be the direct `python -m` target for
those default stdio entry points.

Remote CI should build only wheels and should reuse
`scripts/check_platform_wheel.py` as the artifact gate. The checked-in
`.github/workflows/build-wheels.yml` is a GitHub Actions/cibuildwheel example;
Gitea or another CI may need a different release-upload step.

## Persistence Details

`SQLiteRunStore` is the default persistence backend and writes
`~/.austere/runs.sqlite3`. `FileRunStore` remains available via
`--run-store file` and writes JSON snapshots under
`~/.austere/<run_id>/snapshot.json`. SQLite stores run metadata, state, memory
items, artifacts, steps, events, rollback checkpoints, workspace mutations, and
tool invocation journal rows in separate tables. `FileRunStore` stores the same
journal as an append-only sidecar at
`~/.austere/<run_id>/tool_invocations.jsonl`, rollback checkpoints under
`~/.austere/<run_id>/checkpoints/`, and workspace mutations in
`~/.austere/<run_id>/workspace_mutations.jsonl`.

Autosave checkpoints use `IncrementalRunStore.save_checkpoint()` so new runtime
rows are appended while state and indexed run metadata are updated. For SQLite,
node-boundary autosave updates only the current resume projection; it does not
create rollback checkpoint rows. SQLite step inputs are persisted in lightweight
form: token/truncation metadata is kept, while historical input messages and
tool schemas are omitted. SQLite rollback checkpoints are stored as lightweight
metadata rows plus reference tables: checkpoint metadata, encoded run state, and
ordered references to content-addressed checkpoint memory, artifact, and step
entities. Reusing the same logical item/artifact/step ID with different content
creates a different checkpoint entity, so older checkpoints keep their original
snapshot semantics. Checkpoint events are stored in checkpoint-scoped event rows
because runtime events do not have stable IDs. Loading a SQLite checkpoint
reconstructs the `RunSnapshot` from these normalized checkpoint tables instead
of reading a copied full-run snapshot. File-backed checkpoints remain full JSON
checkpoint files. SQLite and file backends are independent; there is no automatic
JSON-to-SQLite migration path. Obsolete SQLite schemas are rejected with an
instruction to remove the old run store or use a fresh `--run-store-path`.

Snapshots/records include graph metadata for the current `cwd`, the full
workspace list, and the effective tool mode. `AgentRuntimeV2.load_latest_run()`
first looks for the newest saved run whose recorded workspaces intersect the
current workspaces; if no workspace match exists, it falls back to the global
latest run and records that fallback for the REPL warning.

`SavedRunRecord` is the lightweight projection for `/runs`, latest selection,
bare `/resume` saved-run selection, `/delete-run <run_id>`, and
`/prune-runs --done`. Records include status (`done`, `waiting`, `incomplete`,
or `corrupted`), current node, summary, primary workspace, all workspaces,
snapshot path, and decode/version errors.

Rollback uses a separate checkpoint stream from node-boundary resume. Runtime
creates `turn_start` checkpoints before ordinary and planner user input,
`manual_save` checkpoints on explicit save, and `rollback_result` checkpoints
after a successful rollback. SQLite node-boundary autosave is a resume
projection update only; file-backed autosave may still persist full JSON
node-boundary checkpoint files. `/checkpoints` lists user-visible conversation
rollback points (`turn_start`) for the current run. `/rollback` loads the
selected checkpoint snapshot
(reconstructed from SQLite checkpoint references when using SQLite) and can
either keep workspace files unchanged or replay reversible workspace mutations
in reverse order.

SQLite file size follows normal SQLite high-water behavior: deleting or pruning
rows does not necessarily shrink `runs.sqlite3`. Use `SQLiteRunStore.compact()`
or `vacuum()` after cleanup when disk space must be returned to the filesystem.

Only first-party filesystem `write_file` and `update_file` currently record
exactly reversible workspace mutations: path, operation kind, before/after
hashes, previous bytes, and file mode. Rollback detects file conflicts by
comparing current content to the recorded post-change hash and refuses to apply
unless the user supplies `--force`. Tool journal records after the checkpoint
are scanned for `RUNS_CODE`, `NETWORK`, `DANGEROUS`, or non-first-party
filesystem writes and reported as unknown external side effects. Successful
rollback prunes future rollback checkpoints and mutations from the reverted
timeline.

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
ordinary user message. `AgentRuntimeV2.begin_turn()` marks `human_input_ready`
and resumes through `human -> gate`. Bare `/resume` first continues the current
loaded run when `runtime.can_resume()` is true; otherwise it shows frontend
selection of resumable saved runs for the current workspace.

For plan mode, planner JSON decisions either enter `current_node="plan_clarify"`
for frontend clarification or store a Markdown draft and enter
`current_node="plan_review"`. Clarification answers, reject feedback, and chat
feedback are stored as plan-internal memory and route back to `plan_draft`.
Approve stores `state.data["plan"]["approved_plan"]` and resumes through
`gate`. A normal new user prompt cancels an active plan as "redirected by
ordinary user input". Frontend defer pauses at the current clarification/review
node; frontend cancel marks the plan canceled and stops the graph. Headless
`NullFrontend` defers clarification and cancels review.

Step-scoped events are stored on `Step.events`. Top-level snapshot events should
stay graph-level only, with restore logic remaining backwards-compatible with
older full event lists.

Tool invocation journal records `planned`, policy decision, approval
required/approved/denied, `started`, terminal result, cancel, and
`unknown_after_crash`. Recovery must never blindly retry a `STARTED` call after
a crash; it marks the call unknown and emits a warning event. If a terminal
result reached the journal but not memory, load recovery appends the missing
`ToolObservation` and clears only matching pending calls from the current
unfinished batch.

## Tools / MCP Details

Built-in safe tools expose calculator, current time, text count, regex, JSON
parse, date math, text hashing, and optional web search.

Planning tools are a read-only view of the runtime provider. The planner may
see/invoke only `SAFE` and `READS_FS` tools, and those calls still pass through
the original `PolicySet`; writes, code execution, network, and dangerous tools
must be denied in plan mode even if present in the base provider.

Austere defaults to built-in first-party `safe`, `filesystem`, and `bash` tools
on POSIX, or `safe`, `filesystem`, and `shell` on Windows. MCP is enabled only
when an explicit config is supplied.

Filesystem read tools are `read_file`, `find_files`, `list_directory`, `grep`,
`file_info`, and `preview_update_file`; write tools are `write_file` and
`update_file`. `preview_update_file` and `update_file` accept the same `edits`
shape, validate all edits against the original file, reject overlapping matches,
and return recovery hints on 0-match misses. `preview_update_file` returns the
diff without writing; `update_file` writes atomically while preserving mode.

Mutating tools may expose a read-only `preview(name, args)` hook returning a
`ToolPreview`. `ToolExecutor` attaches it before the approval prompt on a
best-effort basis. The filesystem provider implements previews for
`update_file`/`write_file` by reusing the tool's own validation and diff path,
so preview cannot disagree with execution.

User MCP config JSON supports `stdio` and `streamable-http`, bearer auth, env
placeholders, server default risk, and per-tool risk overrides. MCP bash tool
name is `bash`; MCP Windows shell tool name is `shell`; TUI also has a
`run_bash` renderer for compatibility with older/local tool names.

Bash sandbox mode requires Linux `unshare --net`. If `unshare` is missing, the
bash server exits instead of silently running without network isolation.

The bash/shell command blocklist is tiered. A hard red line is always refused;
a guarded tier is refused by default but relaxed by `--trust`. `--trust` is not
a security boundary: inline interpreters make the path guardrail best-effort and
host mode has no OS isolation, so safety then relies on per-command approval.

The bash/shell workspace path guard is role-aware static analysis, not a full
shell sandbox. Command-position executables may be workspace launchers such as
`.venv/bin/python` or `node_modules/.bin/*`, and host mode also permits literal
absolute executables in command position. Ordinary file arguments, redirect
targets, remove targets, and literal out-of-workspace absolute paths still stay
workspace-checked. HTTP(S) URLs, fd redirects, and safe platform devices are not
treated as local file paths; `file://` URLs are treated as local file access.

Bash/shell subprocesses run with `stdin` closed, stdout/stderr captured via
runtime temp files, and bounded timeout cleanup. Timeout handling must not block
forever while waiting for process shutdown; shell-wrapper timeouts clean the
process group/process tree and return partial captured output. Synchronous tools
run off the event loop via `asyncio.to_thread` in `LocalToolProvider.invoke`, so
a blocking command never freezes the loop.

Execution tools support `run_in_background`: the command starts and returns a
task id immediately instead of blocking. `bash_output`/`shell_output` read
incremental output and report status; `bash_kill`/`shell_kill` stop a task.
Tasks live in a module-level registry with a stable log dir cleaned at process
exit or on confirmed kill. Background processes drop the CPU-time rlimit and
force `PYTHONUNBUFFERED=1`.

Windows test runs may skip symlink-specific filesystem coverage when Developer
Mode/elevated privileges are unavailable. Keep platform behavior tests explicit:
skip only tests that require real platform capabilities, and use mocks for
cross-platform logic.
