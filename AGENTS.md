# AGENTS.md

Always-injected repository constraints for agents working in this standalone
Austere repository. Keep this file compact: a new mechanism gets at most one
bullet of a few lines here, and the full contract belongs in
`doc/agent_reference.md` — never copy its paragraphs back into this file.

## Common Commands

```bash
uv sync                              # install / refresh deps
uv run pytest                        # full test suite
uv run pytest tests/tui              # only TUI tests
uv run pytest tests/core/orchestration/test_graph_engine.py  # single file
uv run pytest -k views               # by keyword
uv run ruff check .
uv run ruff format .
uv run python -m tests.playground.react_playground  # interactive ReAct playground
uv run python scripts/build_wheel.py     # release build: Cython platform wheel + validation
uv run python scripts/clean_build.py --dry-run --include-dist

uv run python -m austere                          # default: deepseek + ReAct + first-party tools
uv run python -m austere --resume [RUN_ID|latest]
uv run python -m austere --tool-mode sandbox
uv run python -m austere --mcp-config config/mcp.local.json
uv run python -m austere --provider openrouter
uv run python -m austere --minimal-env --env-allow PATH,VIRTUAL_ENV
```

## Package Boundaries

```text
austere/core/   # runtime, graph, context, LLM, tools, MCP, resources, persistence, prompts, skills
austere/api/    # public Python SDK (austere.ask / austere.Client)
austere/app/    # CLI, REPL, runtime assembly, graph runners, Agent Session Protocol
austere/tui/    # terminal adapter, token layer, copy catalog, block/screen/live renderers
```

- Runtime concerns stay under `austere/core/`: `prompts/` owns the static
  prompt catalog, `instructions/` turns environment/project guidance into
  prompt layers, `context/` only projects history into context windows,
  `skills/` owns skill discovery and the `skill` tool.
- `/model` only replaces the main LLM/router between complete turns; never
  restart tools/MCP/registries or persist the selected default. Calibration and
  private reasoning replay use request-source provenance; see `doc/agent_reference.md`.
- Public SDK code belongs under `austere/api/`; keep top-level `austere`
  re-exports stable and never leak CLI/TUI concepts.
- App code depends on `AgentSession`, `RunEventSink`, and
  `UserInteractionPort`, not `austere.tui.*`; only `austere/app/cli.py` may
  instantiate the TUI adapter. Runners take a raw `on_event` callback plus a
  `UserInteractionPort` and never receive the `RunEventSink` — its lifecycle
  (`reset_run_events`/`flush_run_events`, the `TURN_FINISHED` summary event)
  is owned by `AgentSession._run_turn`; headless callers pass
  `NULL_RUN_EVENT_SINK` / `DENY_USER_INTERACTION_PORT`. Slash-command screens
  cross the boundary as dataclasses from `austere.app.views`.
- TUI renderers consume typed events and view models, never `runtime.*` /
  `history.items()` / `executor.provider` / saved-run listings.
- 交互式 TTY 使用单一全屏 Application；`tui/transcript/` 只保存展示状态，
  模态交互不重启输入读取者，非 TTY 保留文本输出。生命周期与回放替换契约见
  `doc/agent_reference.md` 的「全屏终端会话」及 `doc/tui_contract.md`。
- `austere/tui/` has a token layer of three peers — `theme.py` (colors,
  glyphs, separators), `keys.py` (key spellings + their bindings), and
  `messages/` (copy) — each the single definition point for its kind;
  `console.py` / `display.py` are cross-layer singleton services, and
  `blocks/` `layout/` `markdown/` `messages/` `tools/` stay pure renderable
  producers that never import them. Block assembly has one construction point
  (`blocks/result.py`), and the console does NOT parse Rich markup — a bare
  `str` is data, so `[...]` prints literally. Full contract, and which
  invariant is guarded by which test, in `doc/tui_contract.md`.
- User-visible TUI strings live only in `austere/tui/messages/<locale>/`; the
  render layer holds keys, and `layout/counting.py` + `layout/text.py` own the
  plural/tense/duration/truncation rules (catalogs hold word forms, not
  algorithms). Deliberately excluded, checked during code review: tool
  display names and any string that reaches the model or the audit record.
  Locale source is a `setting.json` knob that is decided but NOT wired —
  `resolve_locale(None)` always returns `en`.
- `austere/core/tools/implementations/filesystem/` keeps `toolset.py` as the
  facade; shared path policy belongs in `paths._resolve()` — no ad-hoc
  path prechecks at tool entries.

## Load-Bearing Contracts

