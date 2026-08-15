# Austere v0.7.0 Changelog

Release date: 2026-08-15

This release includes changes since `v0.6.0` and updates release metadata to `v0.7.0`.

## Highlights

- Added the `explore` tool: a **read-only exploration subagent** that reuses the full headless runtime with a read-only tool surface and no human channel, returning conclusions instead of raw file contents. On an interactive tty it spawns in the background by default, runs several explorations in parallel, persists answers under `austere://subagent/<task-id>.md`, and push-notifies the main agent on completion.
- Made background work first-class: background bash/shell task exits are **push-notified** (no polling), an idle REPL agent is woken automatically (`--no-auto-wake` opts out), and background tasks appear as focusable **status-row chips** with a keyboard-driven panel that can kill a task (`x` twice).
- Added a **tool-result eviction tier** to context management: oversized stale tool results are stubbed out of the context projection through durable eviction markers, and `/compact` now runs tiered (evict first, LLM compaction only if still over threshold; `/compact force` keeps the old behavior).
- Reworked LLM stream retries into a single decision point with a **tiered backoff schedule**, `Retry-After` support, mid-stream restart, and the configurable `retry_delays` runtime knob.
- **Simplified approval modes from four to three**: `manual` → `auto_edits` → `auto`. `fs_auto` and `fs_auto_safety` are gone; `auto_edits` is the only tier that runs the LLM safety review, and `manual` sends every approval-worthy command to the human.
- Rebuilt `austere/tui/` around a three-peer token layer (`theme.py` / `keys.py` / `messages/`) with an externalized copy catalog, a render snapshot baseline facility, and structural meta-tests — plus a redesigned banner, context gauge, and live region.
- Added a GitLab CI pipeline that gates wheel packaging, and reorganized the test suite to mirror the source package boundaries.

## Exploration Subagents

- Added the `explore` tool (`READS_FS`, category `subagent`) taking `task`, `expected_output`, and `task_summary` (a display-only label that never reaches the subagent). The subagent runs a full headless runtime narrowed to a `SAFE` / `READS_FS` surface — it can read files, grep, and list directories, but cannot write, run commands, reach the network, ask the user, or spawn further subagents (nesting is capped structurally).
- Subagents run on a resident `explorer` prompt profile over an environment + AGENTS.md instruction bundle plus only the read/git guidance their own listing implies: no memory, skills, or task tools. Approval-requiring calls are auto-denied and flow back as observations, so one denial never kills the sub-run.
- Background spawning is frontend-gated by `subagent_background`, ON only for the interactive tty CLI (headless / SDK / piped stdin stay synchronous, with `HeadlessRuntimeConfig.subagent_background` as the only embedder opt-in). When on, `run_in_background` defaults to true, spawns run as asyncio tasks in a fresh context, and completion reuses the background notification discipline — including delivery during plan mode.
- Answers are persisted read-only under `austere://subagent/<task-id>.md` (both background and synchronous spawns) and survive compaction, so a result that leaves the context can be re-read instead of re-explored. Completion notifications inline up to 2048 characters / 15 lines and otherwise link the URI.
- Added `subagent_kill` (owner-checked, planner-unlisted) for the model, and the status-row panel's `x`×2 for the user. A user stop never kills background subagents; tasks do not survive resume, and orphaned tasks are reconciled into a one-shot lost-task notice.
- Wall-clock is the only spawn-level budget: `subagent.timeout_seconds` (default 1200) and `subagent.max_concurrent` (default 8, background only). The subagent-specific `max_steps` knob was removed — step count proved a poor cost proxy — and two one-shot wind-down reminders fire at 75% / 90% of the budget. A timed-out subagent still returns partial findings with its explored footprint and an honest status.
- Added the `subagent` section to `setting.json` (`provider`, `model`, `timeout_seconds`, `max_concurrent`); model selection falls back to the main session's, and key resolution is lazy so a missing key never blocks startup.

## Background Tasks And REPL Interaction

