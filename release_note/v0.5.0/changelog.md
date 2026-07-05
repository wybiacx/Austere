# Austere v0.5.0 Changelog

Release date: 2026-07-06

This release includes changes since `v0.4.0` and updates release metadata to `v0.5.0`.

## Highlights

- Added the `fs_auto_safety` approval tier: execution-tool commands that would require approval get an LLM safety review first — `safe` auto-approves one-shot, `uncertain`/`dangerous` fall through to manual approval, and reviewer failure or timeout always degrades to manual approval.
- Added agent-initiated plan mode through the SAFE `enter_plan_mode` tool, so the agent can enter the planner on its own instead of only via `/plan` or `@planner`.
- Enabled Anthropic prompt caching with block-level `cache_control` breakpoints and added prompt-cache statistics tracking.
- Backed the text-search tool with ripgrep when `rg` is on `PATH`, falling back to the pure-Python `grep` otherwise.
- Let the SDK restrict an agent's tool surface via `tool_selection` / `FilteredToolProvider`, so headless callers can drop interactive tools.
- Overhauled TUI display and interaction, including a transient approval flow with deferred call-block rendering.

## Approval And Safety

- Added the `fs_auto_safety` approval mode alongside `manual`, `fs_auto`, and `auto`. In this mode, commands reaching `REQUIRE_APPROVAL` are reviewed by a `CommandSafetyReviewer` before the approval decision.
- A `safe` verdict auto-approves the command one-shot (journaled as `llm_safety_review:safe`, never written to the bash prefix store).
- `uncertain` / `dangerous` verdicts fall through to manual approval with the verdict attached transiently to the invocation.
- Reviewer failure or timeout degrades to manual approval and never auto-approves.
- The reviewer model is configured through setting.json `safety_review`; a missing reviewer key degrades to unavailable and never blocks startup.

## Plan Mode

- Added the SAFE `enter_plan_mode(task)` tool. The plannable tools route turns the recorded request into a `plan_enter` transition.
- Every result the tool returns sets `stop_batch=True`, so same-batch trailing tool calls never run before plan review; the promise is upheld across denial, error, and crash recovery.
- Abuse control: at most one auto entry per user turn, plus a `--no-auto-plan` CLI kill switch. The tool is registered only when a plan-state provider is set, which headless assembly omits by default.

## LLM And Providers

- Enabled Anthropic prompt caching by injecting block-level `cache_control` (`{"type": "ephemeral"}`) breakpoints on the system tail and last cacheable message block by default. The `params` key `cache_control` is an adapter-only switch (`false` disables, a dict overrides the marker, e.g. `ttl: "1h"`).
- Included cached tokens in Anthropic prompt/total usage accounting.
- Added prompt-cache statistics tracking.
- Sanitized response-only fields when replaying Responses output items as input, and preserved Responses tool-loop payloads.
- Restored assistant text in event-backed replay.
- Added support for a configurable LLM user agent.

## Tools

- The text-search tool now uses ripgrep when available (respects `.gitignore`, ripgrep-native params) and otherwise the pure-Python `grep`; the TUI shows both under a unified `search` label.
- Rewrote the pure-Python `grep` around whole-buffer search with a bytes fast path, default noisy-directory excludes (`.git`, `node_modules`, `.venv`, `__pycache__`, caches; `no_default_exclude=true` opts out), binary/oversized file skipping, and per-file skip accounting.
- Split the filesystem toolset into focused modules (`state`, `paths`, `reads`, `search`, `replace`, `mutations`, `writes`, `common`) behind the `toolset.py` facade.
- Added the `MANAGES_PROCESS` risk level and enforced background-task ownership: `bash_output` / `bash_kill` refuse tasks owned by another run. `MANAGES_PROCESS` is excluded from planner mode and counted as an unknown side effect by rollback audits.
- Bounded `git_diff` / `git_show` output with numstat degradation and foreground persistence.
- Fixed the shell red line so it no longer blocks `format` as a subcommand, and blocked a shell env-expansion risk downgrade.
- Host mode now inherits the full user environment into bash/shell subprocesses (env filtering is not a security boundary; per-command approval is).
- Refined platform-specific shell execution guidance and schema (PowerShell `&&`/`||` detection, `mkdir` behavior, timeout description).

## SDK

- Added `tool_selection` (a `ToolSelection`: name allow/deny + risk-set allow/deny, deny wins). When set, the assembled provider is wrapped in a `FilteredToolProvider` that filters at the listing layer, so removed tools never reach the LLM. Exposed through `ask` / `Client` / `HeadlessRuntimeConfig`.
- This is how headless callers drop interactive tools such as `ask_user_question`, whose `USER_INPUT` risk is never auto-approved.

## TUI And UX

- Overhauled TUI display and interaction.
- Added a transient approval flow with deferred call-block rendering.
- Unified the rg/grep display label as `search`.
- Rendered single read-only calls with the same compact batch line.
- Moved safety-review progress to a live region and restyled verdict lines.
- Rendered sub-prompt echo as a user message instead of ruled lines.
- Normalized read-only path summaries, including paths split across separators.
- Replaced the compact renderer's Markdown list bullet with a dash.

## Runtime

- ReAct now retries an empty final reply instead of pausing on a blank response.

## Cleanup

- Removed the unused `--trust` flag and its whole chain. `--trust` was never a security boundary; real safety comes from per-command approval and, for untrusted work, `--tool-mode sandbox`.
- Removed the unused LLM record/replay infrastructure.

## Documentation

- Reworked the README with a centered header, an SVG terminal demo, and layered sections.
- Documented SDK `tool_selection` / `FilteredToolProvider`.
- Updated filesystem toolset documentation.
- Deduped and tightened the system prompt, added discipline rules, and rebalanced the prompt catalog.

## Compatibility Notes

- Python 3.12 remains required.
- Release artifacts are still Cython platform wheels, not pure Python wheels.
- The `--trust` flag has been removed. Use per-command approval, and `--tool-mode sandbox` for untrusted work.
- LLM `--llm-record` / `--llm-replay` support has been removed along with the record/replay infrastructure.
- The run snapshot schema remains `v5`; runs saved by v0.4.0 load without migration.
- Windows shell sandbox remains unsupported.
- Rollback still only precisely reverts first-party filesystem `write_file` and `update_file` workspace mutations.

## Recommended Verification

Before tagging and publishing:

```bash
uv run pytest
uv run ruff check .
uv run python scripts/build_wheel.py --out-dir build/wheel-check
```