- `ToolExecutor.execute()` is the single tool entry point — all policy,
  approval, provider invocation, and audit flow through it.
- `RunState.current_node` is the persistence/resume contract;
  `RunState.pending_tool_calls` is the LLM-to-tool-node contract.
- A normal final LLM response routes to `HumanNode` and pauses (`done=False`,
  `current_node="human"`) — a waiting state, not graph completion.
- `NodeResult.message_metadata` attaches metadata to history messages; do not
  create a parallel message abstraction.
- Plan mode is the persistent `run.state.data["plan"]` work-stage flag:
  one shared `AdaptiveHistoryBuilder` keeps system/tools fixed, and deduplicated
  `plan_state` runtime reminders append to real history. Tools keep ordinary
  policy; enter is idempotent. Plan files retain the session pointer gate and
  exit-tool approval. Full lifecycle contract: `doc/agent_reference.md`.
- Custom prompt presets (setting.json `prompts` / `--prompt` / SDK
  `system_prompt`, precedence in that reverse order) keep the fixed Austere
  interactive-agent identity, replace the react role+safety layers with one
  user markdown layer, and keep the other framework contracts plus the
  instruction band; reserved names
  (react/planner/compact/explorer) are rejected at BOTH the settings parser
  and the `AgentRuntimeV2` constructor, which also requires any
  `PromptProfile` object to carry every `CUSTOM_PROFILE_CONTRACT_LAYERS` layer
  verbatim exactly once (whole-layer equality; same-named impostors and
  duplicates are rejected, other layers are as unconstrained as the persona),
  resolution is fail-closed (unknown
  preset / missing / empty file errors, never a silent react fallback), the
  selection is never persisted (resume follows current config), and
  compact and plan mode retain the selected main profile; explorer and
  subagent runtimes remain unaffected.
  See `doc/agent_reference.md` § Prompt And Instructions.
- Shipped persona presets are Markdown package-data under `core/prompts/builtin/`;
  user `prompts.presets` mappings override them fail-closed. `--list-prompts`
  must stay independent of model/TUI/session startup; see the same reference.
- Research graphs are a portable skill backed by workspace files, not RunState.
  Skill URIs resolve through the live registry and are read-only; scripts follow
  ordinary shell policy. See `doc/research_graph.md` for lifecycle and commands.
- Context compaction is summary-only: automatic overflow and argument-free
  `/compact` both use `SummarizeNode`; tool-result text stays intact until
  summarized. Projection uses the latest SUMMARY plus its tail, while history,
  journal, replay, and rollback retain the original data. Compact reuses the main
  prefix/tools/settings and appends a task; no batching or separate input budget.
  Triggers reserve max(40k, budget × (1-threshold)); startup/model switches reject
  capped effective budgets 0 < B <= 40k. Errors preserve history.
  See `doc/agent_reference.md`.
- Historical image blocks stay in the context projection (stripping them
  would break prompt-prefix caching); growth is bounded by the capped
  per-image token estimate and the byte budget stripping oldest-first.
- Tool invocation journal is the crash-recovery contract; never blindly retry
  a started call after a crash.
- User stop is UI-neutral runtime state: `USER_STOP_REQUESTED` is transient
  (stripped at `RunState` serialization) while `CANCEL_REASON` persists; nodes
  read interrupts only via `austere.core.runtime.interrupts`.
- Streaming `text_delta` / `thinking_delta` events are live UI events and must
  not be persisted. Snapshots must not serialize graph callables, LLM
  instances, providers, executors, or approval callbacks. Step-scoped events
  live on `Step.events`.
- Stream retry/restart/pause decisions belong solely to
  `core/llm/retry.generate_stream_with_retries` (backoff schedule =
  `retry_delays` runtime knob; Retry-After wins, capped): providers only
  normalize in-band stream errors into `LLMProviderStreamError` subclasses
  (never raise `LLMStreamInterrupted` themselves), and the `retry_reset`
  chunk is a consumer contract — delta-accumulating nodes must drop their
  buffers on it. See `doc/agent_reference.md` § Stream Retry.
- `AdaptiveHistoryBuilder` only projects context (summarization belongs in
  `SummarizeNode`); `Graph` stays pure topology. Its one execution-state input
  is the injected calibration-anchor closure (usage-anchored estimate, read at
  build() time): `estimated_tokens` stays the raw local count — it is the next
  ratio's denominator, never store the calibrated value there — while the
  calibrated estimate rides `calibrated_tokens`/`calibration_ratio`. See
  `doc/agent_reference.md` § Usage-anchored context calibration.
- `/rollback` only exactly reverts first-party filesystem `write_file` /
  `update_file` workspace mutations.