- Background bash/shell exits now push-notify the model through a single drain source and one reminder builder, feeding every delivery path (turn start, tool batch, wake turn); the notification is a durable event, so replay and resume keep it.
- An idle REPL agent is woken by a background exit so completions are not stuck behind the next user message; `--no-auto-wake` disables the wake and lets notifications ride the next turn instead.
- Added a blocking `wait` parameter (seconds, capped at 120) to `bash_output` / `shell_output`, for the case where a backgrounded result becomes necessary. A cancelled read stays a no-op on task state.
- Added user-initiated kill for background tasks: the status-row panel arms on the first `x` and kills on the second. The residual log is persisted to `austere://tool-output/` and a one-shot notice tells the model the task was killed by the user; model-side kills stay silent (the model already knows), and already-exited tasks refuse the kill and keep their completion notification.
- Added status-row chips for background work with keyboard navigation: `↓` focuses the first chip, `←` / `→` cycle, `Enter` expands a modal panel (`↑↓` / `jk` select, `1`-`9` jump, `x`×2 kill), `Esc` returns. Display is a pure peek: glancing at a task never consumes output or swallows a notification, and the input caret is hidden while a chip holds focus.
- A second idle `Ctrl+C` now confirms exit (the first clears the input line and arms the confirmation); during a turn `Ctrl+C` stops the turn.
- Double `Esc` while idle triggers `/rollback`, and a successful rollback prefills the rolled-back user input back into the prompt so it can be edited and resent.

## Context And Compaction

- Added tool-result eviction (microcompaction): eligible tool results (≥ 2000 characters of result text) are replaced in the context projection with a deterministic stub that keeps the tool call, status, and a retrieval path (`read_file` on the persisted URI when there is one). History, journal, replay, and rollback keep the full data.
- Eviction is recorded as durable `EVICTION` history markers with an explicit floor item id, written by exactly two producers — the gate/engine node boundary and `/compact`'s first tier — and applied only through `apply_evictions` in a context projection.
- Automatic eviction uses a hysteresis watermark (evict down to 50% of the compaction trigger) and exempts the recent tail (the last 25% of the token budget), so the working set of the current turn is never stubbed.
- `/compact` is now tiered: it first evicts every eligible stale tool result, then runs LLM compaction only if the context is still over the trigger (otherwise it reports and skips, still checkpointing the run). `/compact force` skips the tier and compacts in full.
- The turn-finished marker is persisted and replayed on resume / rollback, and semantic replay is preserved when only a background notification remains in a turn.
- Renamed system reminders to **runtime reminders** (`<runtime-reminder>` envelope, `runtime_reminder` metadata key). The name collided with other agents' system-prompt conventions and misdescribed what they are: runtime-injected conversation messages. The serialized key changes without a legacy fallback.

## LLM Reliability

- Stream retry/restart/pause decisions now live solely in `generate_stream_with_retries`; providers only normalize in-band stream errors. The built-in backoff schedule is `1, 2, 5, 5, 15, 15, 15, 30, 30` seconds (9 retries / 10 attempts) — the schedule length *is* the retry budget.
- A `Retry-After` header wins over the schedule (delta-seconds and HTTP-date, capped at 60s). Retries after the first delta discard and restart the stream, emitting a `retry_reset` chunk that delta-accumulating nodes must honor; `LLM_RETRYING` is a durable event and replay drops the discarded deltas.
- Added the `retry_delays` runtime knob (positive finite seconds; `setting.json` provider `defaults` / model level, or an explicit SDK argument — there is no CLI flag).
- Guarded the REPL wake turn so a failed turn can no longer take down the process, and aligned the resume menu with the runs that are actually loadable.
- Added per-node timings (`count` / `total` / `avg` / `max` per node) to `/stats` for run profiling.

## Tools

