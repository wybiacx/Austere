# 配置 `~/.austere/setting.json`

`~/.austere/setting.json` 把 LLM 的全部配置收进一个文件:API 形状、`base_url`、API key(用环境变量引用)、上下文预算、compact 阈值、模型能力,以及任意要透传给请求的原始参数(如 `extra_body`)。

- 文件**不存在**时,行为与内置默认完全一致(向后兼容),解析器返回 `None`。
- 文件**存在但格式错误**时,启动报 `SettingsError`,不会静默降级。
- 文件**只读一次**(启动时);运行中不支持热切换模型。
- 同目录的 [`setting.example.json`](./setting.example.json) 是一份可直接 `cp` 到 `~/.austere/setting.json` 的起步模板,复刻了内置 deepseek / openrouter / anthropic 三个 preset。

```bash
cp doc/setting_json/setting.example.json ~/.austere/setting.json
# 按需修改后:
uv run python -m austere
```

解析逻辑见 `austere/app/settings_file.py`;选择/参数解析见 `austere/app/config.py`。

## 顶层结构

```jsonc
{
  "active": { "provider": "<别名>", "model": "<别名>" },  // 默认选哪个 provider/model;缺省时用内置 deepseek
  "providers": {
    "<别名>": {
      "type": "chat_completions | anthropic_messages | openai_responses",
      "base_url": "...",                  // chat_completions 必填;其余可省(走 vendor 默认)
      "api_key_env": "DEEPSEEK_API_KEY",  // 推荐:环境变量名
      "api_key": "sk-...",                // 可选:内联明文(不推荐)
      "enabled": true,                    // false 则拒绝被选中
      "defaults": { /* provider 级回退,见下 */ },
      "models": {
        "<别名>": {
          "model_name": "deepseek-v4-pro",  // 必填:真实模型名
          "enabled": true,
          "params": { /* 透传给请求的原始生成参数 */ },
          "capabilities": { /* 模型能力,可选 */ },
          "token_budget": 200000,           // runtime 覆盖,可选
          "compact_threshold": 0.85,
          "max_steps": null
        }
      }
    }
  }
}
```

## `type` —— 只有三种 API 形状

`type` 描述的是 **API 适配器形状**,不是厂商名:

| `type` | 适用 | 说明 |
|---|---|---|
| `chat_completions` | DeepSeek、OpenRouter、vLLM/本地、任何 OpenAI Chat Completions 兼容端点 | **必须填 `base_url`** |
| `anthropic_messages` | Anthropic Messages API | `base_url` 可省,默认 `https://api.anthropic.com` |
| `openai_responses` | OpenAI Responses API | `base_url` 可省,默认 `https://api.openai.com/v1` |

