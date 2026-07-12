# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Austere is a standalone runtime-first LLM agent framework and CLI REPL. See
`AGENTS.md` for always-injected repository constraints,
`doc/agent_reference.md` for the detailed coding-agent reference, and
`doc/v2_architecture.md` for the detailed architecture.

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
uv run python scripts/build_wheel.py                  # clean, build platform wheel, validate contents
uv run python scripts/build_wheel.py --out-dir build/wheel-check
uv run python scripts/clean_build.py --dry-run --include-dist
uv run python scripts/clean_build.py --include-dist

uv run python -m austere                                # default: deepseek + ReAct (plan-mode capable) + first-party host tools
uv run python -m austere --resume [RUN_ID|latest]       # load a run; executable runs resume from node boundary
uv run python -m austere --tool-mode sandbox            # built-in tools in sandbox mode
uv run python -m austere --mcp-config config/mcp.local.json    # add external MCP servers
uv run python -m austere --provider openrouter
uv run python -m austere --minimal-env --env-allow PATH,VIRTUAL_ENV
```

The `integration` pytest marker is registered for tests that call the real DeepSeek API (requires `DEEPSEEK_API_KEY`).

Release builds use Cython platform wheels. Prefer
`uv run python scripts/build_wheel.py` over raw `uv build`; it removes stale
build outputs, runs `uv build --wheel`, and validates the wheel is not
`py3-none-any` and does not contain compiled implementation source files.
Package `__init__.py` files stay readable plain Python; implementation modules
under the compiled package prefixes are platform extensions.

The CLI loads `.env` from the current working directory before resolving
provider configuration, with `.env` values overriding existing system
environment variables. When running Austere from a separate target workspace
without activating the repo venv, use `uv run --project /path/to/Austere austere`
so uv uses Austere's environment while the target workspace stays as `cwd`.

LLM parameters are configured in `~/.austere/setting.json`; the CLI overrides
the file. **Parameter-class env vars have been abolished** —
`DEEPSEEK_THINKING_TYPE`, `DEEPSEEK_REASONING_EFFORT`, `OPENROUTER_REASONING_EFFORT`,
`OPENAI_REASONING_EFFORT`, `ANTHROPIC_EFFORT`, `ANTHROPIC_THINKING_TYPE`,
`ANTHROPIC_MAX_TOKENS` are no longer read. Tune those via the model's `params`
instead. The only env vars still honored are `*_API_KEY` (auth) and `*_BASE_URL`
(transport fallback when `base_url` is unset in the file).

`~/.austere/setting.json` (parsed by `austere.app.settings_file.load_settings`)
defines named provider aliases — each grouping an API-shape `type`
(`chat_completions|anthropic_messages|openai_responses`; `chat_completions`
requires `base_url`), optional `base_url`,
`api_key_env`/`api_key`, provider-level `defaults`, and a `models` map. Each model
has a `model_name`, raw `params` (passed through to the LLM request, e.g.
`temperature`, `reasoning_effort`, `extra_body`), an optional `capabilities`
object (the `ModelCapabilities` fields — only the keys set override the per-LLM
defaults; unset keys inherit), and optional runtime overrides
`token_budget`/`compact_threshold`/`max_steps`. The runtime knobs are resolved by
`resolve_runtime_settings` (per-model override > provider `defaults` > built-in;
`DEFAULT_COMPACT_THRESHOLD=0.9`). `active.provider`/`active.model` pick the default
selection. Selection precedence is `--provider`/`--model` > `active` > built-in
`deepseek`; parameter precedence is **CLI flag > file > built-in default**. Generation
`params` merge provider `defaults` under model `params`. The `anthropic_messages`
adapter injects block-level prompt-cache breakpoints (`cache_control:
{"type": "ephemeral"}` on the system tail and last cacheable message block) by
default; `params` key `cache_control` is an adapter-only switch (never sent
top-level) — `false` disables, a dict overrides the marker (e.g. `ttl: "1h"`).
See `doc/setting_json/README.md` § Anthropic prompt caching. When the file is absent
`load_settings` returns `None` and behavior matches the built-in defaults. API keys
resolve via `api_key_env` first, then inline `api_key`; a configured-but-unset
`api_key_env` (with no inline key) errors instead of falling back to the built-in
default key; only existence is ever surfaced, never the value. Runtime model
switching is not implemented — the file is read once at startup. The SDK
(`build_headless_runtime` / `ask` / `Client`) reads setting.json the same way by
default (`provider`/`compact_threshold` default to `None` so unset follows
active/file); pass `read_settings=False` or `settings_file=...` to opt out or
redirect.

## Architecture: Three Layers

The repo is intentionally layered. Crossing these boundaries is the most common source of regressions.

- **`austere/core/`** — pure reusable runtime. No CLI or terminal code. Subsystems: `runtime/`, `orchestration/`, `context/`, `llm/`, `tools/`, `persistence/`, `resources/`, `prompts/`, `instructions/`, `artifacts/`, `agents/`, `skills/`.
- **`austere/api/`** — public Python SDK boundary. Exposes `austere.ask`, `austere.Client`, structured result types, and SDK-specific errors. External embedding should prefer this layer instead of direct `AgentRuntimeV2` / runner / session / policy assembly.
- **`austere/app/`** — CLI, REPL, runtime assembly, graph runners, and the platform-neutral Agent Session Protocol. Only this layer wires providers, executors, run store, `AgentSession`, `RunEventSink`, and `UserInteractionPort` together. App code depends on session/port protocols, never on `austere.tui.*` directly — the **only** place `from austere.tui` appears in `austere/app/` is `cli.py`, which constructs the concrete `TerminalAdapter`. Shared screens cross the boundary as typed view models from `austere.app.views`.
- **`austere/tui/`** — Rich + prompt_toolkit terminal adapter (`TerminalAdapter`). Event-driven: implements run event rendering, user interactions, and REPL UI methods while rendering typed `EventKind` payloads and `austere.app.views` dataclasses; it never reaches into `runtime.*` / `history.items()` / `executor.provider` / `list_saved_runs` / `list_saved_run_records`.

Ordinary CLI input follows ReAct. Plan mode is a **persistent run-state flag**
(`run.state.data["plan"]`), not a separate subgraph: while active, the shared
gate/llm context builder (`PlanModeSwitchBuilder`) switches to the planner
profile + a restricted read-only tool schema list, and `ToolExecutor` denies
non-planner tools at invocation time. `@planner <task>` / `/plan <task>` set
the flag and run an ordinary turn; the agent can set it itself via the SAFE
`enter_plan_mode(task)` tool; bare `/plan` is the explicit user exit. Ordinary
user input does NOT cancel plan mode (clarification exchanges stay in plan
mode). Each planning session must select a **named plan file**
(`austere://plans/<name>.md`, on disk `runs/<run_id>/plan/`) through a
successful `write_plan(content, name?)` — an explicit name may create or
rewrite an existing file, an omitted name auto-creates `plan-<n>.md` — then
revise with `update_plan(old_string, new_string, replace_all)` and call the
argumentless `exit_plan_mode()`: **plan review is that tool call's
approval**, with the approval panel showing the plan file's current content
through the `ToolPreview` channel (approve executes in the same run with the
full surface; deny-with-feedback sends the feedback back as the denied tool
result and the model revises the file; cancel-to-human returns to the
prompt, still in plan mode). The session's plan-file pointer (`plan["file"]`,
reset by every activation, set only by a successful `write_plan`) is the
mechanical guarantee behind the gate: `exit_plan_mode`/`update_plan`/the
preview read only the pointed file, so stale content can never be submitted
or previewed before the current session performs a successful `write_plan`.
Revisions are incremental file edits, a run may retain multiple named plan
files (explicitly reusing a name rewrites that file), and the approved plan
survives compaction at its URI — execution can re-read it with `read_file` —
unless a later planning session explicitly rewrites that URI.
`austere.core.agents` exports `build_react_graph` (snapshot `graph_name`
stays `"plannable_react"` for resume compatibility).

