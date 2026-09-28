# Austere

**Approval, rollback, resume, and plan review are runtime contracts, not UI features.**

Austere is an LLM agent that runs in your terminal, and a runtime-first agent framework:
the same core drives the CLI REPL and headless embedding through the Python SDK.

当前 SDK 使用 `ClientConfig`，支持流式输出、异步审批／问答、停止／超时和存档恢复。
用法见独立的 [SDK 使用示例](doc/sdk_examples.md)，接口契约见 [SDK API](doc/agent_reference.md#sdk-api)。

[中文说明 → README_ZH.md](README_ZH.md)

## Quickstart

Requires Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/).

**1. Install uv**

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows PowerShell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

**2. Install dependencies** — in the Austere repository:

```bash
uv sync
```

**3. Provide an API key** — Austere reads the `.env` of the **current working directory**
(it wins over the shell environment). `.env` is for API keys and base URLs only; model
parameters belong in `~/.austere/setting.json`.

```dotenv
DEEPSEEK_API_KEY=sk-...
# OPENROUTER_API_KEY=sk-or-...   ANTHROPIC_API_KEY=sk-ant-...   OPENAI_API_KEY=sk-...
```

**4. Start it in the project you want the agent to work on** — the working directory is
the default workspace:

```bash
cd path/to/your/project
austere                                  # or: uv run --project path/to/Austere austere
```

Then just talk to it. `/help` lists every command, `/exit` quits.

> Execution tools are not a security boundary. The OS sandbox confines writes to the
> workspace but does not isolate the network, and host mode has no isolation at all —
> per-command human approval is the real control.

## Documentation

| Document | Contents |
|---|---|
| [`release_note/v0.7.0/user_guide.md`](release_note/v0.7.0/user_guide.md) | User guide (Chinese): install, `setting.json`, REPL commands, shortcuts, approval modes, tools, background tasks, SDK, FAQ |
| [`doc/setting_json/README.md`](doc/setting_json/README.md) | `setting.json` schema, presets, capabilities, copyable templates |
| [`doc/v2_architecture.md`](doc/v2_architecture.md) | Layering, graph and data flow, tool policy, TUI events, persistence, sandbox |
| [`doc/agent_reference.md`](doc/agent_reference.md) | Environment, LLM, SDK API, build/release, persistence, context projection, tools/MCP, skills, memory |
| [`doc/frontend_integration.md`](doc/frontend_integration.md) | `RunEventSink` lifecycle, event catalog, non-terminal frontends |
| [`doc/tui_contract.md`](doc/tui_contract.md) | `austere/tui/` layering, token layer, i18n contract, snapshot workflow |
| [`doc/test_suite_layout.md`](doc/test_suite_layout.md) · [`doc/gitlab_ci.md`](doc/gitlab_ci.md) | Test ownership rules · CI pipeline and release flow |
| [`AGENTS.md`](AGENTS.md) | Repository constraints injected into coding agents, plus the common commands |
| [`doc/notes/`](doc/notes/) | Non-authoritative archive: design notes and finished plans, kept for their decisions — history, not current behavior |
| [`release_note/`](release_note/) | Per-version changelogs (English and Chinese) |

## Project layout

```text
austere/
├─ core/   runtime · orchestration · context · llm · tools · persistence · agents · skills
├─ api/    public Python SDK boundary: austere.ask / austere.Client
├─ app/    assembly and session protocol: CLI · REPL · runners · AgentSession
└─ tui/    terminal adapter: Rich + prompt_toolkit, consumes view models and events only
```

Only the CLI entry point (`austere/app/cli.py`) constructs the terminal adapter, so
headless, web, and SDK embeddings reuse the same `app` layer.
