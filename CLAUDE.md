# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Build / Test / Run

```bash
uv sync                          # Install dependencies (uses .venv)
uv run pytest                    # Run all tests
uv run pytest -m integration     # Run only integration tests (requires API keys)
uv run pytest path/to/test.py    # Run a single test file
PYTHONPATH=. python main.py      # Run the app (stub — prints hello)
```

There is no linter or formatter configured yet.

## Environment

Required env vars (set in `.env` or shell):

| Variable | Purpose |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API key |
| `DEEPSEEK_BASE_URL` | Optional, defaults to `https://api.deepseek.com/v1` |
| `OPENROUTER_API_KEY` | OpenRouter API key |
| `OPENROUTER_BASE_URL` | Optional, defaults to `https://openrouter.ai/api/v1` |

Playground scripts (manual integration tests) are run with `PYTHONPATH=. python tests/llm/deepseek_playground.py` (or `openrouter_playground.py`, `tests/agent/agent_playground.py`).

## Architecture

This is an LLM agent framework with a pluggable model layer and a tool-calling loop.

**`BaseAgent`** (`core/agent/base.py`) — The orchestrator. Accepts a name, system prompt, `ToolRegistry`, and LLM config. `run(prompt)` loops: append user message → call LLM with full history + tool schemas → if LLM returns text, that's the final answer → if LLM returns tool_calls, execute each via the registry, append results as `tool`-role messages, loop again. Stops after `max_iterations` (default 10).

**LLM layer** (`core/llm/`) — `BaseLLM` is an ABC with `async def generate(messages, tools) -> LLMCallResult`. Both `DeepSeekLLM` and `OpenRouterLLM` implement it using `openai.AsyncOpenAI` (both providers expose OpenAI-compatible APIs). `LLMFactory.create_llm(provider, model_name, api_key, **kwargs)` dispatches by provider string (`"deepseek"` or `"openrouter"`).

**Tool system** (`core/tools/`) — `ToolRegistry` maps tool names to callables and stores their JSON schemas (OpenAI function-calling format). `execute(name, arguments)` JSON-decodes the args string and dispatches to the registered function. `create_default_registry()` wires up all built-in tools: calculator, get_current_time, read_file, write_file, run_python, web_search (placeholder).

**Empty scaffolding** (not yet implemented): `backtest/`, `config/`, `data/`, `prompts/`, `core/memory/`. The `web_search` tool is a stub that returns "not configured". `langgraph`, `pandas`, and `numpy` are in `pyproject.toml` dependencies but not yet used in source code.
