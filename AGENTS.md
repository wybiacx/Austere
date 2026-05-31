# AGENTS.md

This file gives coding-agent guidance for the standalone Austere repository.

## Build / Test / Run

```bash
uv sync
uv run pytest
uv run pytest tests
uv run pytest tests/tui
uv run ruff check .
uv run ruff format .

uv run python -m austere
uv run python -m austere --resume
uv run python -m austere --resume <RUN_ID>
uv run python -m austere --no-mcp
uv run python -m austere --mcp-mode sandbox
uv run python -m austere --mcp-config config/mcp.servers.json
uv run python -m austere --provider openrouter
uv run python -m austere --token-budget 16000 --compact-threshold 0.8
```

After package installation or a refreshed editable install, the console script `austere` maps to `austere.app.cli:main`; `uv run austere --help` should print the same CLI help.

## Environment

| Variable | Purpose |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek provider API key |
| `DEEPSEEK_BASE_URL` | Optional DeepSeek-compatible base URL |
| `OPENROUTER_API_KEY` | OpenRouter provider API key |
| `OPENROUTER_BASE_URL` | Optional OpenRouter-compatible base URL |
| `TAVILY_API_KEY` | Optional key for the MCP `web_search` tool |
| `MCP_FS_TOKEN` | Optional bearer token for HTTP filesystem MCP configs |
| `MCP_BASH_TOKEN` | Optional bearer token for HTTP bash MCP configs |
| `AUSTERE_PYTHON` | Optional Python command/path for JSON stdio MCP configs |

## Package Layout

```text
austere/core/   # runtime, graph orchestration, context, LLM, tools, MCP, persistence
austere/app/    # CLI, REPL loop, runtime assembly, graph runners
austere/tui/    # Rich/prompt_toolkit terminal rendering and approval UI
config/         # MCP config examples
doc/            # architecture and design notes
tests/          # core/app regression tests
tests/tui/      # TUI regression tests
```

## Architecture Boundaries

- Runtime, graph, context, tools, LLM, MCP, artifacts, and persistence code belongs under `austere/core/`.
- CLI parsing, REPL commands, runtime assembly, and graph runners belong under `austere/app/`.
- Terminal rendering, approval UI, prompt input, static screens, and tool renderers belong under `austere/tui/`.
- MCP local server module paths use `austere.core.mcp.servers.*`.
- Provider/tool policy belongs in `austere/core/tools/`; TUI code should render typed runtime events instead of importing provider internals.
- `ToolExecutor.execute()` is the single entry point for policy, approval, provider invocation, and audit events.
- `RunState.current_node` is a persistence/resume contract: it means the next node to execute, or `None` when complete.
- `AdaptiveHistoryBuilder` only projects context. LLM-backed summarization belongs in `SummarizeNode`.
- `Graph` should stay pure topology. Runtime configuration belongs in `CompiledGraph` or app assembly.

## Current Graphs

```text
ReAct:      gate -> [llm|compact], llm -> [tools|END], tools/compact -> gate
PlanSolve:  planner -> executor <-> executor_tools -> summarizer
Reflection: generator <-> generator_tools -> critic -> improver <-> improver_tools
```

The CLI currently wires ReAct only. Keep PlanSolve and Reflection available as reusable graph builders unless explicitly adding a CLI mode.

## Persistence

`FileRunStore` writes snapshots under `~/.austere/<run_id>/snapshot.json`.

Resume is node-boundary based:

- before node execution, `current_node` points to the node about to run
- after successful routing, `current_node` points to the next node
- after graph completion, `current_node` is `None`
- after node failure, `current_node` remains at the failed node

Do not serialize graph callables, LLM instances, providers, or approval callbacks into snapshots.

## Verification Policy

For core/app/TUI changes, run:

```bash
uv run pytest
```

For import, packaging, or style changes, also run:

```bash
uv run ruff check .
```

For focused work, the smallest useful checks are acceptable during iteration, but finish with the full test suite when changing package layout, persistence, tool policy, or TUI event dispatch.
