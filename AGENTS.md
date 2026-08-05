# AGENTS.md

Always-injected repository constraints for agents working in this standalone Austere repository. Keep detailed background in `doc/agent_reference.md`, `doc/v2_architecture.md`, and `doc/prompt_governance.md`.

## Common Commands

```bash
uv sync
uv run pytest
uv run pytest tests
uv run pytest tests/tui
uv run ruff check .
uv run ruff format .
uv run python -m austere
uv run python -m austere --resume [RUN_ID|latest]
uv run python -m austere --provider openrouter
uv run python scripts/build_wheel.py
```

## Package Boundaries

```text
austere/core/         # runtime, graph, context, LLM, tools, MCP, resources, persistence, skills
austere/api/          # public Python SDK
austere/app/          # CLI, REPL, runtime assembly, graph runners
austere/app/factory   # headless runtime factory
austere/app/events    # RunEventSink + null event sink
austere/app/interactions # user interaction ports + deny defaults
austere/app/session   # AgentSession command/query protocol
austere/app/views     # typed slash-command view models
austere/tui/          # terminal adapter and renderers
```

- Runtime, graph, context, tools, LLM, MCP, resources, artifacts, persistence, and skills belong under `austere/core/`.
- Public SDK code belongs under `austere/api/`; external embedding should prefer `austere.ask` and `austere.Client`.
- CLI parsing, REPL commands, runtime assembly, and graph runners belong under `austere/app/`.
- Terminal rendering, approval panels, prompt input, static screens, and tool renderers belong under `austere/tui/`.
- App code depends on `AgentSession`, `RunEventSink`, and `UserInteractionPort`, not `austere.tui.*`; only `austere/app/cli.py` may instantiate the TUI adapter.
- Slash-command screens cross the app/TUI boundary as dataclasses from `austere.app.views`.
- `austere/core/prompts/` owns static prompt catalog, profiles, and rendering.
- `austere/core/instructions/` turns runtime environment and project guidance into prompt layers.
- `austere/core/context/` only projects history/tool observations into context windows.
- `austere/core/tools/` owns tool contracts, provider adapters, policy, approval flow, invocation/results, implementations, and assembly.
- `austere/core/tools/implementations/filesystem/` keeps `toolset.py` as the public facade and splits implementation details across `state.py`, `paths.py`, `reads.py`, `search.py`, `replace.py`, `mutations.py`, `writes.py`, and `common.py`; shared path policy belongs in `paths._resolve()`.
- `austere/core/skills/` owns skill discovery, SKILL.md parsing, the `skill` tool provider, and the skill manifest instruction source.

## Load-Bearing Contracts

