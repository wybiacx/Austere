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
| `TAVILY_API_KEY` | Tavily search API key (used by `web_search` tool) |

Playground scripts (manual integration tests) are run with `PYTHONPATH=. python tests/llm/deepseek_playground.py` (or `openrouter_playground.py`, `tests/agent/agent_playground.py`).

Agent playground supports `--provider deepseek|openrouter`, `--model`, `--stream`, `--prompt` (e.g. `PYTHONPATH=. python tests/agent/agent_playground.py --provider openrouter --stream`).

## Architecture

This is an LLM agent framework with a pluggable model layer and a tool-calling loop.

**`BaseAgent`** (`core/agent/base.py`) — The orchestrator. Accepts a name, system prompt, `ToolRegistry`, LLM config, and optional `max_iterations` (default 10) / `max_context_tokens` (default 100K). Delegates message management to `self.memory` (a `MemoryBuffer`).

- `run(prompt)` — non-streaming: calls `llm.generate()`, gets complete `LLMCallResult`, processes tool_calls or returns final text. Same as before.
- `run_with_stream(prompt, on_text=None, on_reasoning=None)` — streaming: calls `llm.generate_stream()`, yields `StreamChunk` deltas. `on_text`/`on_reasoning` callbacks default to module-level `def`s that `print()` to stdout; reasoning uses dim text on dark-gray background (`\033[2m\033[48;5;235m`). Accumulates deltas into a full message, reconstructs tool_calls by index, and stores reasoning under the correct field name (`reasoning` or `reasoning_content`) for round-trip. Emits a newline when transitioning from reasoning to text or tool_calls. Logs LLM call latency and token usage after each stream completes.

**Memory** (`core/memory/buffer.py`) — `MemoryBuffer` manages the conversation context with tiktoken-based token counting. After `update_usage()` receives the LLM's reported token count, `_prune()` drops oldest non-system messages until under 80% of `max_tokens`. Token counting covers `content`, `reasoning`, `reasoning_content`, `reasoning_detail`, and `tool_calls` fields.

**LLM layer** (`core/llm/`) — `BaseLLM` is an ABC with two async interfaces:

- `generate(messages, tools) -> LLMCallResult` — non-streaming, returns complete response.
- `generate_stream(messages, tools) -> AsyncIterator[StreamChunk]` — streaming via SSE (`stream=True`). `StreamChunk.delta_type` is one of `"text"`, `"reasoning"`, `"tool_call"`, `"done"`. Reasoning field names differ by provider: DeepSeek uses `reasoning_content`, OpenAI/GPT uses `reasoning`; both are probed via `getattr` and annotated in `StreamChunk.reasoning_field`. Tool call deltas are fragmented across chunks (id, name, arguments arrive separately, identified by `tool_index`); the consumer must accumulate them. `usage` and `finish_reason` only appear on the final `"done"` chunk.

`OpenAICompatibleLLM` (`core/llm/openai_compatible.py`) provides the shared implementation — `AsyncOpenAI` client, `generate()`, `generate_stream()` with chunk parsing (reasoning, text, tool_call deltas). `DeepSeekLLM` and `OpenRouterLLM` are thin subclasses that only supply their default `base_url`. `LLMFactory.create_llm(provider, model_name, api_key, **kwargs)` dispatches by provider string (`"deepseek"` or `"openrouter"`). Constructor `**kwargs` flow into every API call (used for `extra_body`, `temperature`, etc.).

**Logger** (`core/logger.py`) — Structured logging infrastructure built on stdlib `logging`. All loggers live under the `agentic.` namespace.

- `setup_logging(level, log_file)` — configure once at startup. Console handler writes colored output to **stderr**; optional file handler writes one JSON object per line.
- `get_logger(name)` — returns `logging.getLogger(f"agentic.{name}")`. Sub-loggers: `agentic.agent`, `agentic.tools`, `agentic.memory`.
- `AgentLoggerAdapter` — injects `agent_name` and `model` into every log record. Used by `BaseAgent`; tool/memory loggers use plain module-level loggers.
- `log_step(logger, step_name, **ctx)` — sync context manager that logs start/end/duration of a step. Used by `ToolRegistry.execute()`.
- Log output goes to **stderr** (not stdout), so it stays separate from streaming `print()` output. Use `2>debug.log` to capture logs alone.
- Global level: `setup_logging(level=logging.DEBUG)` at startup, or `logging.getLogger("agentic").setLevel(...)` at runtime.

**Tool system** (`core/tools/`) — `ToolRegistry` maps tool names to callables and stores their JSON schemas (OpenAI function-calling format). `execute(name, arguments)` JSON-decodes the args string and dispatches to the registered function. `create_default_registry()` wires up all built-in tools:

- `calculator` — safe math evaluation with restricted builtins/globals
- `get_current_time` — UTC time with optional strftime format
- `read_file` / `write_file` — filesystem read/write
- `run_python` — sandboxed Python execution (restricted builtins, whitelisted imports)
- `web_search` — Tavily API integration with AI-generated answer + structured results

**Empty scaffolding** (not yet implemented): `backtest/`, `config/`, `data/`, `prompts/`. `langgraph`, `pandas`, and `numpy` are in `pyproject.toml` dependencies but not yet used in source code.