- Git tools gained scouting modes and context economy: `stat=true` on `git_diff` (numstat summary) and `git_show` (metadata + histogram, no patch), `include_body` on `git_log` defaulting to false, automatic degradation of oversized output to a file-level summary with a surface-neutral re-query notice, and `max_count` capped at 100.
- An out-of-workspace `repo_path` on any git tool escalates to `DANGEROUS` (human approval), sharing the containment primitives with the filesystem tools; subagent runtimes additionally confine the discovered git root to the workspace so nested workspaces cannot walk up.
- `web_fetch` is now bounded by a total wall-clock deadline (3× the per-operation timeout, clamped to 30–90s) covering redirects, slow-drip body reads, and the start of extraction, instead of only per-socket timeouts.
- Backgrounding guidance for bash is now gated on result dependence rather than command category: if you need the result to continue, run it in the foreground with a generous timeout.
- Read/search guidance now prefers the dedicated filesystem and git tools but names an explicit shell escape hatch (multi-line patterns, exhaustive enumeration beyond result caps, discovery by mtime/size, non-UTF-8 content).
- A bare `wc` is now classified as a read-only bash prefix and skips approval; content-reading commands (`cat` / `rg` / `grep`) deliberately stay out of the map so they cannot bypass the filesystem tools' out-of-scope gate.
- Tool-result channels stay distinct: `display_diff` / `display_metadata` are UI-only and dropped from the LLM projection, while `provider_metadata` is projected.

## Approval

- Approval modes are now three: `manual` → `auto_edits` → `auto` (Shift+Tab / `/approval` cycles them). `auto_edits` auto-approves filesystem reads and writes and is the **only** tier that runs the LLM safety review; `auto` auto-approves everything that needs approval (except `USER_INPUT` tools).
- `manual` no longer calls the reviewer model: every command that reaches the approval gate and is not a user-remembered bash prefix goes to the human. Remembered prefixes are allowed in every mode, and the hard DENY blocklist still rejects before approval everywhere.
- The safety review picks a host or sandbox-narrowed profile depending on whether the command is actually sandbox-confined, and its prompts now judge out-of-workspace reads (including `../` or a prior `cd`), credential files (`~/.ssh`, `~/.aws`, private keys, `.env`), and environment dumps as at least `uncertain` — command output reaches the model and the LLM provider, so even a read is data exposure.
- Reviewer failure, timeout, or unparsable output still degrades to manual approval and never auto-approves. The review is a friction reducer, not a security boundary.

## Python SDK

- `SDKUsage` gained `cache_hit_tokens`, `cache_miss_tokens`, and `cache_write_tokens`, normalized across provider spellings (with cache-miss derived when a provider does not report it).
- Added the public `result_from_run` helper, shared by the SDK success path and app-layer embedders that need partial results from a run whose execution raised.
- `ask` / `Client` now accept `compact_threshold` and `retry_delays`.

## TUI

- Rebuilt the package around a three-peer token layer — `theme.py` (colors, glyphs, separators), `keys.py` (key spellings and their bindings), and `messages/` (copy) — with `blocks/` `layout/` `markdown/` `messages/` `tools/` as pure renderable producers, a single block construction point in `blocks/result.py`, and a stateful layer split into stream / live / controls.
- User-visible strings moved into `austere/tui/messages/<locale>/`; the render layer holds keys, and `layout/counting.py` + `layout/text.py` own the plural / tense / duration / truncation rules. Ships `en` plus a partially translated `zh_CN` catalog; the locale knob is decided but **not wired** (`resolve_locale(None)` always returns `en`).
- The console no longer parses Rich markup: a bare `str` is data, so `[...]` prints literally instead of being eaten as a style tag.
- Redesigned the startup banner (two fixed hints plus one rotating hint, flush-left, accent rule) and normalized all key names to lowercase (`esc`, `ctrl+j`, `shift+tab`, `alt+v`).
- Redesigned the context gauge into a continuous `━`/`─` bar with a percentage and three-level coloring, refreshed live during a turn instead of only at turn boundaries, and degrading to a bare percentage (then nothing) on narrow terminals.
- The live region now says what a tool is doing and for how long: a pulsing `●` with the tool name, the running command, its own elapsed time, and the output tail, above a `Working · 12s · esc stop` spinner line.
- The `ask_user_question` wizard's custom-answer field gained the input box's editing keys (Home/End, word motion and deletion, `Ctrl+K` / `Ctrl+U`), and multi-line pastes fold into one line with an explicit notice instead of being truncated at the first newline.
- Unified the glyph and gutter grammar across tool blocks (command → `⎿` output, `│` for arguments and diffs), colored turn-end markers by outcome, kept failure bodies readable (red only on the header and the left rule), rendered explore/subagent blocks in the merged-block grammar, and separated bulleted one-line tool blocks from compact lines.
- Fixed the turn boundary so it no longer destroys scrollback and session state, capped `write_file` result previews without hiding the written side, and repaired a batch of palette, spacing, and wrapped-option layout defects.
- `/rollback` no longer leaves its output in scrollback: the preview moved into the scope menu's transient header, a conversation-only rollback stays silent on success (the reprinted transcript is the receipt) while a file restore still prints one line, conflict rows are never truncated, and a blocked rollback names the conflicting files `--force` would overwrite.
- Added a render snapshot baseline facility (`uv run python -m tests.helpers.tui_snapshot`) with coverage-conservation tests, plus structural meta-tests that guard the documented design invariants.

