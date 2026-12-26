# Austere 0.10.0 安装与升级指南

适用于包版本 `0.10.261226`，对应 Git 标签 `v0.10.261226`。从 0.9 升级请先看[备份与兼容性](#upgrade)。

[中文更新日志](changelog.zh.md) · [English release notes](changelog.md) · [日常操作](../../doc/user_guide.md)

## 第一次使用

安装后，在希望 Austere 操作的项目目录打开终端。准备好发放密钥的服务商名称、API Key 和模型 ID。使用自建网关时，还需要接口类型与最终 API 根地址。

### 安装

安装最新版可以直接使用 [README 中对应平台的命令](../../README_ZH.md#快速开始)。安装器会按需准备 uv 和 Python 3.12，校验下载的 wheel 后安装到独立工具环境。

若要固定使用本版，请在[本版发布页](https://github.com/wybiacx/Austere/releases/tag/v0.10.261226)下载 `austere-0.10.261226-py3-none-any.whl` 和 `austere.sha256`。

可以在安装前核对下载内容。macOS 用 `shasum -a 256 -c austere.sha256`，Linux 用 `sha256sum -c austere.sha256`。PowerShell 下用 `Get-FileHash .\austere-0.10.261226-py3-none-any.whl -Algorithm SHA256`，与清单中的摘要比较。若不一致，请停止安装。

校验通过后，用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 在下载目录执行以下命令，适用于 macOS、Linux 与 Windows PowerShell。

```sh
uv tool install --python 3.12 ./austere-0.10.261226-py3-none-any.whl
uv tool update-shell
```

重新打开终端，执行 `austere --version`，固定安装本版时应显示 `austere 0.10.261226`。CLI 工具环境与 Python 应用环境相互独立。如果要在自己的程序中 `import austere`，还需将 wheel 安装到该程序的环境。

### 配置与第一条回复

1. 在目标项目中运行 `austere`。首次使用时会出现英文设置向导。已配置可用默认服务的用户会直接进入会话，想主动更改配置可在终端运行 `austere init`。
2. 在 **Service** 中选择发放密钥的平台和地区。确认显示的 API 地址，再输入 **API key**。输入时没有回显。请勿在聊天输入框中粘贴密钥。
3. 在 **Model ID** 中输入服务商给出的完整模型名称。有建议值时可直接按回车。确认 **Save settings?** 后，首次启动的向导会进入会话，单独执行的 `austere init` 则保存后退出。
4. 输入「请只回复已连接」。看到回复代表服务端已经处理了实际请求，可能产生正常的模型费用。向导本身不会发送测试请求。

用 `/help` 查看命令，`/model` 临时切换模型，`/exit` 退出。在相同项目中运行 `austere --resume` 可恢复最近的会话。若恢复后正在等待输入，直接发新消息即可。

### 更换服务或账号

向导把默认服务和模型写入 `~/.austere/setting.json`，密钥以明文存放在仅限当前用户访问的 `~/.austere/credentials.json`。同一系统用户下的程序仍可能读取该文件。请勿提交、上传或分享凭据文件。

- 再次运行 `austere init` 可更换默认模型和密钥。已经建立的客户端可能仍使用原密钥，轮换后请重启依赖它的程序。
- 自定义服务请选择匹配的 **Custom** 接口。API 根地址可包含版本路径，如 `/v1`，不要追加 `/chat/completions` 等请求路径。网关返回重定向时，请核实最终地址。
- 向导配置的回环模型地址会直连本机。远程模型可以继续使用代理，包括监听在本机的代理。详细规则见[连接与鉴权](../../doc/setting_json/README.md#连接与鉴权)。

<a id="upgrade"></a>
## 从 0.9 升级

### 备份与兼容性

先停止正在写入存档的 CLI、SDK 和 Host 进程，记录 `austere --version` 的结果，保留旧安装包。将整个 `~/.austere/` 备份到受保护的位置。若用了自定义存储目录，也要一并备份。只复制 `runs.sqlite3` 会遗漏 `runs/` 下的运行数据。不要把备份提交到仓库。

| 当前用法 | 升级时需要做什么 |
|---|---|
| 使用 0.9 旧会话 | 两版快照均为 v6。升级后先用 `austere --resume` 验证一个已知会话。早于 0.9 的 v5 快照仍不支持直接加载。 |
| 已手写 `setting.json` 或使用环境变量 | 原配置仍可用，无需先运行向导。向导不会迁移原密钥。已有明确但错误的配置需要先修复。 |
| 通过网关访问模型 | 核对最终 API 根地址。所有 Anthropic Messages 请求和使用向导凭据的模型请求都不再自动跟随重定向。 |
| 集成 Python SDK | 如果应用依赖隐式默认模型，运行向导可能改变它使用的账号。需要隔离时自行提供模型设置并使用 `read_settings=False`，或指定独立的 `settings_file`。 |
| 解析 `rg` 或 `grep` 的返回值 | 直接使用 `ToolResult` 的程序应读取 `result.data`。展示文本已按文件分组，不能再当作 JSON 解码。 |
| 集成 stdio Host | 协议版本保持为 1。消息新增 `tool_calls`，仅调用工具的助手消息可能没有正文。按需更新前端展示逻辑。 |

### 安装与复核

用 uv 安装 CLI 的用户可重新运行本版安装脚本，或按上方步骤安装本版 wheel。源码用户切换到对应标签后执行 `uv sync`，再用 `uv run austere --version` 核对版本。SDK 用户还需更新应用环境中的依赖。

升级后，确认默认服务和模型正确，再恢复旧会话并发送一条消息。想尝试亮色主题可运行 `austere --theme light`。主会话默认接收当前本地时间，如需关闭，在原有配置中合并 `"context": {"time_reminder": false}`。

网页搜索仍默认使用 Tavily，可改用 DeepSeek。搜索凭据单独配置，主模型连接成功并不代表网页搜索已配置。详见[网页搜索](../../doc/setting_json/README.md#网页搜索)。

### 回退或卸载

1. 退出 0.10 的进程，单独保留升级后产生的新数据。恢复备份会使之后的会话暂时不可见。
2. 用 uv 安装 CLI 的用户在旧 wheel 所在目录执行 `uv tool install --python 3.12 --reinstall ./austere-0.9.261017-py3-none-any.whl`。若使用其他旧包，请换成原文件名和匹配的 Python 版本。
3. 恢复升级前的完整数据与配置目录。0.9 无法解析向导的新凭据引用，不要依赖它读取 0.10 的凭据文件。
4. 核对 `austere --version`，再从原项目恢复会话。程序回退不会撤销工作区文件的修改。

仅卸载 uv 管理的 CLI 可执行 `uv tool uninstall austere`。用户数据和凭据需单独管理，清理前先确认是否仍有 SDK 应用在使用。

## 嵌入应用

- [Python SDK 示例](../../doc/sdk_examples.md#注册宿主工具)展示如何注册宿主工具。宿主负责实际执行和权限边界。
- [Host 工具协议](../../doc/host_protocol.md#host-tools)说明工具声明和交互响应。[历史记录](../../doc/host_protocol.md#host-history-tools)说明如何展示结果和截断信息。
- MCP 调用断线后不会自动重放，下一次调用可触发重连。超时后请先核实远端操作是否已执行，再决定是否重试。见[MCP 超时](../../config/README.md#mcp-timeouts)。
