# CLAUDE.md

This repository is the standalone Austere package. See `AGENTS.md` for the full coding-agent guide.

## Quick Commands

```bash
uv sync
uv run pytest
uv run pytest tests/tui
uv run ruff check .

uv run python -m austere
uv run python -m austere --resume
uv run python -m austere --no-mcp
uv run python -m austere --mcp-config config/mcp.servers.json
uv run python -m austere --minimal-env --env-allow PATH,VIRTUAL_ENV
uv run python -m austere --provider local --model Qwen3.6-27B --no-mcp
```

## Project Shape

- `austere/core/`: reusable runtime, graph orchestration, context, LLM adapters, tools, MCP, artifacts, and persistence
- `austere/app/`: CLI, REPL loop, runtime assembly, and graph runners
- `austere/tui/`: Rich/prompt_toolkit rendering, approval UI, prompt input, and tool renderers
- `tests/`: core/app tests
- `tests/tui/`: terminal UI tests
- `doc/`: architecture and design notes

## Key Rules

- Keep runtime code UI-free.
- Keep TUI code event-driven; render `EventKind` payloads rather than reaching into providers.
- Use `ToolExecutor.execute()` for all tool policy, approval, and invocation paths.
- Treat `RunState.current_node` as the node-boundary resume contract.
- Treat `RunState.pending_tool_calls` as the LLM/tool-node contract; interrupted pending calls must be completed with synthetic denied observations before a new user prompt redirects the run.
- Keep MCP server module paths under `austere.core.mcp.servers.*`.
- Remember MCP bash is named `bash`; the TUI still renders both `bash` and `run_bash`.
- Bash sandbox mode requires `unshare --net`; use host mode or no-MCP on platforms without `unshare`.
- Run `uv run pytest` and `uv run ruff check .` before handing off broad migrations.
