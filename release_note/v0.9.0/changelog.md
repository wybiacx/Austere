# Austere v0.9.0 Changelog

Release date: 2026-10-17. Project version `0.9.261017`, Git tag `v0.9.261017`.

This release covers all changes since `v0.7.0` (2026-08-15). The feature comparison ends at
`master` commit `538a70d8`: 206 commits and 803 changed files. The subsequent release preparation
updates the project version to `0.9.261017`. Release notes for 0.8 were prepared at `0a92b877`,
but 0.8 was never released or tagged on its own; its content is included here.

[中文](changelog.zh.md) · [0.9.0 user guide and upgrade instructions](user_guide.md) (Chinese)

## Read before upgrading

- **Old sessions are incompatible.** The snapshot format moves from v5 to v6. 0.9.0 explicitly rejects
  v0.7.0 v5 sessions and has no automatic migrator. Stop related processes and back up persisted data
  before upgrading; keep a separate 0.7.0 environment and a copy of the data if you need old sessions.
  Do not fake a migration by editing schema numbers.
- **Breaking Python SDK changes.** Flat configuration keywords on `ask` / `Client` move to `ClientConfig`;
  `AskResult` becomes `TurnResult`, and `SDKStatus` becomes `TurnStatus`. Update old calls and imports;
  see the [migration example](user_guide.md#sdk-migration).
- **Compaction changes.** Tool-result eviction and `/compact force` are removed; use argument-free `/compact`
  for summary compaction. With automatic compaction enabled, a positive effective `token_budget` must exceed
  40,000, and `compact_threshold` must be a finite number in `(0, 1]`. `token_budget <= 0` disables automatic
  triggering but does not enlarge the provider's actual context window.
- **`web_fetch` protocol changes.** It changes from returning page Markdown to `web_fetch(query, url)`
  question answering. The old `max_chars` / `timeout` / `follow_redirects` tool parameters are no longer part
  of the public schema; reader configuration lives in the `web_fetch` section of `setting.json`, and answers
  come from an isolated reader model.
- **Plan mode is no longer an extra read-only tool isolation layer.** Planning keeps the regular tools,
  approvals, path policy, and sandbox. A draft does not authorize implementation; submitted plans need review
  under `manual` / `auto_edits`, and are approved automatically by default under `auto`. Do not describe plan
  mode as a mandatory human-review gate.
- **The main agent no longer registers first-party Git tools.** `git_status` / `git_log` / `git_diff` /
  `git_show` / `git_refs` are reserved for explorer subagents; the main agent uses the shell or delegates to
  explore. Explicitly configured MCP Git tools are unaffected.
- **Runtime dependencies move to new major lines**: `anthropic` 1.x, `openai` 3.x, `mcp` 2.x. LLM and MCP
  transports now use `httpx2`, and `websockets` is added. Other code installed in the same environment that
  depends on older versions of these packages needs a separate check.
- **Playwright is now a default dependency.** An empty `browser` extra remains, so existing
  `austere[browser]` install specs still resolve. Browser binaries are still not downloaded during
  installation; see [screenshot browser setup](../../doc/user_guide.md#截图浏览器准备) (Chinese).
- **Versioning and release artifacts change.** Versions are now `major.minor.YYMMDD` (date in UTC+8), and
  tags are `v<version>`. CI produces a pure Python wheel (`py3-none-any`) by default instead of a Cython
  platform wheel.

## Highlights

- Full-screen terminal UI, scrollable session history, cross-screen drag-to-copy, Ctrl+O tool details,
  framed panels, and a background task detail page.
- `/steer <text>` adds a message to the running turn; in-session `/model` and `/effort` switching, custom
  personas, and bundled roles.
- New `austere-host`: exposes one SDK session to hosts in any language over stdio JSON-RPC, with generated
  TypeScript types.
- SDK additions for steer, status queries, host context and notification wake-ups, plan mode, background task
  control, model switching, rollback recovery, and resource root configuration.
- Bounded summary compaction with provider usage calibration; image reads, cached web question answering,
  session reminders, and the `research-graph` / `chrome-screenshot` / `humanizer` / `minimax-tts` skills.
- Improved Windows terminal input, drag-to-copy, shell UTF-8 output, and test portability.

## Full-screen TUI and interaction

- The full-screen alternate screen is used when stdin and stdout are TTYs and TERM is not dumb; non-TTY use
  keeps text output. History supports the mouse wheel, PageUp/PageDown, and Ctrl+Home/Ctrl+End; new content
  does not steal the reading position while scrolled up.
- Running tool activity enters the scrollable history; Ctrl+O toggles summary and details, with full tool
  results, background output status, and on-demand paging. Failures to save output or unavailable details are
  stated explicitly; a truncated chat preview is never presented as the full result.
- Selection can span screens and copies visible text on release. Locally it writes the system clipboard; over
  SSH it sends an OSC 52 request, with tmux/screen chain configuration. `copy request sent` does not mean the
  client accepted the copy.
- Approvals, questions, model selection, and rollback appear within the same full-screen session. Docked panels
  share a rounded frame; approval frames are titled with the tool head, long commands have a capped width, and
  path display is unified.
- Background task panel: Enter or →/l opens a task detail page with the full command or brief, task ID, and the
  latest log tail or subagent actions; ←/h and Esc go back one level, and Tab cycles between the two groups.
- File read/write history appears as merged status bullets; read-batch activity details are muted by default,
  and Bash output width is capped at 100 columns.
- Replay and live display share one rendering path; safety-review verdicts, still-running background work, and
  retry notices are now durable records, so replay matches live output.
- All user-facing notices go through the TUI text catalog. Full logs are written to
  `<run-store>/logs/austere.log`, and WARNING and above appear in the terminal as one-line `warning` notices;
  stderr from stdio MCP servers started by the CLI goes to `mcp.log` in the same directory.
- ANSI output styles are preserved, and Markdown wrapping, spacing, and tool result layout are improved.
  clear, resume, and rollback replace the session display so stale screens do not remain; resume no longer
  prints redundant status lines.
- The main input can insert a newline with Shift+Enter when the terminal chain supports and negotiates it;
  Ctrl+J remains the reliable alternative. Physical Shift+Enter is not promised on every terminal, SSH chain,
  or Windows combination.
- Clipboard images are bound to the current submission with `[image #N]` placeholders; deleting a placeholder
  discards it, and unsent attachments are never carried silently into the next message.

## Steer, model switching, and roles

- While a turn runs, entering `/steer <text>` injects the text into the current turn as a real user message at
  a safe boundary; steer text not delivered before the turn ends returns to the input box with a `/steer ` prefix.
  An idle `/steer` is sent as a normal message with pending attachments. Steer is held in process only and is not
  persisted.
- `/model` selects among enabled model candidates loaded at startup, then the reasoning effort, and confirms;
  `/effort [value]` adjusts only the current model's effort. Settings are not reread, models are not discovered
  over the network, and no billable probes are sent; protocol-suggested options are not guaranteed to be
  accepted remotely.
- Switching keeps the session and tool state, applies only to the current process, and resets to the startup
  configuration on restart. Running subagents keep their model.
- If the main model or summarizer rejects an eligible parameter before any delta, adjust `/effort` on the same
  model and run `/resume` explicitly. Authentication, rate-limit, and network errors are not treated as effort
  errors, and completed tools are not replayed automatically.
- New `--prompt NAME`, `--list-prompts`, and `prompts` configuration, with bundled `security` and
  `intelligence`; `react` stays the default. Listing does not start a model session; unknown names or broken
  custom files fail explicitly.
- A custom persona replaces the whole default role text, including safety guidance; the fixed identity and
  framework contract remain, and program permission mechanisms are unaffected. Explorers do not inherit the main
  persona.

## Python SDK

- Introduces `ClientConfig` and `TurnResult`, with `Client.stream()` / `resume_stream()`, async approval and
  question callbacks, `request_stop()`, per-run timeouts, `history()`, `save_run()`, `load_run()`, `resume()`,
  and `new_run()`.
- `TurnResult` messages/tool_calls/artifacts/usage are per-run increments; use `history()` for the cumulative
  visible history. It includes finish_reason, turn_id, duration_ms, can_resume, returned_steers, and structured
  error information.
- Streams use `async with` and a single consumer; `text_reset` retracts text from a failed attempt, and
  `message_completed` is a full replacement value. Buffers above 1024 events or 8 MiB stop explicitly with an
  error instead of dropping events silently.
- Without an approver, tools are denied and the run stops; `on_denied="continue"` requires a finite max_steps
  or timeout. Exceptions in approval/question callbacks never allow a tool. The SDK default is still `host` +
  `manual`, not an automatically enabled OS sandbox.
- Execution errors raise `AustereExecutionError` with partial_result; streams deliver the error terminal state
  before propagating the exception. Timeouts include interaction waits but not Client startup; stopping or timing
  out does not undo side effects.
- New in-run capabilities: `steer()` (returns `SteerResult`; streams emit `UserSteered`), synchronous `status()`
  (`ClientStatus`), structured `HostContext` carried with messages, and `notify()` with pull-based idle wake-ups
  (`wait_for_wake()` / `wake()` / `wake_stream()`).
- Plan mode is open to embedders: `ClientConfig.auto_plan`, `review_plans_in_auto`, and `exit_plan_mode()`.
- Background work: `ClientConfig.background_explore` and `reminders`, `background_tasks()` /
  `kill_background_task()`, and the `BackgroundTaskStarted` / `BackgroundTaskFinished` events.
- Models and recovery: `models()`, `reasoning_options()`, `set_model()`, and `rollback_recovery()` /
  `retry_rollback()` / `abandon_rollback()`.
- `ClientConfig.home`, `memory_root`, and `skills_dirs` relocate runs, memory, and global skills without moving
  the configuration file. All of these additions are incremental; no interface described in the 0.8 notes was
  removed.
- Hardened MCP resource lifecycle, tool record correlation across resume rounds, and failed-batch recovery;
  closing a Client releases its wake listener.

## Austere Host

- New `austere-host` (or `python -m austere.host`): a terminal-less process that carries one SDK session over
  stdio as JSON-RPC 2.0, one JSON object per line; hosts start one process per session. stdout carries protocol
  data only; logs and library output go to stderr.
- On startup it emits `host.ready` with the protocol version and capabilities. The current protocol version is
  `1`; new methods or optional fields do not bump it.
- Covers turn commands and events, approval/question bridging, steer, notifications and automatic wake-ups,
  background tasks, plans, model switching, and rollback recovery commands.
- Under output backlog it degrades to keeping a tail instead of stopping the turn; thresholds are adjustable with
  the `--output-*-kib` options.
- `austere/host/protocol.ts` is generated from the Python protocol definition and ships in the wheel; see
  `doc/host_example.ts` for an integration example. The protocol contract is in
  [Host protocol](../../doc/host_protocol.md) (Chinese).

## Context and runtime reliability

- A unified summary path replaces tool-result eviction; the main model and the summarizer share the same
  effective context prefix, and compaction no longer strips project instructions or swaps personas. A failed
  summary commits nothing and deletes no history.
- Automatic compaction is bounded by both the ratio threshold and at least 40k tokens of headroom; the summarizer
  makes at most one corrective retry.
- Context estimates are calibrated against provider-reported usage without double-counting reasoning text, and
  context usage refreshes after compaction.
- User-role history writes go through a single injection entry point, and steer, notification, and wake turns
  share the same turn-opening steps.
- Plan state is carried by durable state and deduplicated reminders, keeping tool schemas and the prompt prefix
  stable; crash recovery keeps completed batch control and does not blindly retry tools that started without a
  reliable result.
- Fixed rollback concurrency races, background task end attribution and duplicate reports, and retry state for
  subagent kills.
- Startup loads provider and MCP SDKs lazily and batches index state reads, reducing cold-start cost; submit echo
  latency stays flat on long contexts.

## Tools, resources, and background work

- `read_file` recognizes PNG/JPEG/GIF/WebP up to 10 MiB per image; with explicit `vision=true` on the main model
  the image becomes visual input, otherwise only metadata is returned.
- `web_fetch` answers self-contained questions with an isolated reader that does not inherit the main session's
  history, tools, memory, or project instructions. Page material is cached per run and reusable after resume;
  answers are not cached. Local, intranet, and public HTTP(S) are supported, following same-host redirects only;
  PDFs, images, and local files are unsupported. Network access is not a strict SSRF isolation boundary.
- New `reminder_create` / `reminder_list` / `reminder_cancel`, available only in interactive TTYs with auto-wake
  enabled. Reminders are not a durable scheduler and do not authorize follow-up actions; exit, clear, load, and
  rollback invalidate them, and resume does not rebuild them.
- Explore delegation is scoped to fact and evidence gathering; final review, diagnosis, and design judgments stay
  with the main agent. Read-only subagents no longer receive `shell_output`.
- Out-of-workspace `update_file` keeps the reviewed diff in the UI and in replay; the result is still untracked
  and not rollback-capable.
- Foreground bash output is read through a separate handle, and live tool output deltas are byte-bounded.

## Windows

- Shells start in isolated UTF-8 consoles without rewriting commands or loading profiles; invalid UTF-8 is
  reported while keeping process status and raw logs.
- Persisted output keeps its UTF-8 bytes and line endings; terminal input keeps modifiers such as Shift+Enter,
  modified navigation and function keys, and native mouse drag-to-copy is restored.
- These fixes have source regressions and Windows automation, which is not acceptance on every physical terminal;
  remaining limits are recorded in each entry of the [issue records](../../doc/issues/README.md) (Chinese).

## Built-in skills and documentation

- New `research-graph`: portable standard-library scripts maintain evidence, hypotheses, and investigation tasks,
  with bounded counterfactual and conditional scenario computation and JSON/Markdown/Mermaid/HTML output. Research
  graphs do not take part in session `/rollback`.
- New `chrome-screenshot`: checks local files or loopback services with Playwright's managed Chromium; Google Chrome
  is no longer required. Browser downloads need approval and use a persistent cache; Linux system dependencies
  are installed manually by the user. A static screenshot does not verify interaction.
- New `humanizer` (Chinese, English, and mixed-language polishing) and `minimax-tts` (MiniMax text-to-speech;
  requires the corresponding credentials).
- New `austere://skills/<name>/...` skill resource reads, with bundled skill scripts, references, and reader assets.
- New continuously maintained user guide, SDK examples, Host protocol, research graph documentation, and
  `doc/issues/` problem records; older guides remain as historical snapshots.

## Architecture

- Import direction between `core`, `app`, `api`, `tui`, and `host` is enforced by an AST test; the TUI reaches the
  kernel only through `austere.app`.
- `AgentRuntimeV2` is split into owned runtime services, the CLI and headless factory share one assembly path, and
  the REPL and TUI share one slash-command catalog.
- app imports only names declared by core package entries. These are internal restructurings; the public SDK is
  defined by the `austere` / `austere.api` exports.

## Build and release

- Source still requires Python ≥ 3.12. The default build is a pure Python wheel (`py3-none-any`); `--cython` or
  `AUSTERE_BUILD_CYTHON=1` builds a CPython 3.12 / Linux x86_64 (manylinux_2_28) compiled wheel.
- Local builds and CI install the wheel into a clean environment and run runtime checks covering key paths such as
  the SDK adapters, MCP, and the Host subprocess.
- Versions are `major.minor.YYMMDD`; the tag pipeline checks that the tag matches the project version and that
  the corresponding release notes directory exists.
- The project is released under the MIT license, and the license file ships with the package.

## Known issues

- Supplementary-plane characters (such as some emoji) typed into a Windows terminal may not have their UTF-16
  surrogate pairs combined, causing a UTF-8 encoding failure on submit. See the
  [issue record](../../doc/issues/open/2026-10-17-windows_input_surrogate_pairs.md) (Chinese).
- Physical terminals, client clipboards, SSH/tmux chains, and Windows terminal combinations cannot be fully proven
  by simulated tests; when behavior differs, report the specific terminal and chain against the
  [TUI contract](../../doc/tui_contract.md) (Chinese).