## Documentation, Build, And Tests

- Consolidated the always-injected agent documentation into `AGENTS.md` and added `doc/tui_contract.md`, `doc/test_suite_layout.md`, and `doc/gitlab_ci.md`; rewrote `doc/prompt_governance.md` and realigned the reference, architecture, and frontend docs with the code.
- Added `doc/notes/` as a **non-authoritative** archive (`proposed/` / `implemented/` / `archived/`) for design notes and landed plans — the compaction strategy and subagent design notes now live there — retired four one-off plan docs whose symbols no longer exist, and deleted the drifting `doc/v2_current_structure.md`.
- Slimmed `README.md` into a user entry point and split it by language (English `README.md` plus a new `README_ZH.md`); the dropped sections live in this release's user guide, `doc/agent_reference.md`, `doc/v2_architecture.md`, and `doc/setting_json/README.md`.
- Added a GitLab CI pipeline (`verify` → `build` → `release`) that gates wheel packaging, and `scripts/check_version_tag.py` to verify a release tag matches the packaged version. `build:wheel` runs automatically on tags only and is a manual job on merge requests, so a merge request touching packaging inputs (`setup.py`, package-data, bundled skill files) has to trigger it by hand.
- Reorganized `tests/` to mirror the source boundaries (`tests/core/<module>/`, `tests/app/`, `tests/api/`, `tests/tui/`, `tests/integration/`), split oversized test modules by behavior, and moved shared LLM helpers and playground scripts.
- Reformatted the codebase to the project line length of 120 and split `AgentRuntimeV2` / `app/runtime.py` into responsibility modules.

## Compatibility Notes

- Python 3.12 remains required.
- Release artifacts are still Cython platform wheels, not pure Python wheels.
- **Approval modes changed**: `fs_auto` and `fs_auto_safety` no longer exist. Use `auto_edits` (auto-approves filesystem reads/writes and safety-reviews commands) — SDK callers passing `approval="fs_auto"` / `"fs_auto_safety"` must update; `manual` and `auto` are unchanged in name.
- `manual` no longer runs the LLM safety review; if you relied on `fs_auto_safety`'s one-shot `safe` pass-through, switch to `auto_edits`.
- Runtime reminders replace system reminders, including the serialized metadata key, with no legacy fallback.
- The `subagent.max_steps` setting was removed; a leftover key is ignored without error. Use the general `max_steps` runtime knob under the subagent's own provider/model if you need a step cap.
- Background subagent spawning only happens where completion notifications are consumed: the interactive tty CLI. Headless / SDK / piped-stdin runs stay synchronous unless `HeadlessRuntimeConfig.subagent_background` is set; the public `Client` does not expose it.
- Background tasks (bash and subagent) never survive a resume; a resumed run reconciles orphaned subagent tasks into a one-shot notice.
- The default tool mode is unchanged: `sandbox` on Linux/macOS (degrading to `host` with no backend), `host` for SDK/headless. The sandbox still does not isolate the network.
- The run snapshot schema is unchanged; runs saved by v0.6.0 load without migration.
- Rollback still only precisely reverts first-party filesystem `write_file` and `update_file` workspace mutations.

## Recommended Verification

Before tagging and publishing:

```bash
uv run pytest
uv run ruff check .
uv run python scripts/check_version_tag.py v0.7.0
uv run python scripts/build_wheel.py --out-dir build/wheel-check
```
