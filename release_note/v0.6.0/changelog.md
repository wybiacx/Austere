# Austere v0.6.0 Changelog

Release date: 2026-07-19

This release includes changes since `v0.5.0` and updates release metadata to `v0.6.0`.

## Highlights

- Replaced the previous unshare sandbox with a workspace-writable OS sandbox (Seatbelt via `sandbox-exec` on macOS, bubblewrap on Linux) and made **sandbox the default tool mode**: with no `--tool-mode` flag the CLI prefers sandbox and degrades to host with an info line when no backend is available (Windows and other backend-less hosts).
- Made sandbox approvals capability-first: sandbox-aware safety review, gated out-of-workspace filesystem access, read-only git metadata inside the sandbox, configurable extra writable roots, and a per-call `sandbox=false` escape driven by the model.
- Reworked plan mode around per-session named plan files: `write_plan` / `update_plan` draft the file and the argumentless `exit_plan_mode` submits it, with the exit approval panel serving as the plan review.
- Added a system-reminder injection mechanism with built-in providers for tasks, interrupts, compaction, and crash recovery.
- Added Ctrl+V (and Windows Terminal-safe Alt+V) clipboard image paste as prompt attachments, including reading the Windows clipboard from WSL via interop.
- Shipped a built-in `code-review` skill and overhauled TUI rendering into a consistent ⏺/⎿ block system.

## Sandbox

- Replaced the unshare-based sandbox with an OS sandbox that keeps the workspace roots plus the per-call runtime dir, `/tmp`, and `/var/tmp` writable while the rest of the filesystem stays readable but not writable (macOS also opens the per-user Darwin temp/cache dirs the toolchain hardcodes).
- The CLI default is now implicit sandbox: startup prefers `sandbox` when a backend is available and degrades to `host` with an info line otherwise. An explicit `--tool-mode sandbox` on a backend-less host stays fail-closed instead of degrading. The SDK/headless default is unchanged (`host`).
- Sandbox-aware approvals: a first-party bash/shell command that is actually sandbox-confined is reviewed with a narrowed safety profile (local edits/tests/builds and locked-dep reinstall are `safe`; new-package install, git state changes, out-of-workspace/`/tmp` deletes, in-bounds mass destruction, and off-machine exfiltration stay `uncertain`/`dangerous`); everything else uses the stricter host profile.
- Made git metadata read-only inside the writable workspace roots so `git init` / `git clone` into the workspace and writes to discovered `.git` paths fail in-sandbox; a workspace whose `.git` is a symlink fails closed on backends that cannot protect it by path pattern.
- Added configurable extra writable roots via setting.json `sandbox.writable` and `--sandbox-writable`, validated fail-closed at configure time (existing directories only, hard deny-list around HOME/`/etc`/`~/.ssh`/`~/.aws`/`~/.gnupg`, plus TOCTOU guards against nested and workspace-containing roots).
- Added a per-call `sandbox=false` escape (DANGEROUS, manual approval) to run a single command on the host when the operation genuinely needs host access; sandboxed foreground failures whose output matches a write-denial signature return a `[sandbox hint]` so the model re-issues the command through the normal approval path.
- Uses a read-real, write-sandbox HOME policy: `HOME` stays at the real home so tools read the user's real config/identity while the OS sandbox denies writes under it; only write-hot caches and `TMPDIR` are redirected into the writable runtime dir.
- Removed bash tool rlimits that broke real workloads, and re-resolve runtime instructions for the current host on resume and rollback.

## Plan Mode

- Collapsed the plan-mode subgraph into a persistent ReAct plan-state flag and reworked the interaction around per-session named plan files under `austere://plans/`.
- A planning session drafts through `write_plan(content, name?)` / `update_plan(old_string, new_string, replace_all)` and submits with the argumentless `exit_plan_mode()`: the exit approval panel shows the plan file's current content and its approval IS the plan review.
- The session plan-file pointer, reset on every activation and set only by a successful `write_plan`, guarantees stale content can never be submitted or previewed before the current session writes a plan.
- Excluded the task tools from plan mode's read-only surface, quieted plan drafting to one status line per revision, and render the approved plan at exit.
- Hardened the plan-mode system prompt with the shared safety and truth layers, and nudge plan execution with a system reminder after an approved exit.