> ⚠️ 内置 preset 名(`deepseek`/`openrouter`/`local`/`anthropic`/`openai`)是 `--provider` 的另一条路径,**不能**写进 `setting.json` 的 `type`。详见下方[内置 preset 翻译表](#内置-preset-→-adapter-kind-翻译)。

## 键的四个类别

为避免"参数到处散落",字段按用途分四类:

### 1. 传输 / 鉴权(provider 级)
`type`、`base_url`、`api_key_env`、`api_key`。

- API key 解析顺序:`api_key_env` 指向的环境变量 → 内联 `api_key`。
- 配了 `api_key_env` 但变量**未设置**且无内联 key → **报错**(避免静默回退到别的账号),除非提供 `api_key`。
- 任何场景都**只判断 key 是否存在,绝不回显内容或长度**。

### 2. 生成参数(raw 透传给 LLM 请求)
provider `defaults` 里的生成键 + model `params`,**model 覆盖 provider**(浅合并)。

这些键会作为生成参数交给对应 adapter 处理:`temperature`、`reasoning_effort`、`extra_body`、`thinking`、`max_tokens`、`output_config` 等。adapter 会丢弃该 API 形状不支持或当前请求不兼容的键,例如 Anthropic Messages 会忽略 `reasoning_effort` 和 `extra_body`,并在 thinking 开启时不发送 `temperature`。

> `params` 只能**覆盖**继承来的键,不能**删除**。如果某个模型不想要 provider 默认里的某个键(例如关闭 thinking 时不想带 `reasoning_effort`),就把该键从 `defaults` 移到需要它的各个 model `params` 里。

#### Anthropic thinking / effort

Anthropic Messages API 的思考参数和 OpenAI/DeepSeek/OpenRouter 不同:

- 推荐的新模型写法:用 `thinking: { "type": "adaptive" }` 开启 adaptive thinking,用 `output_config.effort` 控制强度。
- `output_config.effort` 可用值按 Anthropic API 文档为 `low`、`medium`、`high`、`xhigh`、`max`;不写时 API 默认通常等价于 `high`。
- 旧式 manual thinking 写法是 `thinking: { "type": "enabled", "budget_tokens": N }`;部分新 Claude 模型已不接受或已 deprecated。若使用 manual thinking,`budget_tokens` 必须小于 `max_tokens`。
- Anthropic 普通非-thinking 请求仍支持 `temperature`;但 thinking 开启时 adapter 会过滤 `temperature`,避免发送 Anthropic thinking 不兼容的采样修改。
- `reasoning_effort` 是 OpenAI/Chat Completions 风格参数,Anthropic adapter 会忽略;Anthropic 请用 `output_config.effort`。

示例:

```jsonc
{
  "providers": {
    "anthropic": {
      "type": "anthropic_messages",
      "api_key_env": "ANTHROPIC_API_KEY",
      "models": {
        "sonnet-thinking": {
          "model_name": "claude-sonnet-4-5",
          "params": {
            "max_tokens": 64000,
            "thinking": { "type": "adaptive" },
            "output_config": { "effort": "medium" }
          }
        },
        "sonnet-manual-thinking": {
          "model_name": "claude-sonnet-4-5",
          "params": {
            "max_tokens": 16000,
            "thinking": { "type": "enabled", "budget_tokens": 10000 }
          }
        }
      }
    }
  }
}
```

### 3. runtime(框架自用,不进请求)
`token_budget`、`compact_threshold`、`max_steps`。

- 写在 provider `defaults` 作回退,或写在 model 顶层覆盖(model > provider defaults)。
- `compact_threshold` ∈ [0, 1];缺省默认 `0.9`(`DEFAULT_COMPACT_THRESHOLD`)。
- `token_budget` 缺省按 adapter kind 取 `DEFAULT_TOKEN_BUDGETS`;`max_steps` 缺省 `None`。
- 注意:它们放在 `defaults` 里和生成参数混在一起没关系,解析时会被识别为 runtime 键、不会泄漏进 LLM 请求。

### 4. 能力 `capabilities`(model 级,可选)
对齐 `austere/core/llm/capabilities.py` 的 `ModelCapabilities`。**只覆盖显式写出的字段,其余继承各 LLM 类的内置默认**(`None` = 继承)。

可用字段:

| 字段 | 类型 |
|---|---|
| `tool_calling` | bool |
| `json_mode` | bool |
| `structured_output` | bool |
| `reasoning` | bool |
| `vision` | bool |
| `stream_usage` | bool |
| `parallel_tool_calls` | bool |
| `context_window` | int |
| `max_output_tokens` | int |

`context_window` 会经 `_apply_llm_context_window` 收窄 `token_budget`(取两者较小值)。

## 优先级

- **选择**:`--provider`/`--model` > `active` > 内置 `deepseek`。
- **生成参数 / runtime**:CLI flag(仅 `--token-budget` / `--compact-threshold` / `--max-steps`)> 文件(model > provider `defaults`)> 内置默认。

## 环境变量

**参数类 env 已全部废除**,以下不再被读取:
`DEEPSEEK_THINKING_TYPE`、`DEEPSEEK_REASONING_EFFORT`、`OPENROUTER_REASONING_EFFORT`、`OPENAI_REASONING_EFFORT`、`ANTHROPIC_EFFORT`、`ANTHROPIC_THINKING_TYPE`、`ANTHROPIC_MAX_TOKENS`。请改用 `setting.json` 的 `params` 调这些。

仍然生效的 env 只有两类:

- `*_API_KEY`(鉴权):始终从环境读取。
- `*_BASE_URL`(传输):仅在**内置 preset / 无别名路径**且文件未设 `base_url` 时作回退。

## 内置 preset → adapter kind 翻译

内置 preset 分支会**自动注入** vendor 专属的生成默认;`setting.json` 的三个 adapter kind **不会**——所以要在 `params` 里**显式写出**这些参数才能复刻同等行为:

| 内置 preset | `setting.json` `type` | 需在 `params` 显式写出 |
|---|---|---|
| `deepseek` | `chat_completions` | `extra_body.thinking.type = "enabled"`、`reasoning_effort = "high"`、`base_url = ".../v1"` |
| `openrouter` | `chat_completions` | `extra_body.reasoning.effort = "medium"`、`base_url = ".../api/v1"` |
| `local` | `chat_completions` | `base_url`(默认 `http://127.0.0.1:8000/v1`) |
| `anthropic` | `anthropic_messages` | `max_tokens = 64000`;需要思考时可加 `thinking.type = "adaptive"` 和 `output_config.effort = "medium"` |
| `openai` | `openai_responses` | —(无 vendor 专属默认) |

`temperature` 例外:`resolve_config` 会先种入 `temperature = 0.3`,再被文件参数覆盖,所以即使不写也是 0.3。Anthropic Messages 普通请求会发送该参数;如果同一请求开启 `thinking.type = "enabled"` 或 `"adaptive"`,adapter 会在发请求前过滤 `temperature`。

[`setting.example.json`](./setting.example.json) 已按上表把 deepseek / openrouter / anthropic 翻译完毕,可直接参考。

## SDK

SDK(`austere.ask` / `austere.Client` / `build_headless_runtime`)默认与 CLI 一样读取 `setting.json`。

- `read_settings=False`:完全忽略文件,纯显式配置嵌入。
- `settings_file=<路径>`:指向自定义文件(测试常用,保证 hermetic)。
- 显式传入的 `provider` / `model` / `compact_threshold` 等优先于文件;不传(`None`)则跟随 `active` / 文件。