- `RunState.current_node` is the persistence/resume contract.
- `RunState.pending_tool_calls` is the LLM-to-tool-node contract.
- `NodeResult.message_metadata` attaches metadata to history messages; do not create a parallel message abstraction.
- Plan mode is the persistent `run.state.data["plan"]` flag: the shared gate/llm context builder switches profile/tools on it, and `ToolExecutor` enforces the read-only planner surface at invocation time. Each planning session selects a named plan file (`austere://plans/<name>.md`) through `write_plan` — with `update_plan` the only write path (an explicit existing name intentionally rewrites that file); the resource handler is read-only. The session's `plan["file"]` pointer (reset on activation, set only by a successful write_plan) gates submission: exit/update/preview read only the pointed file, so stale content can never be submitted or previewed before the current session writes. Plan review is the argumentless `exit_plan_mode` tool approval (panel content comes from the tool's preview hook) — never reintroduce a separate review callback. (`plan_internal`/`plan_handoff` metadata fields are legacy-read-only.)
- Streaming `text_delta` / `thinking_delta` events are live UI events and must not be persisted.
- Tool-result eviction (microcompaction) is the first compaction tier. `HistoryItemKind.EVICTION` markers in history are the durable record: `floor_item_id` must stay explicit in the marker content (auto eviction stops at a watermark mid-history, so the floor cannot be inferred from the marker's own position), the latest in-range marker wins, an out-of-range floor fails closed, auto eviction exempts the newest `EVICTION_EXEMPT_TAIL_RATIO × token_budget` tokens of the projection (a recency window independent of turn boundaries; the item straddling the window edge counts as exempt), and eligibility is judged on `result.text` alone — the stub replaces exactly that text while keeping artifact summary lines, so stubbed items always drop below the 2000-char eligibility line and flip-once is structural, not tokenizer-dependent. Markers are applied only by `AdaptiveHistoryBuilder` projections — the llm projection and the compact flat transcript deliberately share the evicted view (evicted outputs are not absorbed into summaries; retrieval rides the stub's persisted URI when one exists) — are never themselves projected to the LLM, and `force_compact` lands no marker. History, journal, replay, and rollback keep the full data; eviction only affects projections.
- Historical image blocks stay in the context projection (stripping them would mutate the prompt prefix and break provider prompt caching); growth is bounded by the capped per-image token estimate (`IMAGE_CONTEXT_TOKEN_CAP`) driving compact and by `HISTORICAL_IMAGE_BYTE_BUDGET` stripping oldest-first against provider request-body caps — the newest image-bearing message is exempt only until the next real user message (turn-scoped on purpose, unlike eviction's token-tail window: the in-flight turn's images must reach the LLM regardless of size, and the one-time turn expiry is what bounds each image's kept→stripped flip to once), so a request-too-large run self-heals on the next user turn.
- Tool invocation journal is the crash-recovery contract; never blindly retry a started call after a crash.
- Snapshots must not serialize graph callables, LLM instances, providers, executors, or approval callbacks.
- `/rollback` only exactly reverts first-party filesystem `write_file` / `update_file` workspace mutations.

## Tools / Runtime Safety

- MCP is enabled only when an explicit config is supplied.
- Planning tools may only expose safe / read-only / user-input capabilities; writes, code execution, network, and dangerous tools must be denied in plan mode.
- An optional `tool_selection` (`ToolSelection`) narrows the tool surface at the listing layer via `FilteredToolProvider`; it composes with (never loosens) the plan-mode restriction and policy. Filter by removing from `list()`, not by denying in policy — a `USER_INPUT` tool like `ask_user_question` is never auto-approved and stalls headless runs if still listed.
- Filesystem writes are `write_file` and `update_file`. `update_file` returns a diff-less summary to the LLM; the unified diff travels on `ToolResult.display_diff` (UI-only, out of the LLM projection, but persisted for live/replay rendering).
- Keep tool-result metadata channels distinct: `display_diff` is only for unified diffs; `display_metadata` carries tool-specific UI payloads and, like `display_diff`, is persisted and forwarded through completed events/replay but deliberately omitted from the LLM projection; `provider_metadata` is reserved for provider protocol data and is copied into projected message metadata. Live and replay renderers consume these display channels through `ToolRenderContext`; do not create an alternate UI payload path.
- Filesystem path parameters accept absolute paths, workspace-relative paths resolved against the first workspace (both tool modes scope to the workspace), and supported `austere://` resource URIs. Do not add ad-hoc absolute-path prechecks outside `paths._resolve()`.
- Successful *in-workspace* first-party filesystem writes must record rollback mutation data through `ToolExecutor.execute()`'s active tool execution context. Out-of-workspace writes are `UNTRACKED` (no rollback mutation, no prior bytes persisted) and their pre-approval preview/preflight must not leak file-derived content to the model.
- Filesystem tools are in-process and never sandboxed, so out-of-workspace access is gated at the tool layer via `is_path_in_scope` + `resolve_out_of_scope_risk` (`DANGEROUS`, manual approval; `auto` still auto-approves). `write_file`/`update_file` bind `resolve_write_risk`, which composes that check with `is_git_metadata_path`: unresolved `.git` segments, realpath `.git` segments, and containment in discovered git metadata all escalate to `DANGEROUS`; reads remain un-escalated. Keep shared path policy in `paths._resolve(require_in_scope=...)` and the bound resolvers, not ad-hoc tool-entry checks.
- Bash sandbox mode wraps commands in an OS sandbox (Seatbelt on macOS, bubblewrap on Linux) that isolates filesystem writes to the workspace roots + per-call runtime dir + `/tmp` + `/var/tmp` (+ the per-user Darwin temp/cache dirs on macOS, hardcoded by the Xcode toolchain via confstr); user-configured `sandbox.writable` roots (setting.json / `--sandbox-writable`) widen the write set and are treated like workspace roots, validated fail-closed (filesystem-identity deny-list — `/`, HOME+ancestors, `/etc`/credential dirs in either ancestor/descendant direction — plus a TOCTOU guard refusing a root whose parent is sandbox-writable or that contains a workspace root); network is not isolated (host 127.0.0.1 services and external hosts reachable — controlled network is a later piece). The working tree stays writable, but discovered git metadata (`.git` directories or pointer files, gitdirs, and common dirs) is read-only: git reads work with `GIT_OPTIONAL_LOCKS=0`, while state changes on an existing repo require `sandbox=false` or host mode. Seatbelt also denies any-depth `.git` segments, so new in-workspace `git init`/`git clone` fails on macOS; bwrap protects only discovered metadata, so creating a new repo still works on Linux. A symlinked workspace-root `.git` fails closed on backends that cannot protect the link inode. Sandbox mode uses a read-real, write-sandbox HOME policy: `HOME` stays at the real home (so tools read the user's real git/cargo/rustup config) while the OS sandbox still denies writes under it; only the write-hot caches (`XDG_CACHE_HOME`, plus the non-XDG `npm_config_cache`/`YARN_CACHE_FOLDER`) and `TMPDIR` are redirected into the writable runtime dir. Selection is fail-closed for an explicit request: `--tool-mode sandbox` with no backend errors rather than degrading. The CLI's implicit default (no `--tool-mode` flag) is `host` on Windows; Linux and macOS instead prefer sandbox and degrade to host with an info line when no backend is available. The SDK/headless default stays `host`. Windows `shell` has no sandbox mode. A sandbox-confined first-party bash/shell command is safety-reviewed with a narrowed profile in `auto_edits` mode (`ToolExecutor.execution_sandboxed`; `manual` never reviews — every command not matching a user-remembered bash prefix goes straight to human approval); when the requested operation genuinely requires host access and has no sandbox-compatible alternative, a per-call `sandbox=false` escape requests approval to run one command on the host (`DANGEROUS`, never LLM-safe-auto). It must not be used merely for convenience or to bypass a failure not caused by the sandbox. A sandboxed write denial is detected from the command output and the result carries a `[sandbox hint]`; the MODEL then re-issues the command with `sandbox=false` itself — the harness never rewrites tool arguments, so an observation always matches the arguments the agent gave.
- The execution-tool blocklist is not a security boundary; per-command human approval is the real control.
- Prefer background execution support (`run_in_background`, `bash_output`/`shell_output`, `bash_kill`/`shell_kill`) for dev servers and watchers instead of shell backgrounding.
- Background-task exit notifications have a single drain source: `background.pending_exit_notifications` (pure peek) / `mark_exit_notified`, with the per-task `exit_notified` flag also set by `bash_output` reading an exited status and by kill intent. `bash_output`/`shell_output`'s optional `wait` (seconds, capped at `background.MAX_WAIT_SECONDS`) blocks on the same read path — it settles existence/ownership before waiting, streams output live through `emit_tool_output_delta` (a live surface only; the committed block stays the companion's own), and flips `exit_notified` through `read_task_output`, so it is never a second notification path. A cancelled read must stay a no-op on task state: the body outlives its awaiting caller (`asyncio.to_thread` is uncancellable), so `ToolExecutionContext.cancel_event` / `tool_execution_canceled()` ends an in-flight wait, and `commit_sink` / `defer_tool_commit()` defers `read_offset` + `exit_notified` to `ToolProviderInvoker`, which applies deferred commits only past its final `await asyncio.sleep(0)` — the chain's last cancellation point. Do not move a consumption-style mutation back into the tool body: a stop between the body's return and that point would silently eat both the consumed output and the task's only exit notice. One reminder builder in `AgentRuntimeV2` feeds all delivery paths (begin_turn channel, tool-batch channel, idle wake turn); do not add a second notification path. The `BACKGROUND_TASK_NOTIFIED` display event (durable, rendered as the TUI wake bubble live and in replay) is a UI side channel riding the reminder's `display_event`, not a notification path: every injection point emits it strictly AFTER the reminder is appended and the drain is marked, and an emission failure must never affect the injection — a bubble may be missing, but the model-side notice can never be lost to the display channel. The wake doorbell (waiter thread → session `notify_wake`) is best-effort latency only — correctness always rests on the peek/mark drain, and marking must never precede the notice landing in history on a path that can fail in between.

## Verification Policy

- For core/app/TUI changes, run `uv run pytest`.
- For import, packaging, or style changes, also run `uv run ruff check .`.
- Focused checks are fine during iteration, but finish with the full suite when changing package layout, persistence, tool policy, or TUI event dispatch.

## References

- `doc/agent_reference.md`: environment, LLM, SDK, build/release, persistence, tools/MCP, skills, and memory details.
- `doc/v2_architecture.md`: layering, graph/data flow, tool policy, TUI events, persistence, and sandbox behavior.
- `doc/prompt_governance.md`: prompt residency, conceptual integrity rules, and prompt regression policy.
