# Austere

[中文说明](README_ZH.md)

Austere is a terminal-based coding agent that can explore your codebase, edit files, run commands, and verify changes. It also provides a Python SDK and a stdio Host for building your own agent applications.

## Quickstart

Have your provider’s **API key and model ID** ready. The setup wizard supplies the API address for listed services. You can start without editing JSON or setting environment variables.

### 1. Install once

**Install the latest release** with the command for your platform. The installer sets up uv, Python and Austere. If the [latest release](https://github.com/wybiacx/Austere/releases/latest) or its installer is unavailable, use the source installation instructions below.

Already using Austere? See the [0.10 upgrade guide](release_note/v0.10.0/user_guide.md#upgrade) (Chinese).

macOS / Linux

```sh
curl -fsSL https://github.com/wybiacx/Austere/releases/latest/download/install.sh | sh
```

Windows PowerShell

```powershell
& ([scriptblock]::Create((New-Object Net.WebClient).DownloadString('https://github.com/wybiacx/Austere/releases/latest/download/install.ps1')))
```

**From this checkout**, [install uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands in the Austere repository. uv can fetch Python 3.12 for you.

```sh
uv tool install --python 3.12 .
uv tool update-shell
```

### 2. Start a chat in your project

Open a new terminal in the project you want Austere to work on and run:

```sh
austere
```

Choose the service that issued your key, including its region if listed. Check the address, enter your API key (hidden) and model ID, then press Enter to save. For a custom endpoint, select the matching Custom option and supply its API base URL.

Try “Reply with the word hello.” A reply confirms the connection. Next time, run `austere` in any project.

| Task | Command |
|---|---|
| Change the default model, service or key | Run `austere init` in your terminal |
| See help, switch models temporarily or quit | Enter `/help`, `/model` or `/exit` in a session |
| Resume the latest session | Run `austere --resume` in your terminal |

The wizard saves keys in plain text in the owner-only file `~/.austere/credentials.json`. The CLI and Python SDK share these settings by default. Existing working configurations skip setup. See [installation and troubleshooting](doc/user_guide.md#安装与启动) and [credential rules](doc/setting_json/README.md#连接与鉴权) (Chinese).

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
| Verification and releases | [0.10.0 release notes](release_note/v0.10.0/changelog.md), [test layout](doc/test_suite_layout.md), [GitHub Actions](doc/github_ci.md), [GitLab CI and wheel builds](doc/gitlab_ci.md) |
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
