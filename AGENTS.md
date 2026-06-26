# AGENTS.md

Always-injected guidance for coding agents working in this standalone Austere
repository. Keep this file compact. Detailed background belongs in
`doc/agent_reference.md`, `doc/v2_architecture.md`, `doc/llm_record_replay.md`,
and `doc/prompt_governance.md`.

## Communication / Security

- Use the user's language for communication. Code identifiers, comments, and
  commit messages do not need forced translation.
- Never add `Co-Authored-By` to git commit messages.
- Commit subject format: `type: short description`; use body bullets for
  details.
- When checking API keys or secrets, report only set/unset. Never print actual
  values, lengths, prefixes, suffixes, hashes, encoded forms, or redacted
  partials.

## Common Commands

```bash
uv sync
uv run pytest
uv run pytest tests
uv run pytest tests/tui
uv run ruff check .
uv run ruff format .
uv run python scripts/build_wheel.py
uv run python scripts/build_wheel.py --out-dir build/wheel-check
uv run python scripts/check_platform_wheel.py dist
uv run python scripts/clean_build.py --dry-run --include-dist
uv run python scripts/clean_build.py --include-dist

uv run python -m austere
uv run python -m austere --resume [RUN_ID|latest]
uv run python -m austere --tool-mode sandbox
uv run python -m austere --mcp-config config/mcp.local.json
uv run python -m austere --provider openrouter
uv run python -m austere --minimal-env --env-allow PATH,VIRTUAL_ENV
uv run python -m austere --trust
```

After installation, `uv run austere --help` should match
`uv run python -m austere --help`. Release builds should use
`scripts/build_wheel.py` and publish only platform wheels.

## Environment

