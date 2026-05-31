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
- Treat `RunState.current_node` as the resume contract.
- Keep MCP server module paths under `austere.core.mcp.servers.*`.
- Run `uv run pytest` and `uv run ruff check .` before handing off broad migrations.