## Tools / Runtime Safety

- Approval mode is a `PolicySet` field (`manual`/`auto_edits`/`auto`), never
  UI state. Only `auto_edits` runs the LLM safety review; in `manual`, every
  command that reaches `REQUIRE_APPROVAL` and does not match a user-remembered
  bash prefix goes to the human (the hard DENY blocklist rejects before
  approval in every mode); reviewer failure degrades to manual approval, never
  auto-approves. The review is a
  friction reducer, not a security boundary — per-command human approval is.
- `tool_selection` narrows the tool surface at the listing layer via
  `FilteredToolProvider` (removed tools never reach the LLM); plan drafting/exit
  tools remain exempt and require active plan state. Filter by removing from
  `list()`, not by policy-denying: a listed-but-unapprovable `USER_INPUT` tool
  stalls headless runs. Explorer runtimes structurally omit all plan tools.
- Keep tool-result channels distinct: `display_diff` (unified diffs) and
  `display_metadata` are persisted UI-only channels dropped by the LLM
  projection; `provider_metadata` is provider protocol data and IS projected.
- The `explore` tool spawns a read-only exploration subagent (full headless
  runtime, SAFE/READS_FS surface, no human channel, resident `explorer`
  prompt profile over an environment+AGENTS.md instruction bundle plus only
  the read/git guidance its own listing implies — no memory, skills, or task
  tools); its
  executor is injected app→core via `FirstPartyToolConfig.subagent_executor`,
  nesting is capped structurally (sub-runtimes get `subagent_tool=False`),
  and failure/timeout must flow back as partial results, never a bare raise.
  Spawns use the parent session's settings snapshot without rereading disk;
  main CLI/SDK runtime overrides never propagate to the child's model budget.
  Approval-requiring calls are auto-denied via the deny-continue port and
  flow back as observations — the sub-run continues, never dies over one
  denial.
  Backgrounding is frontend-gated (`subagent_background`, ON only for the
  interactive tty CLI; headless/SDK/piped-stdin default sync, with
  `HeadlessRuntimeConfig.subagent_background` as the only opt-in — the
  public `Client` does not expose it) because it is
  honest only where notifications are consumed — the tool schema,
  description, and guidance must follow the registry's presence. When on,
  spawns default to `run_in_background`: `SubagentTaskRegistry` runs them as
  asyncio tasks in a fresh `contextvars.Context`, answers persist read-only
  under `austere://subagent/`, and completion reuses the bash-notification
  drain discipline (single peek/mark source, same delivery paths and
  doorbell), including delivery during plan mode for both task kinds; user stop
  never kills background subagents, and tasks never survive resume.
  See `doc/agent_reference.md` § Tools / MCP Details.
- Filesystem path parameters accept absolute paths, workspace-relative paths,
  and supported `austere://` resource URIs. Out-of-workspace access is gated
  at the tool layer (`is_path_in_scope` + `resolve_out_of_scope_risk` /
  `resolve_write_risk`; git-metadata write targets escalate to `DANGEROUS`).
  Git tools gate the same way: an out-of-workspace `repo_path` escalates to
  `DANGEROUS` via the shared containment primitives in
  `implementations/shared/path_scope.py`, and subagent runtimes additionally
  confine the discovered git root to the workspace
  (`git_confine_to_workspace`) so nested workspaces cannot walk up.
  In-workspace first-party writes must record rollback mutation data via the
  tool execution context; out-of-workspace writes are `UNTRACKED` and their
  preview/preflight must not leak file-derived content to the model.
- `read_file` also reads images (png/jpeg/gif/webp, magic-sniffed, ≤10MiB,
  real filesystem paths only — never `austere://` URIs) but attaches them as
  vision input ONLY when the injected `FirstPartyToolConfig.vision_capability`
  gate reports the resolved model capability `vision=True` at call time
  (wired by `AgentRuntimeV2.tool_vision`); otherwise it returns metadata text,
  fail-closed. Image-mime tool artifacts project as `ImageBlock`s in
  `tool_observation_to_llm_message`; Chat Completions serialization bridges
  tool-result images into one injected user message per tool run (the API
  rejects images in `role="tool"`). Subagent runtimes set `tool_vision=False`.
- Bash sandbox mode (Seatbelt/bwrap) confines writes to the workspace +
  scratch + configured extra roots; git metadata is read-only inside them, a
  symlinked workspace `.git` fails closed on backends that cannot protect it,
  and network is NOT isolated. An explicit `--tool-mode sandbox` with no
  backend fails instead of degrading (only the implicit Linux/macOS default
  degrades to host). The per-call `sandbox=false` escape is `DANGEROUS`, never
  LLM-safe-auto, and is always re-issued by the MODEL — the harness never
  rewrites tool arguments.