- Provider keys: `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`,
  `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, optional `TAVILY_API_KEY`.
- Provider/base config: `DEEPSEEK_BASE_URL`, `OPENROUTER_BASE_URL`,
  `ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL` (transport fallback when
  `base_url` is unset in setting.json), `AUSTERE_PYTHON`.
- **Parameter-class env vars are abolished**: `DEEPSEEK_THINKING_TYPE`,
  `DEEPSEEK_REASONING_EFFORT`, `OPENROUTER_REASONING_EFFORT`,
  `OPENAI_REASONING_EFFORT`, `ANTHROPIC_EFFORT`, `ANTHROPIC_THINKING_TYPE`,
  `ANTHROPIC_MAX_TOKENS` are no longer read. Tune them via the model's `params`.
- MCP bearer tokens: `MCP_FS_TOKEN`, `MCP_BASH_TOKEN`.
- CLI startup loads `.env` from the current working directory with override
  enabled.
- Default models are resolved in `austere.app.config.DEFAULT_MODELS`.
- `~/.austere/setting.json` (`austere.app.settings_file.load_settings`) defines
  named provider aliases grouping an API-shape `type` or a built-in `preset`
  (`chat_completions|anthropic_messages|openai_responses`; `chat_completions`
  requires `base_url` unless using a preset; presets: `deepseek|openrouter`), optional `base_url`,
  `api_key_env`/`api_key`, provider-level `defaults`, and a `models` map. Each model
  has `model_name`, raw `params` (LLM passthrough), optional `capabilities`
  (`ModelCapabilities` fields; only set keys override, unset inherit), and optional
  runtime overrides `token_budget`/`compact_threshold`/`max_steps`. `active` picks the
  default selection. Selection precedence: `--provider`/`--model` > `active` > built-in
  `deepseek`. Parameter precedence: **CLI flag > file > built-in default**; generation
  `params` merge provider `defaults` under model `params`; runtime knobs resolve via
  `resolve_runtime_settings` (per-model > provider `defaults` > built-in, compact
  default 0.9). Absent file ⇒ `load_settings` returns `None` and behavior uses
  built-in `deepseek`; built-in CLI presets are only `deepseek` and `openrouter`.
  OpenRouter preset injects a run-scoped `extra_body.session_id` unless disabled by
  `preset_options.openrouter_session=false`. An explicitly selected `enabled: false` provider/model is
  rejected; a configured but unset `api_key_env` (with no inline `api_key`) errors
  instead of falling back to the built-in default key. Only key existence is ever
  surfaced, never the value.

## Package Boundaries

```text
austere/core/         # runtime, graph, context, LLM, tools, MCP, resources, persistence, skills
austere/api/          # public Python SDK
austere/app/          # CLI, REPL, runtime assembly, graph runners
austere/app/factory   # headless runtime factory
austere/app/frontend  # Frontend protocol + NullFrontend
austere/app/views     # typed slash-command view models
austere/tui/          # terminal frontend and renderers
config/               # MCP config examples
doc/                  # architecture and design notes
tests/                # core/app regression tests
tests/tui/            # TUI regression tests
```

Architecture rules:

- Runtime, graph, context, tools, LLM, MCP, resources, artifacts, persistence, and skills belong
  under `austere/core/`.
- Public SDK code belongs under `austere/api/`; external embedding examples
  should prefer `austere.ask` and `austere.Client`.
- CLI parsing, REPL commands, runtime assembly, and graph runners belong under
  `austere/app/`.
- Terminal rendering, approval panels, prompt input, static screens, and tool
  renderers belong under `austere/tui/`.
- App code depends on `austere.app.frontend.Frontend`, not `austere.tui.*`.
  The only `austere/app/` file allowed to import TUI is `cli.py`.
- Slash-command screens cross the app/TUI boundary as dataclasses from
  `austere.app.views`; `austere/tui/renderer.py` must not import or call
  runtime/provider/store internals.
- `austere/core/prompts/` owns static prompt catalog, profiles, and rendering.
- `austere/core/instructions/` turns runtime environment and project guidance into prompt
  layers.
- `austere/core/context/` only projects history/tool observations into context windows.
- `austere/core/tools/` owns tool contracts, provider adapters, policy/approval
  flow, invocation/results, first-party tool implementations, and first-party
  provider assembly. Keep system flow under `tools/flow/`, pure types/protocols
  under `tools/contracts/`, adapters under `tools/providers/`, concrete tools
  under `tools/implementations/`, and composition under `tools/assembly/`.
- `austere/core/skills/` owns skill discovery (three-tier registry), SKILL.md
  parsing, the `skill` tool provider, and the skill manifest instruction source.
  Built-in skills ship under `skills/builtin/` as package-data.

## Runtime Contracts

- ReAct graph: `gate -> [llm|compact]`, `llm -> [tools|human]`,
  `tools/compact/human -> gate`.
- Plannable ReAct starts at `plan_draft`, may route through plan tools
  (including `ask_user_question` for user decisions), then plan review.
  Review may approve (enter ReAct execution), revise (back to plan_draft),
  defer (graph pause, resumable), or cancel (graph stop).
- `RunState.current_node` is the persistence/resume contract.
- `RunState.pending_tool_calls` is the LLM-to-tool-node contract. If a turn
  stops after tool calls are emitted but before observations are recorded,
  `AgentRuntimeV2.begin_turn()` must synthesize denied observations before a
  redirecting user prompt.
- `NodeResult.message_metadata` attaches metadata to messages by index. Do not
  create a parallel message abstraction or put history metadata inside
  provider-shaped message dicts.
- Plan-mode internals must use history metadata `plan_internal=True` and stay
  out of ReAct context. Reintroduce approved plans through a user message with
  `react_context=True` and `plan_approved=True`.
- SQLite root `~/.austere/runs.sqlite3` is an index only. Real run data belongs
  under `~/.austere/runs/<run_id>/run.sqlite3` plus content-addressed object
  files.
- Streaming `text_delta` / `thinking_delta` events are live UI events and must
  not be persisted.
- Rollback checkpoints are separate from node-boundary resume. `/rollback` only
  exactly reverts first-party filesystem `write_file` / `update_file` workspace
  mutations.
- Tool invocation journal is the crash-recovery contract. Never blindly retry a
  started call after a crash.
- Do not serialize graph callables, LLM instances, providers, or approval
  callbacks into snapshots.

## Tools / MCP

- Built-in tools default to safe, filesystem, git (read-only), bash/shell, the
  `skill` tool (SAFE, progressive disclosure), and the task tools
  `task_create` / `task_list` / `task_get` / `task_update` (SAFE, per-run task
  list backed by `RunState.data["tasks"]`) depending on platform. MCP is
  enabled only when an explicit config is supplied.
- The TUI keeps a pinned task panel above the input. Task tools attach the full
  roster to `ToolResult.provider_metadata["tasks"]`, which rides the
  `tool_call_completed` event so `TerminalFrontend` refreshes the panel live
  mid-turn; the REPL loop also pushes `build_task_panel_view` via `set_status`
  between turns and after resume. In the timeline, task tools skip the call/args
  block and print only a one-line completion marker (`ToolRenderer.suppress_call`).
- When-to-use guidance for the task tools lives in a capability-gated instruction
  (`task_tools_instruction`), injected by the runtime alongside the skill manifest
  so it appears only when the tools are registered — not hardcoded into the shared
  ROLE_PROMPT.
- Planning tools may only expose safe / read-only / user-input capabilities. Writes, code
  execution, network, and dangerous tools must be denied in plan mode.
- Filesystem writes are `write_file` and `update_file`; `preview_update_file`
  must remain read-only and use the same validation path as execution.
- Successful first-party filesystem writes must record rollback mutation data
  through `ToolExecutor.execute()`'s active tool execution context.
- Tool previews must be side-effect free and best-effort.
- Bash/shell sandbox mode requires Linux `unshare --net`; if unavailable, fail
  rather than silently running without network isolation.
- Bash/shell command blocklist keeps only the hard red line; `--trust` is not a
  security boundary.
- Bash/shell execution tools do not enforce a workspace path guard; they still
  keep deletion-target checks for workspace-root and wildcard removals.
- Prefer background execution support (`run_in_background`,
  `bash_output`/`shell_output`, `bash_kill`/`shell_kill`) for dev servers and
  watchers instead of shell backgrounding.

## Verification Policy

- For core/app/TUI changes, run `uv run pytest`.
- For import, packaging, or style changes, also run `uv run ruff check .`.
- Focused checks are fine during iteration, but finish with the full suite when
  changing package layout, persistence, tool policy, or TUI event dispatch.
