# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with
code in this repository.

Austere is a standalone runtime-first LLM agent framework and CLI REPL. The
shared repository constraints — commands, package boundaries, load-bearing
contracts, tool/runtime safety rules, and verification policy — live in
AGENTS.md, imported below. Detailed background is in `doc/agent_reference.md`
(coding-agent reference) and `doc/v2_architecture.md` (architecture).

@AGENTS.md

## Claude Code Notes

- The `integration` pytest marker is registered for tests that call the real
  DeepSeek API (requires `DEEPSEEK_API_KEY`).
- Release builds are Cython platform wheels. Prefer
  `uv run python scripts/build_wheel.py` over raw `uv build` — it cleans stale
  outputs, builds, and validates the wheel is not `py3-none-any` and contains
  no compiled implementation source files. Package `__init__.py` files stay
  readable plain Python. See `doc/agent_reference.md` § Build And Release.
- The CLI loads `.env` from the current working directory before resolving
  provider configuration, with `.env` values overriding system environment
  variables. To run Austere from a separate target workspace without
  activating this repo's venv: `uv run --project /path/to/Austere austere`
  (the target workspace stays `cwd`).
- LLM parameters are configured in `~/.austere/setting.json` (named provider
  aliases with per-model `params`/`capabilities` and runtime knobs; precedence
  is CLI flag > file > built-in). Parameter-class env vars are abolished —
  only `*_API_KEY` and `*_BASE_URL` are still honored, and API-key checks may
  surface existence only, never values. See `doc/setting_json/README.md` and
  `doc/agent_reference.md` § Environment Details.
