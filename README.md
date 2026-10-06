# Austere

Austere is an LLM agent for your terminal and a runtime-first agent framework.
The same core drives the CLI and the Python SDK, including streaming, asynchronous
approval/questions, stop/timeout, and saved-run recovery through `ClientConfig` and `Client`.

[中文说明](README_ZH.md)

## Quickstart

Source development requires Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/).
In the Austere repository:

```bash
uv sync
```

Provide credentials in the **target project's** `.env` or shell environment:

```dotenv
DEEPSEEK_API_KEY=replace-with-your-key
```

The CLI loads `.env` from its current working directory, overriding existing
shell values. Configure models and generation parameters in `~/.austere/setting.json`,
not in legacy parameter environment variables. Never commit real API keys.

From the project you want the agent to work on, run:

```bash
cd /path/to/your/project
uv run --project /absolute/path/to/Austere austere
```

Replace those paths with your directories. `uv sync` prepares the repository's
environment; it does not install a global command. If you have installed a compatible
platform wheel with `uv tool install`, use `austere` directly instead.

Then talk to it. `/help` lists commands and shortcuts; `/exit` quits.

> The OS sandbox confines writes, not network access or all reads. Host mode has no
> OS isolation. Approval mode matters: `auto` skips ordinary human approval, and an
> LLM safety review is not a security boundary.

## Documentation

| Audience | Start here |
|---|---|
| CLI users | [Current user guide](doc/user_guide.md) (Chinese): installation, commands, models, approval, recovery, background work |
| Configuration | [setting.json](doc/setting_json/README.md), [MCP configuration](config/README.md) |
| Python embedding | [SDK examples](doc/sdk_examples.md), [SDK contract](doc/agent_reference.md#sdk-api) |
| Contributors | [Architecture](doc/v2_architecture.md), [task-indexed runtime reference](doc/agent_reference.md), [AGENTS.md](AGENTS.md) |
| Frontends | [Session/events integration](doc/frontend_integration.md), [TUI contract](doc/tui_contract.md) |
| Prompts and research | [Prompt governance](doc/prompt_governance.md), [research graph](doc/research_graph.md) |
| Verification and releases | [0.8.0 release notes](release_note/v0.8.0/changelog.md) (in preparation, not yet released), [test layout](doc/test_suite_layout.md), [CI and wheel builds](doc/gitlab_ci.md) |
| Historical context | [Versioned release notes/guides](release_note/), [design notes](doc/notes/README.md) — snapshots, not current behavior |

## Project layout

```text
austere/
├─ core/   runtime · orchestration · context · llm · tools · persistence · prompts · resources · skills
├─ api/    public SDK: ClientConfig / ask / Client / results and events
├─ app/    CLI · REPL · assembly · AgentSession · ports and view models
└─ tui/    terminal adapter: Rich + prompt_toolkit, consumes typed events and views
```

Only `austere/app/cli.py` constructs the terminal adapter. Other frontends and SDK
embeddings reuse the app/core boundary without depending on terminal rendering.
