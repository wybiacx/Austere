# Austere v0.8.0 Changelog

Status: release preparation; not yet released. The release date and platform artifacts are pending.

> 0.8 was never released on its own; its content is included in [v0.9.0](../v0.9.0/changelog.md). This file is kept as a historical snapshot.

This release covers changes since `v0.7.0` (2026-08-15). The feature comparison ends at
`master` commit `f5f03b23`: 78 commits and 538 changed files. The subsequent release preparation
updates the project version to `0.8.0`.

[中文](changelog.zh.md) · [0.8.0 user guide and upgrade instructions](user_guide.md) (Chinese)

## Read before upgrading

- **Saved sessions are incompatible.** The snapshot schema changes from v5 to v6. Version 0.8.0 explicitly
  rejects v0.7.0 v5 sessions, with no automatic migration. Stop the relevant processes and back up persistent
  data before upgrading. Keep a separate 0.7.0 environment and data copy if old sessions are still needed.
  Changing the schema number is not a migration; a backup usable by the old version is not directly loadable by the new one.
- **The Python SDK has breaking changes.** Flat configuration keywords on `ask` / `Client` move into
  `ClientConfig`; `AskResult` becomes `TurnResult`, and `SDKStatus` becomes `TurnStatus`.
  Update old calls and imports; see the [migration examples](user_guide.md#sdk-migration).
- **Compaction behavior changes.** Tool-result eviction and `/compact force` are removed. Use the
  argument-free `/compact` for summary compaction. With automatic compaction enabled, a positive effective
  `token_budget` must exceed 40,000, and `compact_threshold` must be finite and in `(0, 1]`.
  Setting `token_budget <= 0` disables automatic triggering, not the provider's actual context-window limit.
- **The `web_fetch` interface changes.** Instead of returning webpage Markdown, it answers questions through
  `web_fetch(query, url)`. The former `max_chars` / `timeout` / `follow_redirects` tool parameters are no longer
  in its public schema. Configure the reading service in the `web_fetch` section of `setting.json`;
  answering uses a separate reader-model call.
- **Plan mode is no longer an additional read-only tool boundary.** Planning retains configured tools and
  ordinary approval, path policies, and sandboxing instead of switching to the old planner profile and
  read-only allowlist. A draft does not authorize implementation. Submitting a plan requires review in
  `manual` / `auto_edits`, but `auto` approves automatically; plan mode is not an unconditional human-review gate.

## Highlights

- A full-screen terminal UI with scrollable history, cross-screen selection/copying, and Ctrl+O tool details.
- In-session `/model` and `/effort` switching, custom personas, and bundled persona presets.
- SDK streaming events, asynchronous approval/questions, stop/timeout, and session lifecycle APIs.
- Bounded summary compaction and provider-usage calibration, preserving stable prompt prefixes during planning and compaction.
- Image reading, cached webpage question answering, session reminders, and the `research-graph` / `chrome-screenshot` skills.

## Full-screen TUI and interaction

- Use a full-screen alternate screen when stdin/stdout are TTYs and TERM is not dumb; retain text output otherwise.
  Scroll with the mouse wheel, PageUp/PageDown, or Ctrl+Home/Ctrl+End. Incoming content does not steal the viewport
  while the user is reading earlier history.
- Place live tool activity in scrollable history. Ctrl+O switches between summaries and details, including
  complete tool results, background-output status, and on-demand paging. Failed output persistence or unavailable
  details are reported explicitly; a truncated chat preview is not presented as the complete result.
- Support cross-screen drag selection and automatic copying of visible text on release. Local sessions use the
  system clipboard; SSH sends OSC 52 requests with tmux/screen chain configuration. `copy request sent` does not
  prove that the client accepted the clipboard request.
- Keep approval, questions, model selection, and rollback within the same full-screen session. Approval panels
  adapt to content and terminal size, preserve borders while scrolling, and improve long-command, file-preview,
  and complete-review-content presentation.
- Preserve ANSI output styles and improve Markdown wrapping, spacing, and tool-result layout. Clear, resume,
  and rollback replace the displayed conversation rather than leaving a stale view of session state.
- Support Shift+Enter in the main input when the terminal chain supplies a distinct encoding and negotiation
  succeeds. Ctrl+J remains the fallback; physical Shift+Enter is not guaranteed across all terminals, SSH chains,
  or Windows combinations.
- Bind pasted images to the current submission through `[image #N]` placeholders. Removing a placeholder discards
  that image; unsent attachments do not silently move into the next message.

## Model switching and personas

- `/model` selects an enabled, startup-loaded model and reasoning option with confirmation; `/effort [value]`
  changes only the current model's reasoning setting. Neither reloads settings, discovers models online, nor
  sends billable probes. Protocol-suggested options do not guarantee provider acceptance.
- Switching preserves session and tool state and lasts only for the current process; restarting uses startup
  configuration again. Running subagents retain their model. Future subagents that inherit the main model do
  not inherit its temporary effort override.
- Eligible structured parameter rejections before any delta from the main model or summary can be repaired
  with a same-model `/effort` change followed by explicit `/resume`. Authentication, rate-limit, and network
  failures are not all labeled effort errors, and completed tools are not automatically replayed.
- Add `--prompt NAME`, `--list-prompts`, and `prompts` settings. Ship `security` and `intelligence` alongside the
  default `react`. Listing does not start a model session; unknown names or broken custom files fail explicitly.
- A custom persona replaces the default persona text, including safety guidance. Fixed identity and framework
  contracts remain, and programmatic permissions do not change. Include confidentiality and risky-action
  guidance explicitly when needed. The explorer does not inherit the main persona.

## Python SDK

- Introduce `ClientConfig` and `TurnResult`, `Client.stream()` / `resume_stream()`, asynchronous approval/question
  callbacks, `request_stop()`, per-execution timeout, `history()`, `save_run()`, `load_run()`, `resume()`, and `new_run()`.
- `TurnResult` messages/tool_calls/artifacts/usage cover the current execution; `history()` supplies cumulative
  visible history. Add finish_reason, turn_id, duration_ms, can_resume, and structured error information.
- Streams require `async with` and one consumer. `text_reset` retracts text from a failed attempt;
  `message_completed` supplies a complete replacement. Exceeding 1024 buffered events or 8 MiB stops with an
  explicit error rather than silently dropping events.
- Missing approval callbacks deny and stop by default. `on_denied="continue"` requires finite max_steps or a
  timeout; cancellation and unanswered questions still stop. Callback errors do not approve tools.
  SDK defaults remain `host` + `manual`, not automatic OS sandboxing.
- Execution failures carry a partial_result through `AustereExecutionError`. Streams deliver the error terminal
  result before propagating the exception. Timeout includes interaction waits but not Client startup;
  stopping or timing out does not undo side effects.
- Harden MCP resource lifecycle, tool-record association across resumed executions, and failed-batch recovery.
  `load_run()` loads an explicit run ID without executing; can_resume determines whether execution can continue.

## Context and runtime reliability

- Replace tool-result eviction with a unified summary path. Main-model and summary requests share the effective
  context prefix; compaction no longer removes project instructions or switches personas. Preserve native
  generation settings, and do not commit a new summary or delete original history when compaction fails.
- Automatic compaction observes both the ratio threshold and at least 40k tokens of headroom. Summary generation
  allows at most one corrective retry rather than splitting input, retrying indefinitely, or silently falling back
  to a smaller window to hide capacity failures.
- Calibrate context estimates against provider-reported usage, avoid double-counting reasoning text, and refresh
  displayed context usage after compaction.
- Improve Responses wire-field serialization, compatible reasoning-history retention, interruption/recovery,
  and boundary error handling.
- Carry plan state through persistent state and deduplicated reminders while keeping tool schemas and prompt
  prefixes stable. Crash recovery preserves completed batch controls and does not blindly retry started tools
  whose outcomes are unknown.

## Tools, resources, and background work

- `read_file` recognizes PNG/JPEG/GIF/WebP up to 10 MiB per image. With explicit main-model `vision=true`, images
  become vision input; otherwise the tool returns metadata only. Harden image content and artifact recovery paths.
- `web_fetch` answers self-contained questions with an isolated reader that does not inherit the main session's
  history, tools, memory, or project instructions. Page material is cached per run and reused after recovery;
  answers are not cached, so each question receives a separate answer. A cache without TTL is not a fresh fetch
  on every question. Preserve limitations when long-page reading is incomplete.
- Allow local, intranet, and public HTTP(S) hosts while preserving the original scheme. Follow only same-host
  redirects; another host requires an explicit fetch. PDFs, images, and local files are unsupported.
  Network access is not a strict SSRF isolation boundary.
- Add `reminder_create` / `reminder_list` / `reminder_cancel`, available only in interactive TTY sessions with
  auto-wake enabled. Support one-shot and finite repetition; retain at most one pending notice while busy,
  without replaying missed intervals or guaranteeing exact-time execution.
- Reminders are not a persistent scheduler or authorization for subsequent actions. Stop preserves them;
  exit, clear, load, and rollback invalidate them, and recovery does not recreate timers.
- Restrict explore delegation to factual evidence collection. The main agent remains responsible for final
  review, diagnosis, and design judgments rather than treating a subagent summary as a verdict.

## Bundled skills and documentation

- Add `research-graph`: portable standard-library scripts for evidence, hypotheses, and investigation tasks,
  round-based investigations, finite counterfactuals, and conditional scenarios, with JSON/Markdown/Mermaid/HTML
  output. Research graphs are not new production tools or a public SDK and do not participate in session `/rollback`.
- Add `chrome-screenshot`: Playwright plus installed Google Chrome for local files or loopback services, using
  an isolated browser context without reusing daily login state. The `browser` extra is optional; the skill does
  not automatically download or replace browsers. Static viewport screenshots do not verify interaction,
  animation, or full-page scrolling.
- Add `austere://skills/<name>/...` resource reads and bundle skill scripts, references, and viewer assets.
- Add a maintained current user guide, SDK examples, and research-graph documentation; reorganize configuration
  and developer references while retaining old guides as historical snapshots.

## Build and release boundaries

- Source requirements remain Python ≥ 3.12. Releases still use Cython platform wheels, not pure Python wheels.
  Current CI builds only CPython 3.12 / Linux x86_64; this does not establish coverage of other platforms or ABIs.
- Constrain Cython to `>=3,<3.3`, and include persona Markdown and portable skill resources in package data.
  `__init__.py`, top-level entry points, and skill scripts have explicit source-preservation rules; not every
  Python file is compiled.
- Add clean-environment, installed-wheel runtime smoke checks to local builds and CI, exercising compiled paths.
  Source pytest results do not replace artifact validation.
- This preparation does not build wheels, commit, tag, push, or upload. Target-platform builds, real-terminal
  checks, a release date, and separate authorization for publication remain pending. See the
  [verification commands and checklist](user_guide.md#release-checklist).