- The execution blocklist is not a security boundary; per-command human
  approval is the real control.
- Prefer `run_in_background` + `bash_output`/`bash_kill` for dev servers and
  watchers instead of shell backgrounding. Background exits are push-notified
  with a single drain source (`background.pending_exit_notifications` peek +
  `mark_exit_notified`) and one reminder builder feeding every delivery path —
  never add a second notification path. A cancelled `bash_output` read must
  stay a no-op on task state (`cancel_event` + `defer_tool_commit`); the wake
  doorbell is best-effort latency only. Frontend display of background work
  (`running_task_rows` and the subagent registry's `rows_for_display`, behind
  the status-row chips) is a PURE peek — it must never advance `read_offset`
  or set `exit_notified`, or glancing at a task would swallow the model's
  notification; the ONLY frontend mutation is the explicit user kill below.
  See `doc/agent_reference.md` § Background Chips.
- Session reminders use the existing notification/wake drain; timers never persist.
  The persisted ledger only supports audit and resume/rollback invalidation notices.
  Stop preserves timers; close/clear/load/rollback cancel them. The tool surface is
  tty + auto-wake gated. See `doc/agent_reference.md` § Session Reminders.
- User-initiated kills (the panel's `x`×2) go through
  `AgentSession.kill_background_task` → `app/runtime/task_control` — the TUI
  never touches a registry. Model-side kills suppress notification (the
  model already knows); the user path instead persists the bash residual log
  to `austere://tool-output/` then stashes a one-shot user-kill notice
  drained by begin_turn, the tool channel, AND a wake turn (not plan-gated;
  a successful kill rings the wake doorbell — the agent may be idle-waiting
  on the suppressed completion). Already-exited/completed tasks refuse the kill and
  keep their completion notification; the subagent line must keep the
  `[killed subagent task '<id>']` lost-scan resolution marker.
- MCP is enabled only when an explicit config is supplied.

## Verification Policy

- For core/app/TUI changes, run `uv run pytest`.
- For import, packaging, or style changes, also run `uv run ruff check .`.
- Focused checks are fine during iteration, but finish with the full suite
  when changing package layout, persistence, tool policy, or TUI event
  dispatch.
- `tests/` mirrors the source boundaries (`tests/core/<module>/`, `tests/app/`,
  `tests/api/`, `tests/tui/`; genuinely cross-package or end-to-end contracts
  go in `tests/integration/`). The mirror is per behavior, not per directory:
  `core/agents/` and `core/runtime/` have no test directories of their own —
  graph builders are covered in `tests/core/orchestration/`, and run/state/
  interrupt behavior with whichever layer drives it. A new test belongs with
  its primary behavior
  under test, not with everything it imports; scenario fakes stay in the test
  file and only move into `tests/helpers/` once two or more files consume
  them. No shared mutable state across tests (process cwd included), no test
  module importing another test module; review cohesion around ~800 lines.
  Keep full matrices at the owning layer and only key wiring checks above it;
  avoid pure copy/color/source-shape ratchets. See `doc/test_suite_layout.md`.

## References

- `doc/agent_reference.md`: environment, LLM, SDK, build/release, persistence,
  context projection/compaction, tools/MCP, sandbox, skills, and memory
  details.
- `doc/v2_architecture.md`: layering, graph/data flow, tool policy, TUI
  events, persistence, and sandbox behavior.
- `doc/frontend_integration.md`: `RunEventSink` lifecycle, the event catalog,
  and non-terminal frontend guidance.
- `doc/tui_contract.md`: `austere/tui/` layering, the token layer, the i18n
  contract, automated behavior checks versus review-only conventions, the render snapshot
  workflow, and the `D<n>` decision table that source comments cite.
- `doc/prompt_governance.md`: prompt residency, conceptual integrity rules,
  and prompt regression policy.
- `doc/test_suite_layout.md`: test layout decisions, ownership rules,
  shared-helper policy, conftest inheritance surfaces, and the duplication
  that must not be deduped.
- `doc/gitlab_ci.md`: pipeline stages, runner setup, the release flow, and the
  build-job constraints that keep wheels manylinux-compatible.
- `doc/notes/`: NON-authoritative archive (`proposed/` / `implemented/` /
  `archived/`) of design notes and finished plans, kept for the decisions
  behind them. It records history, not current behavior — never cite it for how
  the code works today, and expect stale paths and renamed symbols in it.
