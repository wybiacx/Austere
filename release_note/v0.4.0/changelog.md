# Austere v0.4.0 Changelog

Release date: 2026-06-27

This release includes changes since `v0.3.0` and updates release metadata to
`v0.4.0`.

## Highlights

- Added task management tools: `task_create`, `task_list`, `task_get`, and
  `task_update`.
- Added a pinned live task panel in the TUI when task tools are active.
- Added the skill subsystem with built-in `skill-creator` and
  `skill-installer` manuals, plus `/skill` command support.
- Added Markdown web fetch support and durable `austere://` resource handling
  for tool outputs and memory.
- Unified LLM configuration through `~/.austere/setting.json`, including
  provider aliases, model aliases, raw request params, model capabilities,
  token budgets, and compact thresholds.
- Added `austere://memory` backed by Markdown files and runtime instruction
  injection for global and project memory.
- Introduced a platform-neutral `AgentSession` protocol and app-level event /
  interaction ports for future GUI, WebUI, SDK, and headless integrations.
- Improved planner handoff, user question handling, and plan review behavior.
- Reworked TUI streaming, live display, interruption handling, and tool-output
  rendering.

## Configuration

- Parameter-class environment variables are no longer used for reasoning,
  thinking, output token, or runtime tuning.
- API keys and provider base URLs remain environment-driven:
  `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`,
  `OPENAI_API_KEY`, and corresponding `*_BASE_URL` variables.
- LLM generation params now belong in `~/.austere/setting.json`.
- DeepSeek and OpenRouter presets can be reused from `setting.json` through
  `preset: "deepseek"` and `preset: "openrouter"`.
- OpenRouter now gets a run-scoped `session_id` by default when using the
  built-in preset.
- SDK calls read `~/.austere/setting.json` by default, with explicit options
  available to disable or redirect settings loading.

## Runtime And Tools

- Runtime instructions are captured with each run and restored across
  `/resume` and `austere --resume`, keeping the system prompt prefix
  cache-friendly and reproducible.
- First-party tool guidance was moved into implementation-specific instruction
  sources and injected only when the relevant tools are registered.
- Helper builtins such as calculator and date utilities remain implemented but
  are no longer part of the default first-party tool set.
- MCP now supports SSE transport.
- Bundled MCP stdio adapters were removed; external MCP is still loaded only
  when an explicit config is supplied.
- Git revision inputs reject option-like args more defensively.
- Windows shell command joining and git output decoding are more robust.
- Skill resource paths are normalized, and skill read failures now surface a
  reload hint.

## Persistence, Resources, And Rollback

- Added durable resource URI support for stored tool outputs.
- Added persistence of truncated execution output.
- Rollback now prunes future tool outputs after reverting and maps display paths
  in approval flows more clearly.
- Memory was renamed to history internally where appropriate, while user-facing
  Markdown memory remains available through `austere://memory`.
- Graph metadata, history metadata, and tool metadata are now typed more
  explicitly.

## TUI And UX

- Replaced the previous TUI live display path with a persistent input session.
- Reduced streaming redraw pressure.
- Added visible LLM retry handling and visible stream interruption state.
- Streamed tool output now appears in the TUI.
- Tool-output tails redraw when deltas arrive.
- Approval and prompt behavior were refined across planner, user questions,
  and filesystem previews.

## SDK And Frontend Integration

- Added the platform-neutral Agent Session Protocol.
- Added app-layer event, interaction, and view-model boundaries so terminal,
  headless, SDK, GUI, and WebUI integrations do not need to depend on TUI
  internals.
- Documented frontend integration boundaries and eval design notes.
- SDK settings loading now follows the headless path.

## Documentation

- Synced architecture and agent reference docs with the current package layout.
- Added setting.json documentation and example configuration.
- Documented skill subsystem behavior.
- Documented austere resource architecture.
- Added future direction notes for fork-explore agent workflows.
- Added eval design notes.
- Trimmed always-injected repository constraints.

## Fixes

- Fixed quoted attach path handling.
- Fixed hidden web fetch subtrees and persistence of truncated web fetch
  content.
- Fixed Anthropic thinking configuration by filtering incompatible temperature
  params when thinking is enabled.
- Fixed project memory scope stabilization.
- Fixed planner-disabled read tools being hidden from planner context.
- Fixed task-list verification guidance before deleting obsolete tasks.
- Fixed Windows compatibility issues in shell tool names, symlinks, and console
  tests.

## Compatibility Notes

- Python 3.12 remains required.
- Release artifacts are still Cython platform wheels, not pure Python wheels.
- `--trust` remains a convenience flag, not a security boundary.
- Windows shell sandbox remains unsupported.
- Rollback still only precisely reverts first-party filesystem `write_file` and
  `update_file` workspace mutations.
- The run snapshot schema is now `v5` and is not backward compatible: `v4`
  saved runs can no longer be loaded and are reported as `corrupted` in
  `/runs`. Captured runtime instructions are stored content-addressed and
  deduplicated across checkpoints.

## Recommended Verification

Before tagging and publishing:

```bash
uv run pytest
uv run ruff check .
uv run python scripts/build_wheel.py --out-dir build/wheel-check
```