## Runtime And Context

- Added a system-reminder injection mechanism with built-in providers for tasks, interrupts, compaction, and crash recovery.
- Hardened compaction against transcript-embedded instructions.
- Keep historical images in the context projection for prompt-cache prefix stability, bounded by a capped per-image context-cost estimate and a raw byte budget that strips oldest-first when exceeded.

## Tools

- Hid the tool diff from the LLM behind a persisted `display_diff` channel, so the diff still renders live and on replay but no longer adds noise to the model projection.
- Hardened filesystem write handling (atomic writes, git-metadata write escalation) and disambiguated tool names in policy denials.
- Added `git_log` range queries via `from_ref` / `to_ref`.
- Removed the `preview_update_file` tool.

## Skills

- Shipped a built-in `code-review` skill that reviews the working diff for correctness bugs and simplification/efficiency cleanups.

## TUI And UX

- Added Ctrl+V clipboard image paste as prompt attachments, including reading the Windows clipboard from WSL via interop. On Windows, added Alt+V as a Windows Terminal-safe shortcut alongside Ctrl+V and support for raw PNG, drawing bitmap, WinForms, and WPF image fallbacks.
- Reworked transcript rendering into a consistent ⏺/⎿ block system: execution output as a command→⎿ tree with a status bullet, bash command and output merged into one block, read-only calls folded into a live overlay and summary, and background task companion tools compressed to one block.
- Reworked `ask_user_question` into a live multi-question wizard, and further improved it to wrap and align long question content, keep active choices and the custom-input cursor visible, and advance single custom answers. Gave `web_search` / `web_fetch` the bash-style block with live output and approval.
- Reworked plan-mode blocks into ⏺/⎿ with quiet feedback records, aligned the exit-plan approval bullets with the far-left output gutter, and used fixed-width task markers while preserving the completed strike-through. Reworked the live task panel layout and ordering, and restyled the persistent status row.
- Marked each assistant text segment's first line with a ⏺ bullet, quieted successful tool echoes while keeping errors loud, dropped redundant tool-name prefixes, filled mixed CJK/ASCII markdown lines to terminal width, and wrapped CJK user history naturally while preserving full-width highlighting across wrapped rows.
- Replaced the U+23FA recording glyph with the portable U+25CF black circle for the response bullet.

## Documentation

- Realigned the reference docs with current runtime behavior, synced the sandbox architecture boundaries / git-metadata guidance / plan result display contracts, and redrew the README demo SVG to match the real TUI rendering.
- Refined communication guidance.

## Compatibility Notes

- Python 3.12 remains required.
- Release artifacts are still Cython platform wheels, not pure Python wheels.
- The default built-in tool mode is now `sandbox` on Linux/macOS (auto-degrading to `host` when no OS sandbox backend exists). Pass `--tool-mode host` to force the previous default. The SDK/headless default stays `host`.
- The network is NOT isolated by the sandbox: host `127.0.0.1` services and external hosts stay reachable. Controlled network isolation is a separate, later piece.
- Windows has no OS sandbox backend: the implicit CLI default selects host mode directly there, while Linux and macOS stay sandbox-first. Windows clipboard image paste also accepts Alt+V.
- The `preview_update_file` tool has been removed; use `update_file` (the human still sees the full diff via the approval preview).
- The run snapshot schema is unchanged; runs saved by v0.5.0 load without migration (snapshots paused at the removed plan subgraph nodes degrade for resume).
- Rollback still only precisely reverts first-party filesystem `write_file` and `update_file` workspace mutations.

## Recommended Verification

Before tagging and publishing:

```bash
uv run pytest
uv run ruff check .
uv run python scripts/build_wheel.py --out-dir build/wheel-check
```
