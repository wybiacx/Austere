# Austere 0.10.0 release notes

Package `0.10.261226` · Tag `v0.10.261226` · Previous version `v0.9.261017`

[中文](changelog.zh.md) · [Quickstart](../../README.md#quickstart) · [Upgrade guide in Chinese](user_guide.md) · [Compare versions](https://github.com/wybiacx/Austere/compare/v0.9.261017...v0.10.261226)

You can now set up your first chat in the terminal. Install Austere, run `austere` in your project, choose the service that issued your API key and enter the key and model ID. If you already have a working configuration, you can keep using it.

## Before upgrading

- **The CLI and Python SDK share defaults.** Running `austere init` changes the default service and model. Applications that manage their own configuration can set `ClientConfig(read_settings=False)` and supply their own model settings. The stdio Host continues to read a settings file only when given an explicit path.
- **File search output has changed.** The `rg` and `grep` tools group matching lines and context by file. Programs working directly with `ToolResult` should read `data` instead of parsing `text` as JSON.
- **Use the final API base URL for gateways.** Requests that use wizard credentials and all Anthropic Messages model requests no longer follow HTTP redirects automatically.
- **Snapshots remain at v6 and the Host protocol remains at v1.** Back up your entire data directory before upgrading. Older v5 snapshots cannot be resumed directly.

## Installation and models

- GitHub Releases provide a universal Python wheel, a SHA-256 checksum file and installers for macOS, Linux and Windows. The installers set up uv and Python 3.12 as needed.
- The English setup wizard offers 17 service and region choices plus custom endpoints for Chat Completions, Responses and Anthropic Messages. Accept a suggested model ID when offered or enter your own. Setup sends no extra model request.
- Model settings live in `~/.austere/setting.json`. The wizard stores keys in plain text in the owner-only file `~/.austere/credentials.json`. Existing manual configurations and environment variables still work. Setup does not migrate existing keys automatically.
- The wizard binds saved credentials to a service address and protocol. Project headers cannot override their authentication. When using these credentials, Austere bypasses proxies for loopback addresses and still supports proxies for remote models. Manually configured credentials follow the SDK’s proxy settings.
- New diagnostics cover authentication, permissions, missing models or endpoints and tokenizer downloads. The Anthropic adapter now handles sampling options supported by compatible endpoints through the SDK’s request body extension.

## Everyday use

- The new light theme complements the dark theme. At startup, `auto` uses `COLORFGBG` and falls back to dark. Use `--theme light` or `--theme dark` to override it. Truecolor rendering and diff backgrounds on 256-color terminals have improved.
- Web search supports DeepSeek alongside the default Tavily backend. File search reports truncation, skipped files and the scope of each search.
- The main model receives the current local time and UTC offset by default. Set `context.time_reminder` to `false` to turn this off.
- Recovery now matches tool results to their original batch and handles normalized question arguments. Command safety reviews account for the execution environment.

## SDK, Host and MCP

- Python applications can register host tools through `tools`. The stdio Host accepts `host_tools` in `session.open` and dispatches calls through `host_tool` interactions. Existing tool policies, approvals and cancellation rules apply.
- `Client.history()` and `session.history` include calls and results in each assistant message’s `tool_calls`, with step IDs and result truncation metadata. A tool-only message can have empty text.
- MCP supports separate connection, read and tool-call timeouts. Connection failures during a call surface as tool errors. Later calls can reconnect without replaying the failed call.

[Model configuration](../../doc/setting_json/README.md) · [SDK examples](../../doc/sdk_examples.md) · [Host protocol](../../doc/host_protocol.md) · [MCP timeouts](../../config/README.md#mcp-timeouts)
