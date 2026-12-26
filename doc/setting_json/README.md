# 配置 `~/.austere/setting.json`

用这个文件选择模型，设置模型参数，并配置审查、网页阅读、网页搜索、探索子代理和角色等可选功能。
**首次使用只需阅读“快速开始”。** 其他设置可以在需要时添加。

- [快速开始](#快速开始)：用向导选择服务和模型。
- [手动配置示例](#手动配置示例)：为 DeepSeek 设置多个模型和辅助任务。
- [常见任务](#常见任务)：添加模型、切换默认模型、修改参数。
- [完整参考](#完整参考)：查字段位置、默认值、取值限制和优先级。
- [常见问题](#常见问题)：配置不生效或启动失败时检查什么。

## 快速开始

按[安装指南](../user_guide.md#安装与启动)安装后，在目标项目运行 `austere`。首次使用时选择服务商、输入密钥和模型名称即可，不需要创建配置文件。用 `austere init` 可以重新配置。向导生成的模型别名与输入的模型 ID 相同。

配置在启动时读取。默认文件 `~/.austere/setting.json` 存放服务地址、模型和选择项，独立的 `~/.austere/credentials.json` 保存密钥。查看[连接与鉴权](#连接与鉴权)了解生效范围。请勿分享凭据文件。

### 仅使用环境变量

已有 `DEEPSEEK_API_KEY` 时可以直接运行 `austere`。只有 `OPENROUTER_API_KEY` 时，运行 `austere --provider openrouter`。想将内置 OpenRouter 设为默认服务时，最小配置如下。已有配置时按需合并。

```json
{ "active": { "provider": "openrouter" } }
```

## 手动配置示例

以下步骤以 DeepSeek 为例。使用其他服务时，先看[接口类型与预设](#接口类型与预设)。

### 1. 设置密钥

在启动 Austere 的终端中设置环境变量。将占位文本替换为自己的密钥：

```bash
export DEEPSEEK_API_KEY="replace-with-your-key"
```

也可以在启动工作目录的 `.env` 中设置。CLI 读取 `.env` 时，会用文件值覆盖同名的终端环境变量。
不要将真实密钥写入提交、日志或聊天。检查密钥时，只确认“已设置”或“未设置”。

### 2. 保存配置

创建配置目录：

```bash
mkdir -p ~/.austere
```

用编辑器打开 `~/.austere/setting.json`。如果文件已存在，请保留原有配置，按需合并，不要直接覆盖。

**完整文件示例：** 配置两种真实模型、三个模型别名。主会话默认使用 `flash`。

```json
{
  "active": { "provider": "deepseek", "model": "flash" },
  "safety_review": {
    "provider": "deepseek",
    "model": "flash-review",
    "timeout_seconds": 30
  },
  "web_fetch": {
    "provider": "deepseek",
    "model": "flash-review",
    "timeout_seconds": 180
  },
  "subagent": {
    "provider": "deepseek",
    "model": "flash",
    "timeout_seconds": 1200,
    "max_concurrent": 8
  },
  "providers": {
    "deepseek": {
      "preset": "deepseek",
      "api_key_env": "DEEPSEEK_API_KEY",
      "defaults": {
        "temperature": 0.1,
        "token_budget": 1000000,
        "compact_threshold": 0.9
      },
      "models": {
        "pro": {
          "model_name": "deepseek-v4-pro",
          "params": { "reasoning_effort": "max" },
          "capabilities": { "vision": false, "context_window": 1000000 }
        },
        "flash": {
          "model_name": "deepseek-flash",
          "params": { "reasoning_effort": "max" },
          "capabilities": { "vision": true, "context_window": 1000000 }
        },
        "flash-review": {
          "model_name": "deepseek-flash",
          "params": { "reasoning_effort": "high" },
          "capabilities": { "vision": true, "context_window": 1000000 }
        }
      }
    }
  }
}
```

这两种模型的上下文窗口均为 1,000,000 tokens，示例也将工作上下文预算设为 1,000,000。
`deepseek-v4-pro` 当前不支持视觉，`deepseek-flash` 支持视觉，因此分别设置 `vision: false` 和 `vision: true`。

| 模型别名 | 真实模型名 | 推理强度 | 本例用途 |
|---|---|---|---|
| `pro` | `deepseek-v4-pro` | `max` | 可手动切换的主模型。 |
| `flash` | `deepseek-flash` | `max` | 默认主会话模型和 `subagent`。 |
| `flash-review` | `deepseek-flash` | `high` | `safety_review` 和 `web_fetch`。 |

`deepseek` 是提供方别名；`pro`、`flash` 和 `flash-review` 是模型别名，供配置和命令选择。
`model_name` 才是发给服务端的真实模型名。同一个真实模型可以配置多个别名，分别使用不同参数。
`preset: "deepseek"` 已提供 API 地址和开启 thinking 的默认参数，无需在每个模型中重复填写。
审查配置仅在 `auto_edits` 模式下生效；这里显式将审查时限设为 30 秒，程序默认值仍为 12 秒。

配置必须是 **JSON**，不支持注释和尾逗号。本文标为“配置片段”的示例不能直接替代整个文件。

### 3. 启动并确认选择

安装后运行：

```bash
austere
```

从源码仓库运行时，使用 `uv run python -m austere`。进入 TUI 后，用 `/model` 查看当前模型和可选模型。
命令操作见[模型切换指南](../user_guide.md#model-switching)。

**生效规则：**

- 文件不存在时，默认使用内置 DeepSeek 配置；仍需提供密钥。
- 文件存在但 JSON 或已校验的配置字段无效时，报错，不静默改用默认配置。
- 文件在启动时读取一次。修改文件后，重新启动才能加载新设置。
- `/model` 和 `/effort` 只调整当前进程，不修改文件，也不重新读取文件。

需要多个服务的示例时，参考 [setting.example.json](./setting.example.json)。它是多提供方模板，不是必填字段清单。
按实际服务修改模型、地址和凭据；不需要为未使用的服务预先设置密钥。

## 常见任务

| 要做什么 | 操作或入口 |
|---|---|
| 添加模型，修改默认选择 | 按下面的[添加与选择模型](#添加与选择模型)操作。 |
| 接入 OpenRouter、Anthropic、OpenAI 或本地服务 | 先选择[接口类型与预设](#接口类型与预设)，再填写提供方配置。 |
| 修改温度、输出长度等请求参数 | 写入模型的 `params`，见[修改模型参数](#修改模型参数)。 |
| 调整推理强度 | 会话内用 `/effort`；配置菜单见[自定义可选推理档位](#自定义可选推理档位)。 |
| 调整上下文或自动压缩 | 设置模型顶层的 `token_budget` 和 `compact_threshold`，见[运行参数](#运行参数)。 |
| 为审查、网页阅读或探索选择独立模型 | 见[辅助模型](#辅助模型)。 |
| 切换网页搜索后端或配置搜索密钥 | 见[网页搜索](#网页搜索)。 |
| 更换助手角色 | 见[角色设置](#角色设置)。 |
| 允许 shell 写入工作区外的目录 | 见[沙箱可写目录](#沙箱可写目录)。 |
| 在亮色终端里使用亮色配色 | 见[终端主题](#终端主题)。 |
| 从 SDK 使用或忽略配置文件 | 见[SDK](#sdk)。 |

### 添加与选择模型

例如，为 Pro 增加一个使用 `high` 强度的别名，不改变手动配置示例中的 `pro` 配置。

**配置片段：** 将下面的条目加入 `providers.deepseek.models`，保留已有模型。

```json
{
  "pro-high": {
    "model_name": "deepseek-v4-pro",
    "params": { "reasoning_effort": "high" },
    "capabilities": { "vision": false, "context_window": 1000000 }
  }
}
```

将它设为默认模型时，修改顶层 `active`。显式配置的审查、网页阅读和子代理模型不受影响。

**配置片段：** 合并到文件顶层。

```json
{
  "active": { "provider": "deepseek", "model": "pro-high" }
}
```

只想覆盖一次启动的选择时，不必修改 `active`：

```bash
austere --provider deepseek --model pro-high
```

文件中定义的提供方使用**模型别名**。如果选择的是未在文件中定义的内置预设，则 `--model` 使用真实模型名。
省略模型时的选择规则见[模型选择与优先级](#优先级)。

### 修改模型参数

下例将 Pro 的工作上下文预算主动收窄到 200,000，不改变模型支持 1,000,000 上下文的能力声明。

**配置片段：** 将这些字段合并到 `providers.deepseek.models.pro`。

```json
{
  "params": {
    "temperature": 0.2,
    "reasoning_effort": "high"
  },
  "token_budget": 200000,
  "compact_threshold": 0.85
}
```

`params` 中的字段交给模型接口处理。`token_budget` 等运行参数供 Austere 使用，写在模型顶层，不放入 `params`。
多个模型需要相同设置时，可放入提供方的 `defaults`。具体覆盖方式见[参数合并](#参数合并)。

## 完整参考

按层级查字段：[顶层](#顶层结构) → [提供方](#提供方字段) → [模型](#模型字段)。
按用途查规则：[鉴权](#连接与鉴权)、[生成参数](#生成参数)、[推理选项](#自定义可选推理档位)、[运行参数](#运行参数)、[能力声明](#模型能力)。

### 顶层结构

顶层字段均可省略。不需要某项功能时，不必复制对应配置。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `active` | 默认提供方和模型。 | 未指定提供方时选择 `deepseek`。 | 对象，见下方选择规则。 |
| `providers` | 命名的提供方配置。 | `{}`；内置预设仍可使用。 | 别名到[提供方对象](#提供方字段)的映射。 |
| `llm_user_agent` | LLM SDK 请求的 `User-Agent`。 | 回退到 `LLM_USER_AGENT`。 | 字符串，如 `austere/0.1`。 |
| `safety_review` | `auto_edits` 模式的命令审查模型。 | 使用主会话模型配置。 | 见[命令审查](#命令审查)。 |
| `web_fetch` | 网页阅读模型与时限。 | 使用调用开始时的主模型配置。 | 见[网页阅读](#网页阅读)。 |
| `web_search` | 网页搜索后端、凭据与默认结果数。 | Tavily，`max_results=5`。 | 见[网页搜索](#网页搜索)。 |
| `subagent` | 探索子代理的模型、时限和并发数。 | 跟随主会话的模型选择。 | 见[探索子代理](#探索子代理)。 |
| `sandbox` | shell 沙箱的额外可写目录。 | 不添加目录。 | 见[沙箱可写目录](#沙箱可写目录)。 |
| `prompts` | 默认角色与自定义角色文件。 | 内置 `react` 工程助手。 | 见[角色设置](#角色设置)。 |
| `tui` | 终端界面选项。 | 主题为 `auto`。 | 见[终端主题](#终端主题)。 |
| `context` | 运行时上下文选项。 | 注入当前时间。 | 见[时间上下文](#时间上下文)。 |

`active` 的字段：

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `provider` | 提供方选择。 | `deepseek`。 | `providers` 中的别名，或内置 `deepseek` / `openrouter`。 |
| `model` | 模型选择。 | 可省略，见[优先级](#优先级)。 | 设置它时必须同时设置 `provider`；文件提供方用模型别名，内置预设用真实模型名。 |

### 提供方字段

位置：`providers.<提供方别名>`。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `type` | 使用哪种 API 接口。 | 没有 `preset` 时必填。 | 三种值见[接口类型与预设](#接口类型与预设)。 |
| `preset` | 复用内置连接和参数默认值。 | 不使用预设。 | `deepseek` 或 `openrouter`；若同时写 `type`，必须与预设一致。 |
| `preset_options` | 预设专用选项。 | `{}`。 | 当前支持 OpenRouter 的 `openrouter_session` 布尔值。 |
| `base_url` | API 地址。 | 普通 `chat_completions` 必填。 | 其他类型的回退地址见下表。 |
| `credential_ref` | 向导生成的用户凭据引用。 | 默认不使用。 | 需要固定的 `base_url`，与 `api_key_env`、`api_key` 互斥。 |
| `api_key_env` | 保存密钥的环境变量名。 | 使用[鉴权回退规则](#连接与鉴权)。 | 填变量名，不是密钥值。 |
| `api_key` | 直接提供密钥。 | 未设置。 | 字符串；不推荐在文件保存真实密钥。 |
| `enabled` | 是否允许选择此提供方。 | `true`。 | 布尔值；选择被禁用的提供方会报错。 |
| `defaults` | 提供方内所有模型的回退参数。 | `{}`。 | 生成参数及四个运行参数，见[参数位置](#键的四个类别)。 |
| `models` | 命名的模型配置。 | `{}`。 | 别名到[模型对象](#模型字段)的映射；使用此提供方前需有可用模型。 |

### 模型字段

位置：`providers.<提供方别名>.models.<模型别名>`。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `model_name` | 服务端真实模型名。 | 必填。 | 非空字符串。 |
| `enabled` | 是否允许选择此模型。 | `true`。 | 布尔值；显式选择被禁用的模型会报错。 |
| `params` | 模型生成参数。 | `{}`，继承提供方默认值。 | 对象；参数需符合接口和模型要求。 |
| `capabilities` | 修正模型能力声明。 | 继承接口默认能力。 | 见[模型能力](#模型能力)。 |
| `reasoning_options` | 自定义推理选项菜单。 | 使用模型推荐或接口默认选项。 | 见[自定义可选推理档位](#自定义可选推理档位)。 |
| `token_budget` | 工作上下文预算。 | 模型值 > `defaults` > 内置默认。 | 整数，见[运行参数](#运行参数)。 |
| `compact_threshold` | 自动压缩阈值。 | 模型值 > `defaults` > `0.9`。 | 有限数值，`0 < 值 <= 1`。 |
| `max_steps` | 引擎步数上限。 | 模型值 > `defaults` > `null`。 | 整数或 `null`；未配置时不限制。 |
| `retry_delays` | 请求重试间隔。 | 模型值 > `defaults` > 内置梯度。 | 非空的有限正数数组，单位为秒。 |

<a id="type--只有三种-api-形状"></a>
<a id="preset--复用内置特化-provider"></a>
<a id="内置-preset--adapter-kind-翻译"></a>
### 接口类型与预设

`type` 是 **API 接口类型**，不是厂商名。`preset` 是 Austere 为特定服务提供的预设。

| `type` | 适用服务 | `base_url` 回退值 |
|---|---|---|
| `chat_completions` | OpenAI Chat Completions 兼容服务，包括 DeepSeek、OpenRouter、vLLM 等。 | 普通配置必须填写；使用预设时可省略。 |
| `anthropic_messages` | Anthropic Messages。 | `ANTHROPIC_BASE_URL` → `https://api.anthropic.com`。 |
| `openai_responses` | OpenAI Responses。 | `OPENAI_BASE_URL` → `https://api.openai.com/v1`。 |

内置预设都基于 `chat_completions`。不能把 `deepseek` 或 `openrouter` 写入 `type`。

| `preset` | 地址回退 | 生成默认值 |
|---|---|---|
| `deepseek` | `DEEPSEEK_BASE_URL` → `https://api.deepseek.com/v1` | `extra_body.thinking.type="enabled"`、`reasoning_effort="high"`。 |
| `openrouter` | `OPENROUTER_BASE_URL` → `https://openrouter.ai/api/v1` | `extra_body.reasoning.effort="medium"`，自动附加当前 run 的 `session_id`。 |

文件里的 `base_url` 优先于上表的回退值。普通 `type` 配置不会自动获得预设的专用生成参数或专用行为。
向导创建的服务默认让模型自行决定采样参数。未使用凭据引用的原有配置会先得到 `temperature=0.3`，再按文件参数覆盖；接口仍可能过滤它，见[生成参数](#生成参数)。

**配置片段：** 将下面的条目加入顶层 `providers`，接入本地 Chat Completions 服务。

```json
{
  "local": {
    "type": "chat_completions",
    "base_url": "http://127.0.0.1:8000/v1",
    "api_key": "not-needed",
    "models": {
      "qwen": { "model_name": "Qwen3.6-27B" }
    }
  }
}
```

根据本地服务修改地址和真实模型名。`not-needed` 只适用于无需鉴权的本地服务。
如果服务需要鉴权，请改用 `api_key_env`。接入其他服务可参考[多提供方模板](./setting.example.json)。

#### OpenRouter 会话标识

OpenRouter 预设默认把当前 Austere `run.id` 写入 `extra_body.session_id`，帮助服务端保持路由并提高缓存命中机会。
同一 run 的值保持不变，恢复后延续；`/clear` 或新 run 会生成新值。
显式配置的 `extra_body.session_id` 优先，不建议长期共用同一个固定值。

**配置片段：** 合并到使用 `preset: "openrouter"` 的提供方对象，关闭自动会话标识。

```json
{
  "preset_options": { "openrouter_session": false }
}
```

<a id="键的四个类别"></a>
### 参数位置

| 参数类别 | 写在哪里 | 是否进入模型请求 |
|---|---|---|
| 连接与鉴权 | 提供方的 `base_url`、`api_key_env` 等；顶层 `llm_user_agent`。 | 用于构造连接和请求头。 |
| 生成参数 | 模型 `params`，或提供方 `defaults`。 | 交给接口适配器处理。 |
| 运行参数 | 模型顶层，或提供方 `defaults`。 | 不作为生成参数发送。 |
| 模型能力 | 模型的 `capabilities`。 | 控制本地校验和请求处理。 |

不要将运行参数放入 `params`，也不要在 `defaults` 中配置 `capabilities`。
`defaults` 中只有 `token_budget`、`compact_threshold`、`max_steps`、`retry_delays` 会被识别为运行参数。

<a id="1-传输--鉴权"></a>
### 连接与鉴权

**向导生成的服务**使用 `credential_ref`。密钥以明文存放在用户目录，macOS / Linux 文件权限为 `0600`，Windows 仅授予当前用户访问权限。同一系统账号下运行的进程仍可能读取文件。不要提交、上传或将该文件内容粘贴到对话中。

CLI 和 Python SDK 默认共用向导保存的模型和凭据。SDK 的 `read_settings=False` 禁止读取默认配置。显式指定的独立配置文件不能使用个人凭据引用，stdio Host 也不自动读取个人配置。

- **地址和账号**。向导把密钥绑定到服务协议和地址。项目 `.env`、shell 中的密钥、地址和 SDK 自定义请求头不能替换向导保存的鉴权信息。发送前会按绑定的凭据设置鉴权头，并移除冲突的鉴权、组织及项目请求头。密钥缺失、文件权限不正确或绑定不匹配时会报错，不回退到环境变量。
- **代理选择**。使用向导凭据访问 `localhost` 或回环 IP（如 `127.0.0.1`、`::1`）时，模型请求直接连接本机，不经过项目 `.env` 或系统环境指定的代理。远程服务和未使用向导凭据的配置沿用 SDK 原有代理规则。判断依据是模型服务地址。例如，远程 HTTPS 模型仍可通过 `HTTPS_PROXY=http://127.0.0.1:7890` 使用本机代理，端口按实际情况填写。要让个别远程服务直连，可将其主机名加入 `NO_PROXY`。
- **重定向**。使用向导凭据的模型请求和所有 Anthropic Messages 模型请求都不自动跟随 HTTP 重定向。若网关返回跳转，请核实并配置最终 API 根地址。向导用户可运行 `austere init` 重新配置。
- **更换密钥**。再次配置同一向导服务时，若协议和地址未变且凭据引用由该服务独占，向导沿用原引用。已创建的客户端仍持有原密钥，之后切换模型或新建客户端时可读取新密钥。若原引用由多个服务共用，向导为本次配置分配独立引用，其他服务继续使用原密钥。重启才能加载新增模型和默认选择。
- **保存失败**。向导在轮换密钥前检查设置能否编码为 UTF-8。若随后写入 `setting.json` 抛出异常，向导会尝试恢复原凭据并报告错误。

**未使用凭据引用的手写配置**按以下顺序解析密钥。

1. 如果设置了 `api_key_env`，先读取它指定的环境变量。
2. 如果该变量未设置或为空，则尝试内联 `api_key`。
3. 如果两者都未配置，则尝试预设或接口对应的默认环境变量。

**注意：** 显式设置了 `api_key_env`，但变量不可用且没有内联密钥时，会报错，不会换用另一个默认账号。

| 预设或接口 | 默认密钥环境变量 |
|---|---|
| `deepseek` | `DEEPSEEK_API_KEY` |
| `openrouter` | `OPENROUTER_API_KEY` |
| `anthropic_messages` | `ANTHROPIC_API_KEY` |
| `openai_responses` | `OPENAI_API_KEY` |
| 普通 `chat_completions` | 无；手写时需要 `api_key_env` 或 `api_key`。 |

`llm_user_agent` 控制 LLM SDK 的 `User-Agent`。文件未设置时读取 `LLM_USER_AGENT`。
Austere 的密钥检查只应报告是否存在，不应输出内容、长度或任何变换形式。

<a id="2-生成参数raw-透传给-llm-请求"></a>
### 生成参数

生成参数包括 `temperature`、`max_tokens`、`reasoning_effort`、`thinking`、`output_config`、`extra_body` 等。
它们不是跨接口通用的字段：最终发送哪些参数，由接口适配器、能力声明和服务端支持共同决定。

例如，Anthropic Messages 会忽略 `reasoning_effort`、`extra_body`、`response_format`、`stream_options` 和 `parallel_tool_calls`。
开启 `thinking.type="enabled"` 或 `"adaptive"` 时，它还会过滤 `temperature`。
`cache_control` 则是 Austere 的接口开关，不会作为顶层参数发送给 Anthropic。

#### 参数合并

优先级为：**模型 `params` > 提供方 `defaults` > 内置生成默认值**。

| 情况 | 合并方式 |
|---|---|
| 普通字段，包括 `thinking`、`output_config` | 后者整值替换前者，不递归合并。 |
| `extra_body` 两侧都是对象 | 递归合并，同名叶子字段由后者覆盖。 |
| 普通 `params` 中写 `null` | 这是一个值，不是删除指令。 |
| `reasoning_options` 补丁中写 `null` | 删除对应字段，见[推理选项](#自定义可选推理档位)。 |

如果某些模型不需要共同的生成参数，请把该参数从 `defaults` 移到需要它的各个模型 `params` 中。
不要依靠 `null` 删除继承值。DeepSeek 预设有专门处理：配置 `extra_body.thinking.type="disabled"` 时，会移除顶层 `reasoning_effort`。

#### Anthropic thinking / effort

Anthropic 使用 `thinking` 和 `output_config.effort`，不使用 Chat Completions 风格的 `reasoning_effort`。

**配置片段：** 将下面的模型条目加入一个 `type: "anthropic_messages"` 提供方的 `models`。

```json
{
  "sonnet-thinking": {
    "model_name": "claude-sonnet-4-6",
    "params": {
      "max_tokens": 64000,
      "thinking": { "type": "adaptive" },
      "output_config": { "effort": "medium" }
    }
  }
}
```

- `adaptive` 让模型自行分配思考量，`output_config.effort` 调整推理强度。
- 支持的强度取决于具体模型，不能把 `low`、`medium`、`high`、`xhigh`、`max` 都视为每个模型可用。
- Sonnet 4.6 支持 adaptive thinking；Sonnet 4.5 使用旧式 manual thinking，不能直接套用此例。
- 旧式写法为 `thinking: {"type": "enabled", "budget_tokens": 10000}`，例如与 `max_tokens: 16000` 配合使用。
  使用此配置前，确认模型支持 manual thinking。Austere 的推理选项要求预算至少为 1024，且小于有效输出上限。
- 开启 thinking 时，不发送 `temperature`。未开启时，适配器会保留它。适配器通过 SDK 的扩展请求体传递配置中保留的 `temperature`、`top_p` 和 `top_k`，仍需确认模型接受这些参数。

模型支持范围见 [Anthropic API 说明](https://platform.claude.com/docs/en/claude_api_primer)。
不同模型的同名强度不代表相同 token 预算，本地解析成功也不保证远端接受。

#### Anthropic prompt caching

Austere 默认添加 `{"type": "ephemeral"}` 缓存标记：一个放在 system 末块，另一个放在最后一个可缓存消息块。
没有相应内容时，不会强行添加两个标记。thinking 块不能承载标记，Austere 会向前查找可缓存块。

在模型 `params` 或提供方 `defaults` 中设置 `cache_control`：

| 设置 | 行为 |
|---|---|
| 不写 | 使用默认 `ephemeral` 标记；有效期由 API 默认规则决定。 |
| `false` | 不添加标记；system 保持字符串形式。 |
| `{"type": "ephemeral", "ttl": "1h"}` | 用此对象作为标记，例如请求一小时有效期。 |

**配置片段：** 合并到 Anthropic 模型的 `params`，关闭缓存标记。

```json
{
  "cache_control": false
}
```

兼容网关不支持 block 级 `cache_control` 时，请关闭它。有效期、最低缓存长度和计费以供应商规则为准，
参见 [Anthropic 缓存文档](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)。

缓存标记不保证命中。摘要替换旧历史、历史图片移出上下文、前缀低于模型门槛等情况，都可能造成未命中。
可通过 usage 中的 `cache_hit_tokens` 和 `cache_write_tokens` 观察结果。
压缩请求保留当前 system、工具和历史前缀，只在末尾追加摘要任务；实现见[上下文参考](../agent_reference.md#summary-compaction)。

<a id="会话内切换model-与-effort"></a>
### 自定义可选推理档位

`/model` 和 `/effort` 使用启动时加载的模型配置。命令操作及切换限制见[用户指南](../user_guide.md#model-switching)。
本节说明模型字段 `reasoning_options`。

| 写法 | 菜单和直接输入行为 |
|---|---|
| 不写 | 优先使用已知模型的推荐选项，否则按接口类型提供选项。模型表不是允许调整的白名单。 |
| `{}` | 关闭推理强度调整，包括原生强度直接输入。 |
| 非空对象 | 替换推荐菜单；原生参数路径明确时，仍允许输入菜单外强度。 |

`capabilities.reasoning=false` 会关闭强度调整。配置了 `budget_tokens` 或 reasoning `max_tokens` 的模型不自动转换成强度档位，
只接受显式命名的补丁。已知 DeepSeek 模型或预设不因使用代理域名而失去选项。

**配置片段：** 合并到上面的 `sonnet-thinking` 模型对象。

```json
{
  "reasoning_options": {
    "off": {
      "thinking": { "type": "disabled", "budget_tokens": null },
      "output_config": { "effort": null }
    },
    "high": {
      "thinking": { "type": "adaptive", "budget_tokens": null },
      "output_config": { "effort": "high" }
    }
  }
}
```

**补丁规则：**

- 选项名必须非空，不能使用保留名 `default`。每个选项必须有非空补丁对象。
- 菜单中的 `default` 恢复该模型的**配置默认值**，不是供应商默认值。上例的配置默认强度是 `medium`。
- 每次从原始模型配置重新应用补丁，不累积上次调整。对象递归合并，`null` 删除对应键，其他路由参数保持不变。
- 只能修改推理参数，不能修改地址、密钥、模型、能力或运行预算。
- 强度与 token 预算互斥时，必须用 `null` 清除旧设置。Anthropic manual thinking 的预算必须至少为 1024，且小于有效 `max_tokens`。

**原生参数路径：**

| 接口或预设 | 默认强度路径 | 补丁允许的顶层键 |
|---|---|---|
| Chat Completions / DeepSeek | `reasoning_effort` | `reasoning_effort`、`extra_body`。 |
| OpenRouter | `extra_body.reasoning.effort` | `reasoning_effort`、`extra_body`。 |
| Responses | `reasoning.effort` | `reasoning`、`reasoning_effort`；`reasoning` 只支持设置 effort。 |
| Anthropic | `output_config.effort` | `thinking`、`output_config`；后者只允许修改 `effort`。 |

`extra_body` 补丁只允许其下的 `reasoning`、`thinking`、`reasoning_effort`，不是任意请求字段入口。
已配置的兼容原生路径优先。多套路径有冲突值时，不自动推断；可用显式补丁清除冲突。

Chat Completions 系接口中，`extra_body.reasoning_effort` 覆盖顶层同名值，默认强度显示也遵循此规则。
自动改档会清除这个旧覆盖值，但保留其他路由字段。未知 Anthropic 模型不会被自动改成 adaptive thinking。

#### 远端拒绝与恢复

本地配置成功不代表服务端支持对应参数。Austere 不会自动降低强度或更换模型。
满足首个流式片段前的参数拒绝、没有待处理工具等条件时，才可在同一模型上用 `/effort` 修复后 `/resume`。
完整条件见[参数拒绝后的恢复](../user_guide.md#参数拒绝后的恢复)。

<a id="3-runtime框架自用不进请求"></a>
### 运行参数

这些参数供 Austere 使用，不作为生成参数发送。可以放在提供方 `defaults` 中，也可以在模型顶层覆盖。
模型字段省略或为 `null` 时，继续继承提供方值；不是清除继承值。

| 字段 | 默认值 | 取值与效果 |
|---|---|---|
| `token_budget` | 按预设或接口取值，见下表。 | 整数；工作上下文预算，不是整个任务累计 token 或费用上限。`<= 0` 关闭自动压缩。 |
| `compact_threshold` | `0.9`。 | 有限数值，`0 < 值 <= 1`。不接受布尔值、0、NaN 或无穷值。 |
| `max_steps` | `null`，不限制。 | 引擎图节点执行的步数上限，不等于对话轮数或工具调用次数。 |
| `retry_delays` | `[1, 2, 5, 5, 15, 15, 15, 30, 30]`。 | 非空的有限正数数组；数组长度是最大重试次数，总尝试次数为长度加一。 |

**内置上下文预算：**

| 选择方式 | `token_budget` 默认值 |
|---|---:|
| `preset: "deepseek"` 或内置 DeepSeek | 1,000,000 |
| `preset: "openrouter"` 或内置 OpenRouter | 200,000 |
| 普通 `chat_completions` | 200,000 |
| `anthropic_messages` | 1,000,000 |
| `openai_responses` | 200,000 |

如果设置了 `capabilities.context_window`，启动时会取它与 `token_budget` 的较小值。
**正的有效预算必须大于 40,000。** 禁用自动压缩应设置 `token_budget <= 0`，不能设置 `compact_threshold=0`。
实际触发点还受摘要所需余量约束，不只是预算乘以阈值；算法与失败处理见[摘要压缩契约](../agent_reference.md#summary-compaction)。
不提供额外预留量配置或小窗口兜底开关，CLI/SDK 使用同一规则。

重试响应带有 `Retry-After` 时，优先采用它，最多等待 60 秒；没有该响应头时，才使用 `retry_delays`。
该头支持秒数和 HTTP 日期。数组中的 `1e309`、NaN 等非有限值无效。
服务频繁过载时，可按需要增加后段等待，例如 `[1, 2, 5, 15, 30, 60, 60]`。
`retry_delays` 没有 CLI 选项，但 SDK/headless 可以显式覆盖。

<a id="4-能力-capabilitiesmodel-级可选"></a>
### 模型能力

`capabilities` 描述模型支持什么，不会自动替你配置 API 参数，也不能让服务端获得本来不支持的功能。
只覆盖明确设置的字段，其余沿用接口默认能力。

| 写法 | 含义 |
|---|---|
| 不写或 `null` | 继承接口默认值，不表示关闭。 |
| `false` | 明确声明不支持该能力。 |
| `true` | 明确声明支持该能力。 |

| 字段 | 类型 | 作用 |
|---|---|---|
| `tool_calling` | 布尔值 | `false` 时，携带工具或已有工具调用历史的请求会报错。 |
| `json_mode` | 布尔值 | JSON 模式能力；当前主要作为元数据。 |
| `structured_output` | 布尔值 | 结构化输出能力；当前主要作为元数据。 |
| `reasoning` | 布尔值 | `false` 时关闭强度调整，过滤适配器识别的推理开关，不回传历史推理块。 |
| `vision` | 布尔值 | `false` 时拒绝图片输入。`read_file` 返回图片还要求它明确为 `true`。 |
| `stream_usage` | 布尔值 | 流式用量报告能力；当前主要作为元数据。 |
| `parallel_tool_calls` | 布尔值 | `false` 时过滤同名请求参数；接口也可能始终忽略该参数。 |
| `context_window` | 整数 | 收窄运行时上下文预算。 |
| `max_output_tokens` | 整数 | 将请求的 `max_tokens` / `max_output_tokens` 限制到此上限。 |

`reasoning=false` 不是任意原生参数的删除开关。例如，Anthropic 会过滤 `thinking`，但仍会传递静态配置中的 `output_config`。
需要移除原生强度时，也要检查并修改 `params`。

<a id="adapter-默认能力"></a>
#### 接口默认能力

下表是 Austere 的接口默认值，不是所有真实模型的能力保证。`null` 表示未声明。

| 能力 | Chat Completions（含两种预设） | Anthropic Messages | OpenAI Responses |
|---|---|---|---|
| `tool_calling` | `true` | `true` | `true` |
| `json_mode` | `true` | `false` | `true` |
| `structured_output` | `null` | `null` | `true` |
| `reasoning` | `null` | `true` | `true` |
| `vision` | `null` | `true` | `true` |
| `stream_usage` | `true` | `true` | `true` |
| `parallel_tool_calls` | `true` | `true` | `true` |
| `context_window` | `null` | `1000000` | `200000` |
| `max_output_tokens` | `null` | `null` | `null` |

**配置片段：** 合并到确认支持图片输入的模型对象，允许 `read_file` 返回图片。

```json
{
  "capabilities": {
    "vision": true,
    "context_window": 128000,
    "max_output_tokens": 8192
  }
}
```

普通 Chat Completions 默认未声明 `vision`。这时接口层不会仅凭能力声明拒绝图片，但 `read_file` 只返回图片元信息。
不要仅为了绕过限制而设置 `true`；先确认实际模型支持图片。

### 辅助模型

这三项都引用已有的提供方和模型，不在各自小节重复定义模型参数。
文件提供方使用模型别名，未在文件中定义的内置预设使用真实模型名。
指定 `provider` 后，省略 `model` 时按[模型选择规则](#优先级)解析，不套用主会话的模型别名。

<a id="safety_review--命令安全审查的审查模型auto_edits-档"></a>
#### 命令审查

`safety_review` 只用于 `auto_edits` 模式；`manual` 和 `auto` 不调用审查模型。
未配置时，使用主会话模型配置，但单独创建客户端。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `provider` | 审查模型所在提供方。 | 配置此节时必填。 | 已配置别名或内置预设。 |
| `model` | 审查模型。 | 可省略。 | 所选提供方的模型别名，或内置预设的真实模型名。 |
| `timeout_seconds` | 单次审查时限，单位为秒。 | `12`。 | 正数。 |

**配置片段：** 合并到文件顶层，使用手动配置示例中的 `flash-review`（`deepseek-flash`，`high` 强度）。

```json
{
  "safety_review": {
    "provider": "deepseek",
    "model": "flash-review",
    "timeout_seconds": 30
  }
}
```

审查模型的密钥在首次审查时解析。缺少密钥不会阻断主会话启动，但审查会变为“不可用”，保留错误并转人工审批。
无效的节类型、别名或时限则在启动时校验。

审查结果为 `safe` 只批准当次命令；其他结果或失败转人工。审查不是安全保证，命令输出仍可能发往模型服务商。
host/sandbox 对应的提示配置及审批边界见[审批契约](../agent_reference.md#approval)。

<a id="web_fetch--网页问答的独立阅读模型"></a>
#### 网页阅读

`web_fetch` 配置独立的网页阅读模型。它支持网页和网络文本，不支持 PDF、图片或本地文件。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `provider` | 阅读模型所在提供方。 | 继承调用开始时的主模型配置，包括当前推理设置。 | 已配置别名或内置预设。 |
| `model` | 阅读模型。 | 可省略。 | 设置时必须同时设置 `provider`。 |
| `timeout_seconds` | 获取、阅读、汇总和重试的总时限。 | `180` 秒。 | 有限正数。 |

**配置片段：** 合并到文件顶层，使用手动配置示例中的 `flash-review`（`deepseek-flash`，`high` 强度）。

```json
{
  "web_fetch": {
    "provider": "deepseek",
    "model": "flash-review",
    "timeout_seconds": 180
  }
}
```

如果希望阅读模型跟随主会话，请删除此节的 `provider` 和 `model`，只保留 `timeout_seconds`。

- 显式配置有误时，不静默回退到主模型。
- 每次问题使用独立客户端，不携带主会话历史、工具、记忆或项目指令。查询同步返回，不创建后台任务。
- `/model` 或 `/effort` 只影响后续未独立配置的查询，不改变正在阅读的查询。
- 同一 run 缓存网页，恢复或回滚后仍复用；不缓存问题答案，没有 TTL 或刷新参数。新 run 重新获取。
- 长页面受分段、输入及总时限预算限制，读取不完整时返回已有发现并说明限制。不额外覆盖模型的输出长度或思考预算。

分段阅读、缓存和结果记录机制见[网页问答参考](../agent_reference.md#web-page-questions-and-cache)。

<a id="subagent--派生只读探索子-agent-的模型与预算"></a>
#### 探索子代理

`subagent` 配置 `explore` 使用的只读子代理。子代理收集事实与证据，主代理负责评价和决策。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `provider` | 子代理模型所在提供方。 | 继承主会话的提供方和模型选择。 | 已配置别名或内置预设。 |
| `model` | 子代理模型。 | 可省略。 | 设置时必须同时设置 `provider`。 |
| `timeout_seconds` | 单次探索总时限。 | `1200` 秒。 | 正数。 |
| `max_concurrent` | 同时运行的后台子代理上限。 | `8`。 | 正整数；不限制同步探索。 |

**配置片段：** 合并到文件顶层，使用手动配置示例中的 `flash`（`deepseek-flash`，`max` 强度）。

```json
{
  "subagent": {
    "provider": "deepseek",
    "model": "flash",
    "timeout_seconds": 1200,
    "max_concurrent": 8
  }
}
```

如果希望子代理的模型选择跟随主会话，请删除此节的 `provider` 和 `model`，保留时限和并发设置。

**继承与隔离：**

- 子代理的 `token_budget`、`compact_threshold`、`max_steps`、`retry_delays` 按自己的“模型 > 提供方默认值 > 内置默认”解析。
  主代理的 CLI/SDK 运行参数覆盖不传给子代理，临时推理强度调整也不继承。
- 子代理使用启动会话时的配置快照。运行中修改、删除或新增文件都不影响该会话；SDK 的 `read_settings=False` 和自定义文件路径同样适用。
- `/model` 可改变后续未独立配置的子代理选择，仍从原快照解析。已在运行的子代理不变。密钥环境变量不在快照中，派生时再读取。
- 子代理配置在首次派生时解析。缺少密钥只使该次 `explore` 报错，不阻断主会话启动；结构、别名和时限等错误仍在启动时校验。

**预算与并发：**

- 不提供 `subagent.token_budget` 或专属步数上限。需要步数限制时，在子代理使用的模型或提供方下设置通用 `max_steps`。
- 旧的 `subagent.max_steps` 字段已不生效，遗留配置会被忽略。工作上下文预算也不是累计 token 消耗上限。
- `max_concurrent` 只限制支持后台完成通知的运行方式。达到上限时，新调用返回错误，不排队或阻塞；同步探索不受此项限制。
- 超时或失败时，已完成的探索可作为部分结果返回，并附带失败原因。

后台运行条件、配置快照和结果保存机制见[探索参考](../agent_reference.md#explore)。

<a id="web-search--网页搜索后端与凭据"></a>
### 网页搜索

`web_search` 始终只有一个工具入口；`web_search.backend` 选择内部适配器，启动时确定，切换后需要重启。
默认使用 Tavily；不配置本节时行为与旧版本一致。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `backend` | 搜索后端。 | `tavily`。 | `tavily` 或 `deepseek`。 |
| `max_results` | 默认返回条数。 | `5`。 | 整数 `1..10`；工具调用参数可覆盖。 |
| `tavily.api_key_env` | Tavily 密钥的环境变量名。 | `TAVILY_API_KEY`。 | 非空字符串；不检查变量是否存在。 |
| `tavily.api_key` | 直接提供 Tavily 密钥。 | 未设置。 | 非空字符串；不推荐，环境变量优先。 |
| `tavily.base_url` | Tavily API 地址。 | `https://api.tavily.com`。 | HTTP(S)，有 host，无凭据、query 或 fragment。 |
| `tavily.timeout_seconds` | 单次搜索时限。 | `60` 秒。 | 整数 `1..120` 秒；`60.0` 这类整数值浮点按整数接受；带小数部分或越界值在启动时报错。上限来自 Tavily SDK。 |
| `tavily.include_answer` | 是否附带 Tavily 答案摘要。 | `basic`。 | `basic`、`advanced`、`true`（等同 `basic`）或 `false`。 |
| `tavily.search_depth` | Tavily 搜索深度。 | `advanced`。 | `basic` 或 `advanced`。 |
| `deepseek.api_key_env` | DeepSeek 密钥的环境变量名。 | `DEEPSEEK_API_KEY`。 | 非空字符串；不检查变量是否存在。 |
| `deepseek.api_key` | 直接提供 DeepSeek 密钥。 | 未设置。 | 非空字符串；不推荐，环境变量优先。 |
| `deepseek.base_url` | DeepSeek API 地址。 | `https://api.deepseek.com/v1`。 | HTTP(S)，有 host，无凭据、query 或 fragment；需包含版本前缀。 |
| `deepseek.timeout_seconds` | 单次搜索时限。 | `20` 秒。 | 有限正数。 |

**配置片段：保留默认 Tavily。**

```json
{
  "web_search": {
    "backend": "tavily",
    "max_results": 5
  }
}
```

**配置片段：切换到 DeepSeek。**

```json
{
  "web_search": {
    "backend": "deepseek",
    "max_results": 5,
    "deepseek": {
      "api_key_env": "DEEPSEEK_API_KEY",
      "base_url": "https://api.deepseek.com/v1"
    }
  }
}
```

**凭据与优先级：**

- 每个后端独立解析密钥，不复用 `providers` 中的模型提供方配置。
- `api_key_env` 对应变量非空时优先；否则使用 `api_key`。两者都没有时，只在调用 `web_search` 时报错，不阻断启动。
- 错误信息只报变量名，不显示密钥内容或长度。
- 不读取 `DEEPSEEK_BASE_URL` 作为搜索地址；它可能指向只代理 chat completions 的地址。需要代理时显式设置 `web_search.deepseek.base_url`。
- 不做自动回退：选中的后端缺少密钥、限流或请求失败时直接返回错误，不会悄悄改用另一个服务商。

**工具契约：**

- Tavily 后端保留 `include_answer` 和 `search_depth` 两个工具参数；DeepSeek 后端只暴露 `query` 和 `max_results`。
- DeepSeek 查询限制为 128 个 Unicode 字符，支持 `site:`、`-site:`、`lang:`、`after:`、`before:`、精确短语和关键词排除。
- DeepSeek 结果使用 `summary`（为空时回退 `snippet`）作为给模型阅读的正文，并附带 `date` / `authority`；不请求网页全文。需要深读时让模型对具体 URL 调用 `web_fetch`。
- 无匹配结果返回 `No results found.`，不伪造空结果条目。
- `web_search` 仍然不设置输出持久化；成功结果直接进入上下文。

**计费与隐私：**

- Tavily 和 DeepSeek 各自计费；选择 DeepSeek 后，查询会发往 DeepSeek 搜索服务。DeepSeek 官方指南写明搜索按成功请求计费，账号级 QPS 为 5；具体价格和配额以服务商文档为准。
- 并行子代理可能同时触发搜索；DeepSeek 后端对 408/429/5xx 做有界重试，但不做全局限流。
- 查询内容可能包含工作区信息。切换后端前确认数据流向符合你的要求。

配置在启动时读取一次；修改后需要重启 Austere。结构错误或非法取值会在启动时报错，缺少密钥不会。

<a id="sandbox--沙箱工具模式的额外可写目录"></a>
### 沙箱可写目录

`sandbox.writable` 只在 `--tool-mode sandbox` 下扩大 **shell 沙箱**的写入范围。
它不会改变 `write_file` / `update_file` 对工作区外目标的高风险审批要求，也不会解除 Git 元数据保护。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `writable` | 额外可写目录。 | `[]`。 | 字符串数组；每项非空，目录必须已存在。支持 `~`。 |

**配置片段：** 合并到文件顶层。仅在确实需要放权且 `~/.gradle` 已存在时使用。

```json
{
  "sandbox": { "writable": ["~/.gradle"] }
}
```

- `--sandbox-writable` 接受逗号分隔的目录列表，整体替换文件值。传 `--sandbox-writable ""` 可清空。
- host 模式会忽略非空列表并警告。SDK 的 `sandbox_writable=None` 跟随文件；显式序列整体覆盖，非 sandbox 模式同样忽略。
- 启动工具时，会展开路径、解析符号链接并按目录身份去重。任何一项非法都使启动失败，不会只应用合法部分。
- 禁止放开 `/`、家目录本身及祖先，以及 `/etc`、`~/.ssh`、`~/.aws`、`~/.gnupg` 本身、内部目录或包含它们的祖先。
- 如果目标的父目录已处于可写工作区或临时区，也会拒绝。大小写别名和符号链接不能绕过校验。

文件解析只校验数组形状；目录和安全边界在工具装配时检查。完整限制见[沙箱参考](../agent_reference.md#sandbox)。

### 终端主题

`tui.theme` 选择终端界面的配色：暗色或亮色。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `theme` | 配色主题。 | `auto`。 | `auto`、`dark` 或 `light`。 |

**配置片段：** 合并到文件顶层。

```json
{
  "tui": { "theme": "light" }
}
```

- `--theme auto|dark|light` 优先于文件值。
- `auto` 在启动时只读取 `COLORFGBG`；变量未设置或无法判断时用暗色。
  如果亮色终端未提供该变量，请显式设置 `light`。
- 主题只在启动时确定。会话中切换系统外观后，需要重新启动才会生效。
- 设置 `NO_COLOR` 可关闭颜色输出。

主题选择与色板规则见 [TUI 契约](../tui_contract.md#主题选择)。

### 时间上下文

`context.time_reminder` 控制是否在每条用户消息后（以及唤醒、steer、压缩后）向模型注入当前本地时间。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `time_reminder` | 注入当前时间。 | `true`。 | 布尔值。 |

**配置片段：** 合并到文件顶层。

```json
{
  "context": { "time_reminder": false }
}
```

- SDK 的 `ClientConfig(time_reminder=...)` 与 Host 的 `config.time_reminder` 显式设置时优先于文件值。
- 注入通道、格式与压缩行为见[时间上下文契约](../agent_reference.md#time-context)。

<a id="prompts--内置与自定义主表面-system-prompt-preset"></a>
### 角色设置

`prompts` 选择主会话角色。默认是内置 `react` 工程助手；安装包还自带 `security` 和 `intelligence`。
角色在启动时选定，不能在会话中切换。

```bash
austere --list-prompts
austere --prompt security
austere --prompt intelligence
```

`--list-prompts` 显示可用名称、来源、路径、默认项和同名覆盖关系，无需密钥，也不启动模型会话。
它不读取角色正文，未选中的文件缺失不会阻止列出配置；配置格式错误仍会报错。
内置角色直接从安装包读取，升级时随包更新，不复制到用户目录。`react` 没有单独的 Markdown 文件。

| 字段 | 用途 | 默认值或必填条件 | 取值限制 |
|---|---|---|---|
| `active` | 默认角色名称。 | 省略时使用 `react`。 | 用户角色或内置角色名；回到 `react` 请省略此字段或用 `--prompt react`。 |
| `presets` | 自定义角色名到 Markdown 路径的映射。 | `{}`。 | 名称与路径都不能为空。 |

**配置片段：** 合并到文件顶层，将内置情报角色设为默认角色。

```json
{
  "prompts": { "active": "intelligence" }
}
```

**配置片段：** 合并到文件顶层，使用自定义角色。先创建自己的角色文件。

```json
{
  "prompts": {
    "active": "writer",
    "presets": { "writer": "~/.austere/prompts/writer.md" }
  }
}
```

**名称与路径：**

- 优先查找用户的 `prompts.presets`，再查安装包。定义同名 `security` 就会覆盖内置版本，删除映射后恢复。
- 路径支持 `~`。相对路径以启动工作目录为基准，建议使用 `~` 或绝对路径。不会自动扫描用户目录。
- 不能将 `react`、`planner`、`compact`、`explorer` 用作自定义名称。`planner` 虽已无独立角色，名称仍保留。
- 选中的名称未定义，或文件缺失、不可读、为空时，启动报错。同名覆盖文件损坏时，不回退到内置版本。
- `security_ultra` 不是内置角色，需通过自定义文件映射使用。

**替换范围与安全警告：**

自定义 Markdown 会整体替换默认角色的原则、沟通、交付、工程流程和安全提示文案，不是追加几条指令。
默认角色中的密钥保密、隐藏提示保护、危险操作提示和语言规则也会被替换；需要这些行为时，必须在自定义文件中明确写出。
工具权限、审批和沙箱等程序机制不受角色文本影响。

固定身份和框架契约仍保留，环境、项目指令、记忆和技能等仍按规则注入。
计划模式保留当前角色。自动或手动压缩也保留当前角色和上下文前缀，只追加内置摘要任务。
探索子代理使用独立的内置 explorer 角色，不继承主会话的自定义角色。
完整替换边界见[角色与指令参考](../agent_reference.md#prompt-and-instructions)。

**恢复与测量：**

恢复旧 run 时，角色按当前配置重新选择，不从 run 中恢复。显式 `--prompt` 会保留在退出时提示的恢复命令中；
隐式 `active` 则重新读取，因此改名或删文件可能改变恢复后的角色或导致启动失败。
测量角色的近似 token 成本，可在源码仓库运行 `uv run python scripts/prompt_inventory.py --prompt-file <md>`。

#### 情报角色的研究方式

`intelligence` 使用现有工具和资料开展研究，不会新增联网子代理、搜索服务或后台监控能力。
缺少研究深度或验收要求时，它会先询问；无法提问或没有答案时等待补充，不自行展开调查。非交互 SDK 应在任务中写明研究要求。
默认在对话中交付报告，用户要求时才保存文件。
研究流程见[角色参考](../agent_reference.md#prompt-and-instructions)，复杂调查及 `.austere/research/` 文件约定见[研究图说明](../research_graph.md)。

<a id="优先级"></a>
### 模型选择与优先级

**模型选择：**

1. 显式 CLI/SDK `provider` 优先，否则取 `active.provider`，再否则取内置 `deepseek`。
2. 显式 `model` 优先。没有显式模型，且所选提供方与 `active.provider` 相同时，使用 `active.model`。
3. 文件提供方仍未选定模型时，使用 `models` 中第一个启用的模型。没有可用模型时，报错。
4. 未在文件中定义的内置预设使用其默认模型：DeepSeek 为 `deepseek-v4-pro`，OpenRouter 为 `openai/gpt-5.4-mini`。

文件中的同名提供方优先于内置预设。因此，定义了 `providers.deepseek` 后，选择 `deepseek` 会使用该文件配置。

向导会避开手写提供方及 `active`、`safety_review`、`web_fetch` 和 `subagent` 已引用的内置名称。例如，原先用内置 `deepseek` 审查命令时，向导可将新服务命名为 `deepseek-2` 并选为主会话默认值。审查仍按内置规则解析原模型和账号。

| 设置 | 从高到低的优先级 |
|---|---|
| 生成参数 | 模型 `params` > 提供方 `defaults` > 内置生成默认值。 |
| 主代理运行参数 | CLI/SDK 显式值 > 模型顶层 > 提供方 `defaults` > 内置默认。 |
| 主会话角色 | SDK `system_prompt` > CLI `--prompt` > `prompts.active` > 内置 `react`。 |
| 沙箱额外目录 | CLI/SDK 显式列表（整体替换）> `sandbox.writable` > 空列表。 |
| 子代理模型 | 独立 `subagent.provider/model` > 主会话模型选择。 |
| 子代理时限和并发数 | `subagent` 对应字段 > 1200 秒、后台并发 8。 |

CLI 只提供 `--token-budget`、`--compact-threshold`、`--max-steps` 这三个运行参数覆盖选项。
SDK/headless 的 `retry_delays` 也可覆盖文件。子代理不会继承主代理的这些显式运行参数覆盖。

### 环境变量

这里列出的是 **LLM 配置相关**的环境变量，不是 Austere 所有功能的环境变量清单。

| 类别 | 有效变量 | 用途 |
|---|---|---|
| 鉴权 | `api_key_env` 指定的变量，或[默认密钥变量](#连接与鉴权)。 | 读取密钥。 |
| 地址 | `DEEPSEEK_BASE_URL`、`OPENROUTER_BASE_URL`、`ANTHROPIC_BASE_URL`、`OPENAI_BASE_URL`。 | 对应预设或接口没有显式 `base_url` 时回退。 |
| 请求头 | `LLM_USER_AGENT`。 | 文件未设置 `llm_user_agent` 时回退。 |

以下旧生成参数变量已不再读取，请改写模型 `params`：

- `DEEPSEEK_THINKING_TYPE`、`DEEPSEEK_REASONING_EFFORT`。
- `OPENROUTER_REASONING_EFFORT`、`OPENAI_REASONING_EFFORT`。
- `ANTHROPIC_EFFORT`、`ANTHROPIC_THINKING_TYPE`、`ANTHROPIC_MAX_TOKENS`。

### SDK

公共 SDK 通过 `ClientConfig` 配置，再传给 `austere.ask(..., config=config)` 或 `austere.Client(config)`。
下面的字段属于 `ClientConfig`，不是 `ask` / `Client` 的扁平关键字参数。

| 字段 | 与配置文件的关系 |
|---|---|
| `read_settings=False` | 完全忽略文件，使用显式配置。 |
| `settings_file=<路径>` | 改用指定的配置文件。 |
| `provider`、`model`、`compact_threshold` 等 | 显式值优先于文件；未指定时按文件及内置规则解析。 |
| `system_prompt="..."` | 直接提供角色正文，优先于文件角色选择；适用同样的替换范围与安全警告。 |
| `sandbox_writable` | `None` 跟随文件；显式序列整体覆盖。 |
| `home`、`memory_root`、`skills_dirs` | 只改变 runs、memory 和全局 skills 的位置，不改变配置文件位置；见[资源路径](../agent_reference.md#sdk-resource-paths)。 |

默认读取 `setting.json`，但不要假定所有 SDK 嵌入方式都会像 CLI 一样自动加载工作目录的 `.env`。
按名称选择角色时，使用配置文件中的 `prompts.active`。
底层 `build_headless_runtime` 使用 `HeadlessRuntimeConfig`。
`tool_selection` 没有文件配置键，其工具筛选与计划模式限制叠加，不会放宽计划限制；见[SDK 参考](../agent_reference.md#sdk-api)和[示例](../sdk_examples.md)。

## 常见问题

| 现象 | 先检查什么 | 怎么处理 |
|---|---|---|
| JSON 解析失败 | 注释、尾逗号、缺失括号，或把局部片段当成完整文件。 | 使用合法 JSON，并按示例标注的位置合并。 |
| 找不到模型或选错模型 | `active` / CLI 是否使用正确的提供方和模型别名。 | 区分模型别名与 `model_name`，再查[选择优先级](#优先级)。 |
| 提示密钥未设置 | `api_key_env` 指向的变量，以及启动目录的 `.env`。 | 在实际启动环境设置密钥；不要打印密钥内容。 |
| 修改文件后没生效 | 是否仍在使用旧进程。 | 重新启动；`/model` 和 `/effort` 不重新读取文件。 |
| 参数没有发给服务端 | 字段位置、接口类型、能力声明或 thinking 状态。 | 查[生成参数](#生成参数)，不要把某种接口的参数直接用于另一种接口。 |
| 不能调整推理强度 | `reasoning_options={}`、`reasoning=false` 或 token 预算配置。 | 查[推理选项](#自定义可选推理档位)，必要时定义命名补丁。 |
| 远端拒绝推理参数 | 真实模型是否支持该强度和参数组合。 | 按[恢复条件](#远端拒绝与恢复)处理，不假定本地校验代表远端兼容。 |
| 沙箱启动拒绝目录 | 目录是否存在、是否涉及受保护路径或可写父目录。 | 删除不需要的放权项，或选择符合[目录限制](#沙箱可写目录)的目标。 |
| 审查或探索首次调用才报密钥错误 | 独立辅助模型是否有可用凭据。 | 为该提供方设置凭据；主模型能用不代表辅助模型也能用。 |

配置解析入口：[settings_file.py](../../austere/app/settings_file.py)；选择及参数合并：[config.py](../../austere/app/config.py)。
