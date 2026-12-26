# Austere 0.10.0 更新日志

包版本 `0.10.261226` · 对应标签 `v0.10.261226` · 升级基线 `v0.9.261017`

[English](changelog.md) · [安装与升级指南](user_guide.md) · [查看代码差异](https://github.com/wybiacx/Austere/compare/v0.9.261017...v0.10.261226)

本版把第一次对话需要的设置放进终端。安装后在项目目录运行 `austere`，选择发放密钥的服务商，输入 API Key 和模型 ID，保存后即可对话。已有可用配置的用户可以直接继续工作。

## 升级前请检查

- **CLI 和 Python SDK 共用默认配置。** `austere init` 会更改默认服务和模型。需要独立配置的应用可以设置 `ClientConfig(read_settings=False)` 并自行提供模型配置。stdio Host 仍只读取显式指定的设置文件。
- **文件搜索结果的文本格式有变化。** `rg` 和 `grep` 按文件分组展示匹配行及上下文。直接消费 `ToolResult` 的程序请读取 `data`，不要再对 `text` 做 JSON 解码。
- **使用网关时请填写最终 API 根地址。** 使用向导凭据的请求和所有 Anthropic Messages 模型请求都不再自动跟随 HTTP 重定向。
- **存档格式仍为 v6，Host 协议仍为 v1。** 建议升级前备份完整的数据目录。更早的 v5 存档不能直接恢复。详见[升级与回退](user_guide.md#upgrade)。

## 安装与模型

- GitHub Release 提供通用 Python wheel、SHA-256 校验清单、macOS / Linux 安装脚本和 Windows PowerShell 安装脚本。安装器按需准备 uv 和 Python 3.12。
- 英文向导提供 17 个服务及地区选项，支持自定义 Chat Completions、Responses 和 Anthropic Messages 接口。可以接受建议的模型 ID，也可以手动输入。向导不额外发送计费测试请求。
- 模型选择保存在 `~/.austere/setting.json`。向导将密钥以明文单独存放在仅当前用户可访问的 `~/.austere/credentials.json`。已有手写配置和环境变量继续可用，不会自动迁移旧密钥。
- 向导凭据绑定到服务协议与地址。项目自定义请求头不能替换鉴权信息。使用向导保存的凭据时，Austere 直连本机回环地址，访问远程模型时仍可使用代理。手动配置的凭据沿用 SDK 的代理设置。
- 鉴权失败、权限不足、模型或地址错误及分词资源下载失败有了更具体的提示。修复了 Anthropic SDK 传递采样参数时的兼容性问题。

## 日常使用

- 新增亮色主题。默认 `auto` 在启动时依据 `COLORFGBG` 判断，无法判断时使用暗色。可以用 `--theme light` 或 `--theme dark` 指定。改进了真彩色显示和 256 色终端的差异背景。
- 网页搜索可选择 Tavily 或 DeepSeek，默认仍为 Tavily。文件搜索会标明结果截断、未搜索的文件及覆盖范围。
- 默认向主会话模型提供当前本地时间和时区偏移。可设置 `context.time_reminder=false` 关闭。
- 修复恢复会话时工具结果可能关联到错误批次、问答结果匹配失败的问题。命令安全审查会参考实际执行环境。

## SDK、Host 与 MCP

- Python 应用可通过 `tools` 注册宿主工具。stdio Host 支持在 `session.open` 中声明 `host_tools`，通过 `host_tool` 交互执行。工具遵循既有策略、审批与取消流程。
- `Client.history()` 和 `session.history` 在助手消息的 `tool_calls` 中返回调用与结果，含步骤 ID 和结果截断信息。只调用工具的消息可能没有正文。
- MCP 支持分开配置连接、读取和工具调用超时。调用中的连接故障会作为工具错误返回，后续调用可重新连接。失败调用不会自动重放。

[模型配置参考](../../doc/setting_json/README.md) · [SDK 示例](../../doc/sdk_examples.md) · [Host 协议](../../doc/host_protocol.md) · [MCP 超时与重连](../../config/README.md#mcp-timeouts)