ReAct topology:
```text
gate -> [llm | compact],  llm -> [tools | human],  compact/human -> gate
tools -> [human | gate]
```

Current ReAct does not complete after a normal final LLM response. It routes
to `HumanNode`, records a graph pause, and waits for the next ordinary user
message before continuing.

## Load-Bearing Invariants

These are contracts, not preferences. Breaking them silently corrupts resume or audit:

- **`ToolExecutor.execute()` is the single tool entry point.** All policy, approval, provider invocation, and audit events flow through it. Don't bypass it from nodes or the app layer.
- **Agent Session Protocol is the app boundary.** App-layer files (`runners.py`, `repl.py`, `runtime.py`) must not import `austere.tui.*`. Runners depend on `RunEventSink` and `UserInteractionPort`; REPL commands target `AgentSession`. Only `cli.py` constructs `TerminalAdapter`. Headless callers pass `NULL_RUN_EVENT_SINK` and `DENY_USER_INTERACTION_PORT`.
- **Public SDK stays under `austere/api/`.** Keep the top-level `austere` re-exports stable. SDK modules may use `austere.app.factory` and runners, but should not leak CLI/TUI concepts.
- **Plan review flows through the normal tool approval pipeline.** `exit_plan_mode` is SAFE-risk with a name-matching `REQUIRE_APPROVAL` rule in `build_default_tool_policy` (`plan_exit_requires_review`): `manual`/`fs_auto`/`fs_auto_safety` prompt the human with the plan panel — its content is the current session's plan file (resolved through the `plan["file"]` pointer), delivered via the tool's registered `preview` hook (the exit call itself carries no plan argument; an unset pointer renders a warning preview instead of a previous session's plan) — and a headless run without an approval callback (`DenyUserInteractionPort`) never approves it under those modes. `auto` auto-approves **before** the callback is consulted (`should_auto_approve` short-circuits), so an explicit `approval="auto"` — interactive or headless — executes the plan without human review; that is the documented meaning of full-auto, not a gap. There is no separate plan-review UI callback or port; deny-with-feedback rides `ToolApprovalResult.feedback` into the denied `ToolResult.text`. Planner user decisions still use `ask_user_question` (`USER_INPUT` risk).
- **TUI renderers consume view models, not runtime objects.** `austere/tui/renderer.py` may not read `runtime.*`, `history.items()`, `executor.provider`, `list_saved_runs`, or `list_saved_run_records`. `tests/test_app_views.py::test_tui_renderer_does_not_reach_into_runtime_or_history_objects` greps the renderer source for forbidden tokens.
- **User stop stays UI-neutral.** The terminal `ReplUI.wait_for_stop_signal()` returns `StopSignal`; `AgentSession.request_stop()` records `InterruptStateKey.USER_STOP_REQUESTED` / `InterruptStateKey.CANCEL_REASON` in `RunState.data` before canceling the active graph task. `USER_STOP_REQUESTED` is a transient in-process signal: it is stripped at the `RunState` serialization boundary (`_encode_run_state` via `TRANSIENT_STATE_KEYS`) and never persisted, so a resumed run cannot act on a stop it never saw. `CANCEL_REASON` *is* persisted so the next `begin_turn()` can explain unmatched pending tool calls. `LLMNode` and `ToolNode` read only `austere.core.runtime.interrupts`.
- **Approval mode is a `PolicySet` field, not UI state.** `ToolExecutor._approve()` uses `policy.should_auto_approve(invocation)`, backed by `PolicySet.approval_mode` (`manual`, `fs_auto`, `fs_auto_safety`, `auto`). `AgentSession.cycle_approval_mode()` mutates that same shared `PolicySet`; adapters only ask the session to change it. Never reintroduce a UI-side global. In `fs_auto_safety`, execution-tool commands that reach `REQUIRE_APPROVAL` get an LLM safety review (`CommandSafetyReviewer`, `austere/core/tools/flow/safety_review.py`): `safe` auto-approves one-shot (journaled as `llm_safety_review:safe`, never written to the bash prefix store), `uncertain`/`dangerous` fall through to manual approval with the verdict attached transiently to the invocation (like `ToolPreview`, never persisted), and reviewer failure/timeout degrades to manual approval — never auto-approves. The reviewer model comes from setting.json `safety_review` (falls back to the main model config as a separate lazy client; config/key resolution is lazy too — a missing reviewer key degrades to unavailable, never blocks startup). A first-party `bash`/`shell` command that is actually sandbox-confined is reviewed with a **narrowed** profile (local edits/tests/builds and locked-dep reinstall are `safe`; new-package install, git state changes, out-of-workspace/`/tmp` deletes, in-bounds mass destruction, and off-machine exfiltration stay `uncertain`/`dangerous`); everything else uses the stricter host profile. Confinement is `ToolExecutor.execution_sandboxed` (real toolset state = sandbox mode AND available backend, not the MCP-tinted effective mode), gated to `provider=="first_party"` bash/shell and never an escaped (`sandbox=false`) command. The narrowing shifts only the `safe` threshold and reuses the existing `safe_by_review` path — `should_auto_approve` is untouched.
- **`RunState.current_node` is the node-boundary resume contract.** Before a node runs it points to that node; after successful routing it points to the next; on graph pause it points to the paused node; on graph completion it's `None`; on failure it stays at the failed node.
- **ReAct waiting-human pause is not completion.** A normal final LLM response routes to `HumanNode`, which sets `awaiting_human` and returns `NodeResult(pause=True)`. Snapshots show `done=False` and `current_node="human"`; `/runs` reports this as `waiting`. Bare `/resume` first continues the current loaded run when `runtime.can_resume()` is true; otherwise it shows a selection of resumable saved runs for the current workspace.
- **Saved-run metadata drives listing and latest selection.** Snapshots/records store graph metadata for `cwd`, full workspaces, and tool mode. `/runs` uses `SavedRunRecord` from `RunStore.list_records()`; bare `/resume` saved-run selection uses `RunStore.list_resumable_records(workspace_keys, limit=...)`. SQLite is the default persistent run store; its root `runs.sqlite3` is only an index, while per-run data lives under `runs/<run_id>/`. `InMemoryRunStore` is available via `--run-store memory` for headless workloads that don't need disk persistence.
- **Rollback checkpoints are separate from node-boundary resume.** `turn_start`, `manual_save`, and `rollback_result` checkpoints snapshot conversation/runtime state for `/checkpoints` and `/rollback`. SQLite autosave node boundaries update only the current resume projection and do not enter the rollback timeline. Workspace mutations recorded for first-party `write_file` / `update_file` are the only exactly reversible file side effects; other risky tools are surfaced as unknown side effects.
- **Plan mode is a persistent state flag enforced at two layers.** `run.state.data["plan"]` survives across user turns and run snapshots; only an approved `exit_plan_mode`, bare `/plan`, or `AgentSession.exit_plan_mode()` clears it. The context layer (`PlanModeSwitchBuilder`, registered as the SAME instance for `gate` and `llm` so token accounting matches) selects profile + tool schemas by the flag; `ToolExecutor.evaluate_policy` (via `plan_state_provider`) denies non-planner tools while active and denies the plan-mode-only tools (`PLAN_MODE_ONLY_TOOLS` = `write_plan`/`update_plan`/`exit_plan_mode`, rule `plan_tools_require_plan_mode`) while inactive. Planning turns are ordinary history — nothing is filtered from context (`plan_internal`/`plan_handoff` metadata fields remain only so legacy persisted runs still parse; new code never writes them). Crash recovery replays journaled ok `enter_plan_mode`/`exit_plan_mode` results as flag flips; `load_run` normalizes legacy review-loop plan dicts to inactive, and `can_resume()` degrades for snapshots paused at the removed `plan_enter`/`plan_draft`/`plan_tools`/`plan_review` nodes.
- **`RunState.pending_tool_calls` is the LLM→tool-node contract.** If a turn is interrupted after the LLM emits tool calls but before observations are recorded, `AgentRuntimeV2.begin_turn()` must synthesize denied `ToolObservation`s before accepting a redirecting user prompt.
- **Tool invocation journal is the tool crash-recovery contract.** `ToolNode` records planned calls before execution and `ToolExecutor.execute()` records policy, approval, started, and terminal states. Recovery may restore missing terminal observations or mark started calls `unknown_after_crash`, but must not blindly retry.
- **Message metadata belongs in history metadata.** `NodeResult.message_metadata` maps result message indexes to metadata that `GraphEngine` merges into `HistoryStore`. Keep provider-shaped message dicts provider-shaped.
- **Snapshots never serialize callables.** No `CompiledGraph`, node callable, LLM/provider/executor instance, or approval callback. The app layer reassembles the graph on resume.
- **Step-scoped events live on `Step.events`.** Keep top-level snapshot events graph-level only.
- **`AdaptiveHistoryBuilder` only projects context.** LLM-backed summarization belongs in `SummarizeNode`.
- **`Graph` stays pure topology.** Runtime config belongs in `CompiledGraph` or the app assembly layer.

## Tools / MCP Notes

- First-party tools are always built in-process (no MCP subprocess) and composed via `CompositeToolProvider`: safe tools, filesystem tools, git read-only tools (`git_status`, `git_log`, `git_diff`, `git_show`, `git_refs`), user-question tools, the execution tool (`bash`/`shell`), the `skill` tool (SAFE, progressive disclosure of on-demand instruction manuals), and the task tools (`task_create`/`task_list`/`task_get`/`task_update`, SAFE; a per-run task list with dependencies stored in `RunState.data["tasks"]`, surfaced as a pinned live task panel in the TUI via `provider_metadata["tasks"]` on tool results plus `set_status` between turns; all four are planner-unavailable — task tracking is an execution concern, so plan mode never lists or invokes them and their guidance is react-only), and the plan-mode tools: `enter_plan_mode` (SAFE, `ToolPlanning(available=False)` so plan-mode context never lists it; flips the plan flag directly; abuse control: at most one auto entry per user turn (`plan_enter_used_this_turn`, cleared at the next `begin_turn`) plus the `--no-auto-plan` CLI kill switch / `FirstPartyToolConfig.enter_plan_mode_enabled`), the drafting pair `write_plan(content, name?)` / `update_plan(old_string, new_string, replace_all)` (SAFE, `ToolPlanning(available=True)`, non-stop-batch, no approval; the only write path into the session's named plan file under `austere://plans/` — target resolution: explicit validated `name` > the session pointer > auto `plan-<n>.md`; a successful write sets the `plan["file"]` pointer; results carry the revision diff on `display_diff` — persisted for audit/replay, while the TUI keeps drafting to one status line per revision (the review surface is the exit approval panel); both error outside plan mode), and the argumentless `exit_plan_mode` (SAFE, `ToolPlanning(available=True)`; errors when the session pointer is unset or the pointed file is blank — the pointer, reset on every activation, prevents submission or preview of stale content before the current session performs a successful `write_plan` (explicitly rewriting an existing name and submitting that rewrite is a supported flow); a registered `preview` hook feeds the pointed file's content to the approval panel; its approval IS the plan review, see invariants; the ok result carries the approved plan document on `display_metadata["plan_document"]` — the UI-only display channel (persisted, on completed events and replay, dropped by the LLM projection like `display_diff`; `provider_metadata` stays reserved for provider protocol data and IS projected) — so the TUI shows what was approved on the unreviewed `auto` path where no panel appeared (after a human approval, events suppression collapses the result to one line), and its text carries the execute-now directive (bridge into `task_create` when the task tools are available) at the exact position the next LLM call reads last; a legacy `plan` kwarg is tolerated and ignored). All three plan-mode-only tools (`PLAN_MODE_ONLY_TOOLS`) are **always registered** when `plan_state_provider` is set — a mode the user can enter must always have its drafting surface and its exit; `plan_state_provider` then also requires `plan_file_store` + `current_run_id` (assembly raises `ValueError` otherwise) — while `enter` is gated by the flag. `enter_plan_mode`/`exit_plan_mode` set `ToolResult.stop_batch=True` on every result so same-batch trailing tool calls never run across a mode flip or before review (raw args that fail JSON parsing never reach the tool and do not stop the batch — the descriptions tell the model to call them alone), and crash recovery replays journaled ok results as flag flips (the drafting tools need no replay: their effect is the on-disk plan file). Plan files live beside run persistence for `SQLiteRunStore` and in a lazily created temp root for `InMemoryRunStore`; agent-chosen names are untrusted input (`normalize_plan_file_name`: basename-only, `[A-Za-z0-9._-]`, `.md` appended, length-capped). The `austere://plans/` resource handler is read-only and multi-name (`read_file` on any plan URI works in both modes, `list_directory("austere://plans/")` browses the run's plans; `write_file`/`update_file` are refused at the handler and via the read-only-roots guard on the real paths). `--mcp-config` adds external MCP servers alongside them. See `doc/agent_reference.md` for detailed tool behavior and risk levels.
- Plan mode restricts the tool surface via `austere/core/tools/flow/planning_scope.py`: only `SAFE`, `READS_FS`, and `USER_INPUT` tools (with `planning.available`) are listed to the LLM (`planner_llm_tools`) and invocable (`ToolExecutor.evaluate_policy` denies the rest while the flag is active, including resolver-escalated out-of-scope reads, fail-closed on a throwing resolver). All allowed calls still pass through the same `PolicySet`. Never let plan mode write files, run code, perform network calls, or bypass policy.
- Tool surface can be narrowed via `tool_selection` (a `ToolSelection`: name allow/deny + risk-set allow/deny, `deny` wins). When set, `AgentRuntimeV2.start()` wraps the assembled `CompositeToolProvider` in a `FilteredToolProvider` (`austere/core/tools/providers/filtered.py`) that filters at the **listing layer** — removed tools never reach the LLM, so it never calls what it cannot see. The wrapper delegates `preview`/`preflight`/`close` (preserving the approval-preview channel and MCP lifecycle) and is *owning*; it composes with the plan-mode restriction as an intersection (stricter). Exposed through `ask`/`Client`/`HeadlessRuntimeConfig` as optional `tool_selection`. This is how headless callers drop interactive tools like `ask_user_question` — whose `USER_INPUT` risk is never auto-approved (`should_auto_approve` returns `False` before the mode check) and would otherwise stall an unattended run. The plan-mode-only tools (`PLAN_MODE_ONLY_TOOLS` = `write_plan`/`update_plan`/`exit_plan_mode`) are exempt from filtering (`FilteredToolProvider(exempt_names=...)`, wired in `AgentRuntimeV2.start()`): a selection that omitted or denied them would strand an entered plan mode without a drafting surface or a model-usable exit, and the react surface never lists them anyway.
- `--tool-mode` (default `host`) selects host vs sandbox for first-party filesystem and execution tools. Bash sandbox mode wraps commands in an OS sandbox (Seatbelt via `sandbox-exec` on macOS, bubblewrap on Linux): the workspace roots plus the per-call runtime dir, `/tmp`, and `/var/tmp` are writable (macOS also opens the per-user Darwin temp/cache dirs `/var/folders/.../{T,C}`, which the Xcode toolchain hardcodes via confstr), the rest of the filesystem stays readable but not writable. **Git metadata is read-only inside the writable workspace roots**: `_sandbox_spec` discovers it per call (`implementations/git/metadata.py`, resolve-only — `.git` dir or worktree/submodule pointer file, its `gitdir:` target, and that gitdir's `commondir`; the pointer file itself is protected before parsing so re-pointing stays denied) and both backends deny writes to the discovered paths (`SandboxSpec.readonly_subpaths`); Seatbelt additionally emits a structural any-depth `.git`-segment regex deny per workspace root (`SandboxSpec.git_protected_roots` — never the runtime dir, whose redirected cache legitimately holds git clones), so on macOS nested and newly created repos are covered too (`git init`/`git clone` into the workspace fails in-sandbox) while bwrap protects only discovered paths (nested vendored repos / same-command TOCTOU / in-sandbox-created repos are documented Linux residuals). A workspace root whose `.git` is a **symlink** is protectable only by a path-pattern backend: backends declare `protects_git_symlink` (Seatbelt true — regex denies unlinking/recreating the link, verified on-host; bwrap false — bind mounts follow the link, leaving the inode deletable-and-replaceable) and the facade **fails closed** on that layout otherwise (`bash()` refuses with an error pointing at `sandbox=false`/host, before any execution; unknown backends default to unprotected). Git reads keep working (`GIT_OPTIONAL_LOCKS=0` is set in the sandbox env so status/diff skip the opportunistic index-lock); git state changes go through `sandbox=false` or host mode, and `git push` is a remote-side effect the filesystem layer cannot gate — the safety reviewer's VCS-never-safe rule stays the control there. Network is NOT isolated (the sandbox shares the host network stack so a coding agent can reach host 127.0.0.1 services; external hosts are reachable too) — controlled network is a separate, later piece. Selection is fail-closed — with no available backend, sandbox mode errors instead of degrading (the error points at `--tool-mode host`). `bash` takes a per-call `sandbox=false` escape: when the requested operation genuinely requires host access and has no sandbox-compatible alternative, it requests approval to run one command on the host outside the sandbox; it must not be used merely for convenience or to bypass an unexplained failure. It resolves to `DANGEROUS` (manual approval; `auto` still auto-approves) and is never LLM-safe-auto (`_should_safety_review` skips it); the arg is a real tool parameter, not resolver-only. Host mode inherits the full user environment into bash/shell subprocesses (env filtering is not a security boundary — per-command approval is); sandbox mode keeps the sensitive-value filter and uses a **read-real, write-sandbox** HOME policy: `HOME` (and thus `~/.gitconfig`, `~/.config`, `~/.cargo`, `~/.rustup`) stays at the real home so tools read the user's real config/identity while the OS sandbox still denies writes under it (a tool that must write there — `cargo` fetching crates, `rustup` installing a toolchain — fails and needs `sandbox=false`/host); only the write-hot cache (`XDG_CACHE_HOME`) and `TMPDIR` are redirected into the writable runtime dir. This opens no new read exposure (reads were never isolated). `--minimal-env` + `--env-allow` restrict either mode to a whitelist.
- Filesystem read tools: `read_file`, `find_files`, `list_directory`, the text search tool, `file_info`; write tools: `write_file`, `update_file`. The text search tool is picked once at provider assembly: `rg` (ripgrep-backed, respects `.gitignore`, ripgrep-native params `glob`/`file_type`/`fixed_strings`/`no_ignore`/`hidden`) when ripgrep is on `PATH`, else the pure-Python `grep` (`include`/`exclude`/`literal`/`no_default_exclude`); both are `READS_FS` and the read-search instruction names whichever is registered. `grep` and `find_files` prune common noisy directories (`.git`, `node_modules`, `.venv`, `__pycache__`, caches) by default (`no_default_exclude=true` opts out; explicit paths are always searched); `grep` searches whole in-memory buffers (bytes fast path for case-sensitive ASCII patterns without `.`, negated classes, inline-`i` flags, or class/numeric escapes; decoded-text path with full text-regex semantics otherwise), skips binary files (NUL in first 8KB) and files over 10MB (`skipped_binary`/`skipped_too_large` counts plus oversized paths in `skipped_too_large_files`, capped at 10), and never matches across lines. Filesystem path parameters accept absolute paths, workspace-relative paths resolved against the first workspace (both tool modes scope to the workspace), and supported `austere://` resource URIs. Filesystem tools are in-process and never sandboxed, so out-of-workspace access is gated at the tool layer: `_resolve(require_in_scope=False)` returns the real out-of-scope path (the read-only tool-output-store guard is unchanged), `is_path_in_scope()` mirrors `_resolve`'s resolution and fails closed, reads return content (READS_FS) while `resolve_out_of_scope_risk` escalates an out-of-workspace target to `DANGEROUS` on both read and write tools (manual approval; `auto` still auto-approves). `write_file`/`update_file` use `resolve_write_risk` instead — it delegates the out-of-scope check, then escalates git-metadata targets (`is_git_metadata_path`, three checks, any hit → `DANGEROUS` in both tool modes: a `.git` segment in the *unresolved* spelling — catches paths written as `.git/...` when `.git` is a symlink whose resolution loses the segment; a `.git` segment in the realpath — catches symlinks INTO `.git`; and containment in a path from `discover_git_metadata_paths` over the workspace roots — catches metadata at non-`.git`-named resolved locations, i.e. a symlinked `.git`'s target dir written directly or a `--separate-git-dir` gitdir. `.gitignore`/`.github` never match), closing the in-process bypass around the shell sandbox's read-only git metadata; reads of `.git` content stay un-escalated. Out-of-scope writes are `UNTRACKED` — no rollback mutation is recorded (prior bytes never persisted) and the result is a diff-less summary; `preflight_write`/`preflight_update` validate pure args only so no file-derived content (equality oracle / mismatch snippet / match count) leaks to the model pre-approval, while the human still sees the full diff via the `ToolPreview` channel. `toolset.py` is the public facade; implementation is split into `state.py`, `paths.py`, `reads.py`, `search.py`, `replace.py`, `mutations.py`, `writes.py`, and `common.py`. Keep path validation centralized in `paths._resolve()`. `update_file` accepts `file_path`, `old_string`, `new_string`, and optional `replace_all` for exact string replacement; multiple matches with `replace_all=false` are an error, and 0-match misses return a recovery `Hint:`. `update_file` writes atomically (temp file + `os.replace`, preserving mode). Its LLM-visible result is a diff-less summary; the unified diff travels on `ToolResult.display_diff` — kept out of the LLM projection (`tool_observation_to_llm_message` never reads it — the diff is redundant noise for the model, which authored the edit) but persisted on the history observation, journal record, and completed event, so live rendering and resume/replay both show the change. `update_file` reuses `prepared.preview.diff` (execution-time) and `write_file` computes the overwrite diff from the pre-write bytes; new files and out-of-scope writes carry no diff.
- First-party `write_file` and `update_file` record before/after hashes, previous bytes, and mode in the active tool execution context so `/rollback` can restore or delete files. Do not bypass `ToolExecutor.execute()` or the context will not be available.
- Execution tools support `run_in_background`: returns a task id immediately. Companion tools `bash_output`/`shell_output` (`READS_FS`) read output; `bash_kill`/`shell_kill` (`MANAGES_PROCESS`, zero-approval) stop a task. Background tasks record their owner run id from the tool execution context; output/kill refuse tasks owned by another run (tasks created without a context stay unrestricted). `MANAGES_PROCESS` is not read-only: it is excluded from planner mode and counted as an unknown side effect by rollback audits. Both companions are planner-unavailable.
- The bash/shell blocklist keeps only the hard red line. Execution tools do not enforce a workspace path guard; they still keep deletion-target checks for workspace-root and wildcard removals. The blocklist is **not** a security boundary: host mode has no OS isolation, so real safety is per-command human approval. (The former `--trust` flag and its `tool_trust` chain are removed.)
- Synchronous tool execution is offloaded via `asyncio.to_thread` in `LocalToolProvider.invoke`, so a blocking command never freezes the event loop.
- Default policy requires human approval for `WRITES_FS`, `RUNS_CODE`, `NETWORK`, and `DANGEROUS` tools.
- **Approval preview channel.** When a call needs approval, `ToolExecutor` attaches a read-only `ToolPreview` via the provider's optional `preview(name, args)` hook. It is best-effort, approval-only, and never serialized into snapshots. The TUI renders the preview as a line-numbered, GitHub-style review diff grounded in the real file.

## Persistence

`SQLiteRunStore` is the default persistence backend. `~/.austere/runs.sqlite3` is a global index for run id, status, workspace keys, summary, timestamps, and per-run data paths; history, steps, artifacts, rollback checkpoints, workspace mutations, and tool journal rows belong in `~/.austere/runs/<run_id>/run.sqlite3`. Large artifact payloads are content-addressed under `~/.austere/runs/<run_id>/objects/sha256/...`. SQLite node-boundary autosave updates the current resume projection only, and SQLite step inputs keep token/truncation metadata while omitting historical input messages and tool schemas. Streaming text/thinking delta events are live UI events and must not be persisted. Use `SQLiteRunStore.compact()` / `vacuum()` after cleanup when disk space must be returned to the filesystem. `InMemoryRunStore` is available via `--run-store memory` for ephemeral workloads that write nothing to disk (exception: using plan mode drafts an ephemeral plan file under a lazily created system temp dir). Successful rollback prunes future checkpoint history from the reverted timeline.

Resume is node-boundary based (see invariants above). `SavedRunRecord` is the lightweight list projection for `/runs`, bare `/resume` saved-run selection, `/delete-run`, `/prune-runs --done`, and workspace-aware latest selection.

The tool invocation journal records `planned`, policy decision, approval required/approved/denied, `started`, terminal result, cancel, and `unknown_after_crash`. SQLite stores journal rows in the per-run database and keeps only invocation-to-run routing in the root index. On load, `STARTED` calls are marked unknown and surfaced to the user instead of retried; terminal journal results missing from history are restored as `ToolObservation`s. External side effects still cannot be guaranteed exactly-once.

`/rollback` restores the selected checkpoint snapshot and applies reversible workspace mutations in reverse order. It refuses conflicts unless `--force` is supplied, and warns about non-filesystem side effects discovered from the tool invocation journal.

## Verification Policy

Run `uv run pytest` for any core/app/TUI change. Add `uv run ruff check .` for import, packaging, or style changes. Smaller focused runs are fine during iteration, but always finish with the full suite when touching package layout, persistence, tool policy, or TUI event dispatch.
