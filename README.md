# Austere

Austere is an LLM agent runtime with a terminal CLI, a Python SDK, and a stdio Host
for applications written in other languages. All three share the same core for
streaming, asynchronous approval/questions, stop/timeout, and saved-run recovery.
The Host exposes SDK sessions through JSON-RPC 2.0 without a terminal UI.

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

> The OS sandbox confines writes, not network access or all reads. The tool execution
> setting `tool_mode="host"` disables OS isolation. This setting is separate from the
> stdio Host process. Approval mode matters: `auto` skips ordinary human approval,
> and an LLM safety review is not a security boundary.

## Embed Austere

Python applications use `ClientConfig` and `Client`; see the [SDK examples](doc/sdk_examples.md).
Other applications can launch `austere-host` (or `python -m austere.host`) as a child
process and communicate over stdin/stdout. For source development, launch it with
`uv run --project /absolute/path/to/Austere austere-host`.
See the [Host protocol](doc/host_protocol.md) for configuration and lifecycle rules,
and the [TypeScript example](doc/host_example.ts) for a complete session.

## Documentation

| Audience | Start here |
|---|---|
| CLI users | [Current user guide](doc/user_guide.md) (Chinese): installation, commands, models, approval, recovery, background work |
| Configuration | [setting.json](doc/setting_json/README.md), [MCP configuration](config/README.md) |
| Python embedding | [SDK examples](doc/sdk_examples.md), [SDK contract](doc/agent_reference.md#sdk-api) |
| Cross-language embedding | [Host protocol](doc/host_protocol.md), [TypeScript example](doc/host_example.ts) |
| Contributors | [Architecture](doc/v2_architecture.md), [task-indexed runtime reference](doc/agent_reference.md), [AGENTS.md](AGENTS.md) |
| Frontends | [Session/events integration](doc/frontend_integration.md), [TUI contract](doc/tui_contract.md) |
| Prompts and research | [Prompt governance](doc/prompt_governance.md), [research graph](doc/research_graph.md) |
| Verification and releases | [0.9.0 release notes](release_note/v0.9.0/changelog.md), [test layout](doc/test_suite_layout.md), [GitHub Actions](doc/github_ci.md), [GitLab CI and wheel builds](doc/gitlab_ci.md) |
| Historical context | [Versioned release notes/guides](release_note/), [design notes](doc/notes/README.md), [issue records](doc/issues/README.md) — snapshots, not current behavior |

## Project layout

```text
austere/
├─ core/   runtime · orchestration · context · llm · tools · persistence · prompts · resources · skills
├─ api/    public SDK: ClientConfig / ask / Client / results and events
├─ host/   stdio JSON-RPC adapter over the public SDK · generated TypeScript types
├─ app/    CLI · REPL · assembly · AgentSession · ports and view models
└─ tui/    terminal adapter: Rich + prompt_toolkit, consumes typed events and views
```

Only `austere/app/cli.py` constructs the terminal adapter. Python applications and
the stdio Host use the public SDK without depending on terminal rendering.

## License

Austere is licensed under the [MIT License](LICENSE).
