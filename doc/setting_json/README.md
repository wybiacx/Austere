# 配置 `~/.austere/setting.json`

`~/.austere/setting.json` 把 LLM 的全部配置收进一个文件:API 形状、`base_url`、API key(用环境变量引用)、上下文预算、compact 阈值、模型能力,以及任意要透传给请求的原始参数(如 `extra_body`)。

- 文件**不存在**时,使用内置 `deepseek` preset,解析器返回 `None`。
- 文件**存在但格式错误**时,启动报 `SettingsError`,不会静默降级。
- 文件**只读一次**(启动时)。TUI 可用 `/model` 在已加载的模型之间切换模型与推理强度，或用 `/effort` 快速调整当前模型的推理强度；仅当前进程生效，不改写文件，也不重新加载文件。
- 同目录的 [`setting.example.json`](./setting.example.json) 是一份可直接 `cp` 到 `~/.austere/setting.json` 的起步模板,包含 deepseek / openrouter preset、本地 Chat Completions、Anthropic Messages 示例。

```bash
# 安装后即可使用内置角色，无需复制 Markdown 或登记路径:
uv run python -m austere --list-prompts
uv run python -m austere --prompt security
uv run python -m austere --prompt intelligence
```

解析逻辑见 `austere/app/settings_file.py`;选择/参数解析见 `austere/app/config.py`。

## 会话内切换：`/model` 与 `/effort`

在 TUI 输入 `/model`，依次选择模型、推理强度并确认；任一步取消都保持原设置。列表显示 provider 与 model 别名，同名模型的不同接入方仍是不同选项。再次选择当前模型即可只调整推理强度。

只需调整当前模型的强度时，可用 `/effort` 跳过模型选择和二次确认：

```text
/effort                 打开当前模型的强度菜单，选择后立即应用
/effort high            应用命名选项或设置原生 high 档位
/effort xhigh           直接设置扩展档位，不要求菜单中已有此项
/effort default         恢复该模型的配置默认值
```

- 两种入口使用相同的选项目录与切换机制。`/effort` 不改变当前 provider/model，也不会打开模型选择或确认菜单；`/model` 的确认步骤保持不变。
- 全屏界面中，模型、档位和操作说明在临时面板内展示；成功、未变更和取消只更新状态栏，不在聊天中留下命令回显、回执或空行。直接 `/effort <值>` 也遵循此规则。输入历史仍可调出命令；错误、无法调整的原因、清理异常和需要 `/resume` 的提示继续保留。非全屏文本模式仍输出精简说明与结果。
- 先精确匹配自定义选项名，保留大小写与内部空格，例如 `/effort Quick pass`，无需添加引号；未匹配时，原生 effort 模型接受任意单个、不带引号或控制字符的档位值。不会把 `off`、`none`、`xhigh`、`max` 自动互换；命令名本身不区分大小写。
- 未识别模型按协议提供 `low / medium / high / xhigh` 建议档位；DeepSeek 原生控制路径提供 `off / high / max`，不推荐 `xhigh`。已知模型保留更精确的推荐列表。协议建议不保证远端支持，仍允许直接输入扩展值；当前扩展值会出现在再次打开的菜单中。
- 非法输入会列出选项，不改变设置。明确禁用推理、`reasoning_options={}` 或仅配置 token 预算且没有自定义选项时，`/effort` 分别解释原因、不弹菜单；`/effort default` 仍可显式恢复配置默认值。
- `default` 不固定代表 `medium`；调整到与当前实际配置相同的设置时不重建客户端。取消菜单保持原设置。

以下作用域与切换限制同时适用于 `/model` 和 `/effort`：

- 候选使用启动时已加载的、已启用的模型配置；无配置文件时列出现有内置 preset 的默认模型。不会联网发现模型，也不会重新读取你刚编辑的配置文件。
- 保留对话、计划状态、工具、审批策略与后台任务，下一轮请求及上下文压缩使用新模型。通常仅在完整轮次之间切换，活动轮次、待执行工具或等待恢复的中断轮次会阻止切换。唯一窄例外：当前主模型/摘要请求在输出任何 delta 前被参数错误拒绝、且没有待执行工具时，可用 `/effort` 修改同一模型的推理参数，再显式 `/resume` 重试失败节点；不放开 `/model`，不重复执行已完成的工具。
- 只对当前进程有效。`/clear`、同进程 `/resume` 和 `/rollback` 不撤销选择；退出重启后恢复启动配置，不将这次选择保存为全局或会话默认。
- 当前有效上下文含用户图片、目标模型明确 `vision=false` 时拒绝切换。如可接受文字摘要代替图片，可先执行 `/compact` 再重试；不会自动压缩或删除图片。全屏确认面板说明远端模型能力未经验证；非全屏模式在能力未声明时输出对应提示。
- 未独立配置的后续探索子代理跟随新的 provider/model，但其生成参数仍取该模型的文件配置，不继承主会话临时调整的强度；运行中的子代理不变。独立配置的子代理和安全审查模型不变，默认回退主模型的安全审查则使用新配置。
- 切换不发付费探测请求。本地参数解析/构造失败保留原模型；远端权限、配额或兼容性错误仍可能在下一次请求出现，不会自动切回。切模型也可能失去供应商的提示缓存。

### 远端拒绝与恢复

切换成功只表示本地配置已更新。下一次正常请求若返回 400/422 或流内 invalid-request，界面只展示安全的错误分类与当前推理设置；只有错误明确指向推理字段时才归因于推理参数，否则提示尚不能确定是否与 effort 有关。不会自动回退、试档或重试其他档位；鉴权、限流和网络错误不会被误报为 effort 拒绝。

满足上述修复条件时，可输入 `/effort high` 或 `/effort default`，再 `/resume`。修复资格仅当前进程有效，绑定当前运行和失败步骤；新轮次、加载运行记录、clear 或 rollback 后不保留。主 LLM 已有部分输出再被拒绝时，沿用既有行为结束本轮，可调整 `/effort` 后发送新消息；摘要在部分输出后失败则保留暂停限制和原历史，不能使用这个改档例外。

### 自定义可选推理档位

内置模型表只细化推荐档位，不再作为允许调整的白名单。DeepSeek 代理地址或已知 DeepSeek 的 Chat Completions 接入不因域名而失去选项。默认映射分别为 Chat Completions/DeepSeek 的 `reasoning_effort`、Responses 的 `reasoning.effort`、OpenRouter 的 `extra_body.reasoning.effort` 和 Anthropic 的 `output_config.effort`。已配置兼容的原生路径优先；多套冲突值拒绝自动推断，但仍可用显式补丁清除冲突。Chat Completions 系接口的 `extra_body.reasoning_effort` 会覆盖顶层同名值，默认强度显示遵循该优先级；自动改档时清除这个旧覆盖值，保证最终请求与显示一致，同时保留其他路由字段。未知 Anthropic 模型不会被擅自切成 adaptive thinking。

配置了 `budget_tokens` 或 reasoning `max_tokens` 的模型不自动转换成 effort 档位。可在模型条目中声明 `reasoning_options`，为 `/model` 和 `/effort` 提供命名的原生参数补丁：

```jsonc
"models": {
  "sonnet": {
    "model_name": "claude-sonnet-4-6",
    "params": {
      "max_tokens": 64000,
      "thinking": {"type": "adaptive"},
      "output_config": {"effort": "medium"}
    },
    "reasoning_options": {
      "off": {
        "thinking": {"type": "disabled", "budget_tokens": null},
        "output_config": {"effort": null}
      },
      "high": {
        "thinking": {"type": "adaptive", "budget_tokens": null},
        "output_config": {"effort": "high"}
      }
    }
  }
}
```

- 未写 `reasoning_options`：使用已知模型推荐或协议级回退；写 `{}`：明确关闭可调选项及原生直接输入；非空对象：整体替代推荐菜单，但不阻止具备明确原生 effort 路径的模型接收菜单外的直接输入。预算模型仍只接受显式命名补丁。
- 菜单保留的 `default` 是**该模型的配置默认值**，不是供应商默认值；不能在配置中重定义。上例的配置默认值仍是 `medium`。
- 每次从原始模型配置重新应用补丁，不累积上次调整。仅在此补丁里，`null` 表示删除键；普通 `params` 的合并语义不变。字典递归合并，其他路由参数不被清空。
- 只允许推理参数：`reasoning_effort`、`reasoning`、`thinking`、`output_config.effort` 和 `extra_body` 下的 `reasoning`/`thinking`/`reasoning_effort`。不能通过选项更换 endpoint、凭证、模型、能力声明或 runtime 预算。
- 参数形状必须匹配接入 API。Anthropic 的 manual thinking 可声明离散 `budget_tokens` 选项，至少 1024 且必须小于有效 `max_tokens`；选择 effort 与预算时需显式清除互斥设置。不存在通用的“同名档位就代表同样预算”保证。
- `capabilities.reasoning=false` 的模型不提供强度调整。

## 顶层结构

```jsonc
{
  "active": { "provider": "<别名>", "model": "<别名>" },  // 默认选哪个 provider/model;缺省时用内置 deepseek
  "llm_user_agent": "austere/0.1",                   // 可选:LLM SDK 请求 User-Agent
  "safety_review": {                                  // 可选:命令安全审查(auto_edits 档)的审查模型,见下
    "provider": "<别名>",
    "model": "<别名>",
    "timeout_seconds": 12
  },
  "web_fetch": { "timeout_seconds": 180 },             // 可选:网页阅读模型和总时限,见下
  "subagent": {                                       // 可选:派生只读探索子 agent 的模型与预算,见下
    "provider": "<别名>",
    "model": "<别名>",
    "timeout_seconds": 1200,
    "max_concurrent": 8
  },
  "prompts": {                                        // 可选:自定义主表面 system prompt preset,见下
    "active": "<名>",
    "presets": { "<名>": "~/.austere/prompts/writer.md" }
  },
  "providers": {
    "<别名>": {
      "type": "chat_completions | anthropic_messages | openai_responses",
      "preset": "deepseek | openrouter",  // 可选:复用内置特化 provider;设置后 type 可省
      "preset_options": {},               // 可选:preset 专属选项
      "base_url": "...",                  // 普通 chat_completions 必填;preset/其余可省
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
| `chat_completions` | DeepSeek、OpenRouter、vLLM/本地、任何 OpenAI Chat Completions 兼容端点 | 普通 alias **必须填 `base_url`**；`preset` alias 可省 |
| `anthropic_messages` | Anthropic Messages API | `base_url` 可省,默认 `https://api.anthropic.com` |
| `openai_responses` | OpenAI Responses API | `base_url` 可省,默认 `https://api.openai.com/v1` |

> ⚠️ 内置 preset 名只有 `deepseek` / `openrouter`,可写在 `preset` 或作为 `--provider`;**不能**写进 `setting.json` 的 `type`。Anthropic、OpenAI、本地端点请用标准 `type` alias。

## `preset` —— 复用内置特化 provider

`preset` 让 setting alias 复用内置 provider 的默认 base URL、API key 回退、默认生成参数和特化 LLM 类,同时仍可定义多个模型别名。

当前支持:

| `preset` | 底层 `type` | 内置默认 |
|---|---|---|
| `deepseek` | `chat_completions` | `base_url=https://api.deepseek.com/v1`, `extra_body.thinking.type=enabled`, `reasoning_effort=high` |
| `openrouter` | `chat_completions` | `base_url=https://openrouter.ai/api/v1`, `extra_body.reasoning.effort=medium`, run-scoped `session_id` |

OpenRouter preset 默认会在每次请求的 `extra_body.session_id` 写入当前 Austere `run.id`:同一 run 稳定,`/resume` 后延续,`/clear` 或新 run 自动变化。这样可以帮助 OpenRouter sticky routing 尽量保持同一供应商,提高 cache hit 率。若你显式写了 `extra_body.session_id`,Austere 会尊重该值;不建议长期全局复用同一个值。

关闭自动 session:

```jsonc
{
  "providers": {
    "openrouter": {
      "preset": "openrouter",
      "preset_options": { "openrouter_session": false },
      "models": { "mini": { "model_name": "openai/gpt-5.4-mini" } }
    }
  }
}
```

## 键的四个类别

为避免"参数到处散落",字段按用途分四类:

### 1. 传输 / 鉴权
顶层 `llm_user_agent`;provider 级 `type`、`base_url`、`api_key_env`、`api_key`。

- `llm_user_agent` 可选,用于设置 LLM SDK 请求的 `User-Agent`;未配置时回退读取环境变量 `LLM_USER_AGENT`。
- API key 解析顺序:`api_key_env` 指向的环境变量 → 内联 `api_key`。
- 配了 `api_key_env` 但变量**未设置**且无内联 key → **报错**(避免静默回退到别的账号),除非提供 `api_key`。
- 任何场景都**只判断 key 是否存在,绝不回显内容或长度**。

### 2. 生成参数(raw 透传给 LLM 请求)
provider `defaults` 里的生成键 + model `params`,**model 覆盖 provider**。普通键按整值覆盖;`extra_body` 递归合并,便于保留 OpenRouter/DeepSeek preset 默认值。

这些键会作为生成参数交给对应 adapter 处理:`temperature`、`reasoning_effort`、`extra_body`、`thinking`、`max_tokens`、`output_config` 等。adapter 会丢弃该 API 形状不支持或当前请求不兼容的键,例如 Anthropic Messages 会忽略 `reasoning_effort` 和 `extra_body`,并在 thinking 开启时不发送 `temperature`。个别键是 adapter 自用开关而非透传参数,如 Anthropic 的 `cache_control`(见下文 prompt caching 小节)。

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

#### Anthropic prompt caching

Anthropic 的 prompt caching 与 OpenAI 不同,是**显式 opt-in**:请求里必须带 `cache_control` 断点才会缓存。`anthropic_messages` adapter **默认自动注入**两个 block 级 `{"type": "ephemeral"}` 断点(按 API 渲染序 tools → system → messages):

- **system 末块断点**:把工具定义和系统指令一起缓存,是跨轮稳定的读取点;
- **消息尾断点**:打在最后一条消息的最后一个可缓存 block 上,多轮工具循环里上一轮的尾断点就是下一轮的读取点,实现增量命中。thinking block 不接受断点,会自动回退到更早的 block。

`cache_control` 是 adapter 自用开关,只从 `params` / provider `defaults` 读取,**不会**作为顶层参数发给 API:

| `params` 里的写法 | 行为 |
|---|---|
| 不写 | 默认启用,断点为 `{"type": "ephemeral"}`(5 分钟 TTL) |
| `"cache_control": false` | 完全禁用,请求形态与旧版一致(system 保持纯字符串,不打任何断点) |
| `"cache_control": { "type": "ephemeral", "ttl": "1h" }` | 用给定 dict 覆盖断点参数(如延长 TTL 到 1 小时;写入价 2×,读取 0.1×) |

禁用示例:

```jsonc
{
  "models": {
    "sonnet-no-cache": {
      "model_name": "claude-sonnet-4-6",
      "params": { "max_tokens": 64000, "cache_control": false }
    }
  }
}
```

compact 请求保留当前 system、工具和历史前缀，仅末尾追加任务；缓存命中仍取决于供应商规则。已知的正常 miss 场景:摘要落地后替换旧历史投影，下一次请求的历史部分变化(system 和工具仍稳定);历史图片累计超过 12MiB 字节预算时最旧图片被移出上下文(每张图至多发生一次;预算内历史图片随稳定前缀重发、正常命中);会话前缀低于模型最低可缓存门槛(Opus 系 4096 tokens、Sonnet 4.6 为 2048)时静默不缓存。命中情况可在 usage 的 `cache_hit_tokens` / `cache_write_tokens` 观察。第三方兼容网关是否支持 block 级 `cache_control` 取决于网关实现;不支持时用 `"cache_control": false` 关闭。

### 3. runtime(框架自用,不进请求)
`token_budget`、`compact_threshold`、`max_steps`、`retry_delays`。

- 写在 provider `defaults` 作回退,或写在 model 顶层覆盖(model > provider defaults)。
- `compact_threshold` 必须为有限数值且满足 `0 < compact_threshold <= 1`;缺省默认 `0.9`(`DEFAULT_COMPACT_THRESHOLD`)。CLI/SDK 显式值、模型字段与 provider defaults 统一拒绝布尔值、0、负数、超过 1、NaN 和无穷值。旧配置的 `compact_threshold: 0` 不再有效；若要禁用自动压缩，请使用 `token_budget <= 0`，不要将阈值设置为 0。有效窗口 B 为已受模型 `context_window` 限制的 `token_budget`，预留量为 `max(40_000, B × (1 - compact_threshold))`，校准后的已用上下文超过 `max(0, B - 预留量)` 时触发。默认比例下，200k / 500k / 1M 窗口分别在超过 160k / 450k / 900k 时压缩。`token_budget <= 0` 仍禁用自动触发；启动及模型切换时，会在模型窗口裁剪后明确拒绝 `0 < B <= 40_000`，不会进入零水位反复压缩；切换失败保持原模型和历史不变。不增加预留量配置项，CLI/SDK 与文件配置共用该规则。压缩保留主请求前缀并追加任务，无分批或小窗口兜底；真实超限时报错且不改历史。
- `token_budget` 缺省查 `DEFAULT_TOKEN_BUDGETS`,查找键是 `preset or type`——写了 `preset` 的
  alias 按 **preset 名**取(`preset: "deepseek"` → 1M),只写 `type` 的按 **adapter kind** 取
  (`chat_completions` → 200K);`max_steps` 缺省 `None`。
- `retry_delays`:LLM 流式请求的重试退避梯度,**正有限数**数组(秒;`1e309` 溢出为
  +inf、`NaN` 字面量都会被拒绝),**数组长度即重试预算**
  (最大重试次数 = 长度,总尝试次数 = 长度 + 1)。缺省用内置梯度
  `[1, 2, 5, 5, 15, 15, 15, 30, 30]`(快启动吸收瞬时抖动,后段应对持续过载)。
  响应带 `Retry-After` 头时优先采用(秒数与 HTTP-date 两种形式都支持,封顶 60 秒),
  无头才按梯度。没有 CLI flag;SDK/headless 可用 `retry_delays` 显式参数覆盖本文件。
  按 provider 稳定性调:过载频繁的服务可加长后段,如 `[1, 2, 5, 15, 30, 60, 60]`。
- 注意:它们放在 `defaults` 里和生成参数混在一起没关系,解析时会被识别为 runtime 键、不会泄漏进 LLM 请求。

### 4. 能力 `capabilities`(model 级,可选)
对齐 `austere/core/llm/capabilities.py` 的 `ModelCapabilities`。**只覆盖显式写出的字段,其余继承各 LLM 类的内置默认**(`None` = 继承)。

`capabilities` 主要用于**修正/收窄**模型能力,而不是替代生成参数。它不会把模型自动切到某种 API 模式;实际的请求参数仍然写在 `params` 里。

值的语义:

- 不写字段:继承 adapter 默认值。
- 写 `null`:同样表示继承,解析时会丢弃该字段。
- 写 `false`:明确声明该能力不可用,Austere 会拒绝对应输入或过滤相关请求参数。
- 写 `true`:明确声明该能力可用,覆盖 adapter 默认值。

可用字段:

| 字段 | 类型 | 影响 |
|---|---|---|
| `tool_calling` | bool | `false` 时,如果请求携带工具或历史里已有 tool loop,直接报错。 |
| `json_mode` | bool | 声明模型是否支持 JSON mode;当前主要作为能力元数据保留。 |
| `structured_output` | bool | 声明模型是否支持 structured output;当前主要作为能力元数据保留。 |
| `reasoning` | bool | `false` 时过滤 reasoning/thinking 请求参数,并不把历史 reasoning/thinking blocks 回传给模型。 |
| `vision` | bool | `false` 时,如果消息里有图片输入,直接报错。同时门控 `read_file` 的图片分支:只有解析后的 `vision` 为显式 `true` 时工具才会把图片作为 vision 输入返回,否则降级为图片元信息文本。 |
| `stream_usage` | bool | 声明 streaming 是否能返回 usage;当前主要作为能力元数据保留。 |
| `parallel_tool_calls` | bool | `false` 时过滤 `parallel_tool_calls` 请求参数。 |
| `context_window` | int | runtime 启动后用 `min(token_budget, context_window)` 收窄上下文预算。 |
| `max_output_tokens` | int | 请求构造时把 `max_tokens`/`max_output_tokens` cap 到该值。 |

> 注意:`None`/未设置不是"关闭"。例如 `chat_completions` 默认没有显式设置 `vision`,但这只表示 Austere 不主动拒绝图片;真实端点是否支持图片仍由 provider/API 决定。但 `read_file` 的图片分支是 fail-closed 的:`vision` 未显式为 `true`(含 `None`)时不产出图片——在 OpenAI 兼容端点上用 vision 模型读图,需要在该 model 的 `capabilities` 里显式声明 `"vision": true`。

#### adapter 默认能力

| `type` | 默认启用 / 设置 | 默认未启用或未声明 |
|---|---|---|
| `chat_completions` | `tool_calling=true`, `json_mode=true`, `stream_usage=true`, `parallel_tool_calls=true` | `structured_output=null`, `reasoning=null`, `vision=null`, `context_window=null`, `max_output_tokens=null` |
| `anthropic_messages` | `tool_calling=true`, `reasoning=true`, `vision=true`, `stream_usage=true`, `parallel_tool_calls=true`, `context_window=1000000` | `json_mode=false`, `structured_output=null`, `max_output_tokens=null` |
| `openai_responses` | `tool_calling=true`, `json_mode=true`, `structured_output=true`, `reasoning=true`, `vision=true`, `stream_usage=true`, `parallel_tool_calls=true`, `context_window=200000` | `max_output_tokens=null` |

`context_window` 会在 runtime 启动时经 `apply_llm_context_window()`
(`austere/app/runtime/assembly.py`) 将 `token_budget` 收窄为二者中的较小值。

常见写法:

```jsonc
{
  "models": {
    "local-chat": {
      "model_name": "Qwen3.6-27B",
      "capabilities": {
        "tool_calling": false,
        "vision": false,
        "reasoning": false,
        "parallel_tool_calls": false,
        "context_window": 128000,
        "max_output_tokens": 8192
      }
    }
  }
}
```

如果只是想继承默认值,不要写该字段,或写 `null`:

```jsonc
{
  "capabilities": {
    "vision": null,
    "context_window": 128000
  }
}
```

## `safety_review` —— 命令安全审查的审查模型(auto_edits 档)

审批模式三档循环(Shift+Tab):`manual` → `auto_edits` → `auto`。
只有 `auto_edits` 档做安全审查:bash/shell 命令在需要人工审批的时刻先经一次 LLM 审查,
`safe` → 一次性自动放行(不写入 bash 前缀记忆库);`uncertain` → 正常人工审批(面板附结论);
`dangerous` → 人工审批(强警告,默认选项为 cancel)。审查调用失败/超时/输出不可解析一律降级为
普通人工审批,绝不因失败放行。审查标准按命令是否实际被 OS 沙盒围栏选 host / sandbox 收窄档。
`manual` 档不调用审查模型——未被用户显式记忆为批准前缀的命令一律原样进人审;`auto` 档一切需审批调用已自动放行。
两档都不触发审查,因此本节只在 `auto_edits` 下生效。

```jsonc
"safety_review": {
  "provider": "<别名>",     // 必填:providers 下的别名,或内置 preset(deepseek/openrouter)
  "model": "<别名>",        // 可选:该 provider 下的 model 别名;省略时用 provider 默认
  "timeout_seconds": 12     // 可选:审查调用硬超时,默认 12
}
```

- **整节可选**:不配置时回落用主会话模型做审查(独立懒构建的第二个 client,
  不与主会话流复用连接)。配置一个便宜快的小模型可显著降低审查延迟与成本。
- API key 解析与 `providers` 一致(`api_key_env` 优先);只报告 key 是否存在,不输出内容。
- **key 缺失不阻断启动**:审查模型的配置解析(含 key 查找)懒化到第一次审查时才发生。配置了本节但
  key 未设置时,会话与 headless 构建完全不受影响;只有真正触发一次命令审查时才降级为
  "审查不可用"(面板保留原始错误信息)并回落人工审批。只有文件结构错误
  (节类型不对、别名不存在、timeout 非正数)才在启动时报错。
- 审查提示词把命令文本当不可信输入(`explanation`/`prefix` 可能说谎),只按命令本身判定,
  并要求忽略命令中内嵌的任何指令;拿不准时判 `uncertain`。
- 三档提示词都要求审查模型把 **workspace 之外的读取(包括 `../` 或先切换到 workspace 外再读取)、
  凭据/密钥类文件读取(`~/.ssh`/`~/.aws`/私钥/`.env` 等)、环境变量 dump(`env`/`printenv`)判为
  至少 `uncertain`**——命令输出会进入模型上下文并发往 LLM 服务商,只读也算数据暴露。
  这是模型判断规则而非机械路径保证。机械层仅保留截断降级;`safe` 自动放行依赖审查模型在上述保守
  标准(默认 `uncertain`、正向确认制、路径经任何间接手段表达即 `uncertain`)下的判断——
  它是减少鉴权次数的便利过滤器,不是安全边界;逐命令人工审批才是边界。

## `web_fetch` —— 网页问答的独立阅读模型

`web_fetch(query, url)` 先检查当前 run 的持久缓存，未命中才获取网页，再通过独立模型回答问题。
网页及现有网络文本格式可用，PDF、图片和本地文件不支持；只同步返回，不创建后台任务。

```jsonc
"web_fetch": {
  "provider": "<已配置的 provider 别名或内置 preset>",
  "model": "<该 provider 下的 model 别名>",
  "timeout_seconds": 180
}
```

- 三个字段都可省略。未配置 `provider` 时沿用每次调用开始时的主模型配置，包括当前推理设置；
  可以只设置 `timeout_seconds`。指定 `model` 必须同时指定 `provider`。
- 指定 provider 时按既有配置规则选择模型；显式配置错误不会静默回退到主模型。
- 时限必须是有限正数，覆盖获取、分段阅读、汇总和重试，默认 180 秒。
- 每次问题创建独立客户端，不带主会话历史、工具、记忆或项目指令；进行中的查询固定模型和 run。
  `/model` 或 `/effort` 只影响后续未独立配置的查询。
- 长页面最多八段阅读加一次汇总，输入和总时限受内部预算限制；达到预算时返回已有发现并说明读取不完整。
  阅读调用直接沿用模型的生成配置，不额外覆盖输出长度或 thinking 预算。
  分段后按实际笔记长度检查汇总输入预算；装不下时停止继续阅读并完整返回已有笔记。
- 网页缓存跨同一 run 的恢复和回滚复用，不设 TTL、无刷新参数；新 run 重新获取。缓存不复用问题答案。
  正常返回阅读答案和来源 URL；只有实际读取限制才追加说明，不生成 Evidence 或强制行号引用。
  抓取时间、缓存状态和资源入口保留在记录中，不默认显示或回喂主模型。

## `subagent` —— 派生只读探索子 agent 的模型与预算

主 agent 可通过 `explore` 工具派生只读子 agent 做代码库探索(子 agent 复用完整 headless
runtime,工具面收窄为只读,事实与证据回流;评价与决策由主 agent 负责)。本节配置子 agent 使用的模型与预算上限。

```jsonc
"subagent": {
  "provider": "<别名>",     // 可选:providers 下的别名,或内置 preset;省略时继承主会话 provider/model
  "model": "<别名>",        // 可选:该 provider 下的 model 别名;设置时必须同时设置 provider
  "timeout_seconds": 1200,  // 可选:单次派生的墙钟硬超时,默认 1200
  "max_concurrent": 8       // 可选:同时在跑的后台子 agent 上限,默认 8
}
```

- **整节可选,逐字段可选**:省略 provider/model 时子 agent 继承主会话已解析的选择;
  与 `safety_review` 不同,可以只配预算字段不配模型。设置了 `provider` 则选择整体替换,
  **不**沿用主会话的 model 别名(别名只在其 provider 内有意义)。探索型任务 token 消耗大
  但对模型能力要求相对低,配置一个便宜模型可显著降低委托成本。
- **主子代理运行参数隔离**:CLI 的 `--token-budget`、`--compact-threshold`、`--max-steps` 仅影响主代理；SDK/headless 显式运行参数同样不传给子代理。无论子代理跟随主模型还是使用独立模型，它的 `token_budget`、`compact_threshold`、`max_steps`、`retry_delays` 都按自己的 model > provider defaults > 内置默认解析，启动时再按自身 `capabilities.context_window` 收窄预算。不提供 `subagent.token_budget` 等独立覆盖字段。`token_budget` 是工作上下文预算，不是整个任务累计消耗的 token 上限。
- **会话配置快照**:子代理的模型定义、运行参数与 timeout 始终来自主 runtime 构建时的 settings 快照，派生时不重读磁盘。运行中修改、删除配置文件，或在原来没有文件时新增文件，均不影响已有会话；新建 runtime 才读取新配置。`/model` 可改变未独立配置的后续子代理选择，但新选择仍在原快照中解析；运行中的子代理不变。SDK 的 `read_settings=False` 和自定义 `settings_file` 遵守相同规则。快照不冻结环境变量，API key 仍在派生时解析。
- **key 缺失不阻断启动**:子 agent 的配置解析懒化到第一次派生时才发生;key 未设置时只有
  真正调用 `explore` 才报错(以工具错误回流给模型)。文件结构错误(别名不存在、
  `timeout_seconds`/`max_concurrent` 非正数、model 无 provider)在启动时报错。
- **没有子 agent 专属的步数上限**:墙钟是唯一的派生级预算。引擎步数是图节点粒度,
  不是用户能填对的单位,也不是有效的成本闸(实测一次 200 步的探索烧掉 500 万 token,
  只用了 3 分 15 秒——步数闸永远先于墙钟触发,`timeout_seconds` 从未生效)。确实要
  步数闸的话,子 run 会继承**子 agent 自己 provider/model 下的通用 `max_steps` 运行时
  旋钮**(见「键的四个类别 → 3. runtime」,缺省 `None` 即不限制)。
  **本段曾有 `max_steps` 字段,现已移除**:旧配置里残留的 `subagent.max_steps` 不报错也
  不再生效(本段不校验未知键),需要步数闸请改用上述通用旋钮。
- `max_concurrent` 只对**后台派生**生效:它是后台任务 registry 的并发闸,而 registry
  只在前端能消费完成通知时才建(交互式 tty CLI,或底层 headless 装配显式开
  `subagent_background`)。同时在跑的后台子 agent 达到上限时,新的 `explore` 调用返回错误
  结果并提示模型等到完成通知后再派,不排队也不阻塞。同步派生(无 registry 的表面)串在调用链
  上,不受本项约束。
- 超时的子 agent 不会整体作废:已完成的探索作为部分结果带失败原因回流。

## `sandbox` —— 沙箱工具模式的额外可写目录

仅在 `--tool-mode sandbox` 下生效。`writable` 列出 OS 沙箱额外放开写权限的目录,
按 workspace root 对待(其中的 git 元数据依旧只读、`.git` 符号链接布局的 fail-closed
守卫与根删除守卫同等覆盖);它只放宽 **shell 沙箱**的写边界,文件系统工具
(`write_file`/`update_file`)对工作区外目标的 DANGEROUS 升级不变。

```jsonc
"sandbox": {
  "writable": ["~/.gradle", "/opt/shared-cache"]   // 可选:额外可写目录列表
}
```

- **CLI 覆盖**:`--sandbox-writable`(逗号分隔)整体覆盖文件列表;传空值(`--sandbox-writable ""`)
  显式清空文件配置;不传则用文件值。host 模式下配置了非空值会被忽略并提示一行警告
  (同一份 setting.json 可在两种模式间共用)。
- **fail-closed 启动校验**(执行工具装配时):条目必须是已存在的目录;expanduser + realpath
  规范化并去重;比较按文件系统身份(inode)进行,大小写别名(macOS 上的 `~/.SSH`)和符号链接
  都无法绕过。硬拒绝清单——`/`、家目录本身及其任何祖先、以及 `/etc` / 凭据目录
  `~/.ssh`/`~/.aws`/`~/.gnupg`(双向:目标是它、在它内、或是包含它的祖先都拒,所以 macOS 上
  开 `/private`——它包含 `/private/etc`——会被拒)。另有 TOCTOU 防护:拒绝父目录本身可写的 root
  (父目录落在 workspace 或 scratch 区 `/tmp`、`/var/tmp`、Darwin temp/cache 之内——可写父目录
  允许命令 `rm root && ln -s / root`,下条命令的 realpath 跟随符号链接即突破沙箱)。任一条目
  非法即启动报错,绝不半应用。本文件只做形状校验(`writable` 必须是非空字符串列表)。
- **SDK**:`HeadlessRuntimeConfig` / `ClientConfig` 的 `sandbox_writable`(`None` 跟随本文件,
  显式序列整体覆盖;非 sandbox 模式下丢弃,与 CLI 一致)。

## `prompts` —— 内置与自定义主表面 system prompt preset

主会话的常驻 system prompt 默认是内置 react(工程助手)。本节允许定义若干命名
preset(名 → markdown 文件路径),把主表面换成用户自己的 persona,用于非编码类
工作(写作、研究等)。启动时选定,会话内不切换。

安装包自带 [`security`](../../austere/core/prompts/builtin/security.md)（安全工程）和
[`intelligence`](../../austere/core/prompts/builtin/intelligence.md)（通用情报搜集与研判）。
它们与内置 skill 一样作为 Markdown package-data 随包发布，运行时直接从包内读取，
升级随包更新；安装和启动均不复制文件到用户目录、不改写用户设置。
`security_ultra` 不在内置目录中，仍可通过自定义文件配置使用。

`austere --list-prompts` 列出 `react`、内置角色和用户配置角色的实际来源、文件位置、
默认选择（`DEFAULT` 列的 `*`）和同名覆盖关系。该命令无需模型密钥，不启动会话，
不读取 persona 正文；未选中的用户文件缺失不妨碍列出配置，配置格式错误仍报错。
`react` 使用代码中的 profile，没有单独的 Markdown 文件。

直接启动用 `austere --prompt intelligence`；希望默认使用它，只需以下设置：

```json
"prompts": { "active": "intelligence" }
```

未设置 `active` 时仍默认使用 `react`。添加自己的角色或覆盖内置角色可沿用文件映射：

```jsonc
"prompts": {
  "active": "writer",                                  // 可选:默认选用的 preset;缺省 = 内置 react
  "presets": { "writer": "~/.austere/prompts/writer.md" }  // 名 → markdown 路径(支持 ~)
}
```

**替换语义**:固定基础身份层(priority 0)始终声明 Austere 是交互式 AI 代理。
preset 文件内容作为单层 persona(priority 1),**整体替换** react 的角色、principles、
communication、delivery、engineering workflow **以及 safety 层**;同时保留其他框架
契约层(runtime reminder 契约、工具使用规则、「拒绝即硬约束」、回合收尾)与照常
注入的指令带(环境事实、项目文件、记忆、技能、工具指导)。

> ⚠️ **内置安全红线随 safety 层一并被替换**:secrets 非披露(只报告已设置/
> 未设置)、隐藏 prompt 披露拒绝、破坏性操作与审批语义等文案在自定义 preset 下
> **不再注入**,由你的 markdown 自行承担。工具策略、审批门与沙箱等**机制**不受
> 影响(它们不依赖 prompt 文案),但模型侧的行为约束需要你自己写。语言政策
> (中文请求中文回复等)同样随 communication 层被替换,需要就自己声明。

- **选择通道与优先级**:SDK `system_prompt`(直接传 persona 文本)> CLI
  `--prompt <名>` > 本节 `active` > 内置 react。`--prompt react` 显式回到内置
  persona(可覆盖 `active`)。
- **同名覆盖**:名称先查询 `prompts.presets`，再查询包内角色目录。用户配置
  `"security": "~/.austere/prompts/security.md"` 时读取该文件；删除这个映射才恢复包内版本。
  文件路径支持 `~`；相对路径基于启动进程的当前工作目录，建议使用 `~` 或绝对路径。
  不自动扫描用户目录。`active` 可引用用户映射或内置名称，但 `react` 仍通过省略 `active`
  或 CLI `--prompt react` 选择，不能作为自定义 preset 名。
- **fail-closed**:`--prompt` 指向未定义的名、preset 文件缺失/不可读/为空,
  一律启动报错；用户同名覆盖损坏时也不回退到包内版本。本文件解析层校验名称及形状(名与路径
  为非空字符串);文件存在性与内容在启动解析 preset 时检查。
- **保留名拒绝**:preset 名不得用 `react`/`planner`/`compact`/`explorer`
  (`planner` 继续保留,其独立 profile 已移除)。
- **规划期保留 persona**:plan mode 通过短运行时提醒切换交付目标,不替换
  system 或工具 schema。compact(`/compact` 摘要)与探索子 agent 的 explorer
  面保持内置文案;子 agent 不继承自定义 persona。
- **resume 不持久化 persona**:恢复的 run 跟随当前配置(当前 `active` 或显式
  `--prompt`);显式 `--prompt` 会被 pin 进退出时提示的 resume 命令,隐式
  `active` 则随当前文件重新解析(改了 `active` 或删了文件,旧会话 resume 就会
  换 persona / 报错)。
- **token 成本**:`uv run python scripts/prompt_inventory.py --prompt-file <md>`
  渲染 custom 面的近似 token 数。

### 情报角色的研究方式

`intelligence` 使用当前可用的工具与已接入资料，先确认研究要求，再盘点来源、拆解
子问题、搜集核验、补证和组装情报链。用户未说明深度或验收要求时，通过现有
`ask_user_question` 选择“快速了解 / 标准研判 / 深入调查”，也支持用户自定义要求；
同一任务已有明确要求时不重复询问。提问工具不可用、被拒绝或无回答时，说明缺口并
结束当前回复等待补充，不默认展开调查。非交互 SDK 调用应在任务中明确研究要求。

报告区分事实、推断和假设，关键判断关联出处，保留冲突、替代解释与情报链断点。
默认在对话中交付，用户要求时再保存文件。角色不会新增搜索服务、浏览器、联网子代理
或后台监控能力；实际来源覆盖由当前工具和接入配置决定。

复杂调查通过内置 `research-graph` skill 的独立 Python 脚本维护工作区研究文件。
默认保存到 `.austere/research/`，不随会话回滚；查询、修改和离线报告均使用技能脚本。
参考资料通过 `austere://skills/research-graph/` 读取，脚本执行遵循普通审批与沙箱规则。
完整约定见 [研究图说明](../research_graph.md)。

## 优先级

- **选择**:`--provider`/`--model` > `active` > 内置 `deepseek`。
- **主表面 persona**:SDK `system_prompt` > `--prompt` > 文件 `prompts.active` > 内置 react。
- **生成参数 / runtime**:CLI flag(仅 `--token-budget` / `--compact-threshold` / `--max-steps`)或 SDK 显式参数(`retry_delays` 只有这一条显式通道,无 CLI flag)> 文件(model > provider `defaults`)> 内置默认。
- **沙箱可写目录**:`--sandbox-writable`(整体覆盖)> 文件 `sandbox.writable` > 空。
- **子 agent 模型/预算**:文件 `subagent` 段 > 继承主会话(模型)/ 内置默认(1200 秒、后台并发 8)。

## 环境变量

**参数类 env 已全部废除**,以下不再被读取:
`DEEPSEEK_THINKING_TYPE`、`DEEPSEEK_REASONING_EFFORT`、`OPENROUTER_REASONING_EFFORT`、`OPENAI_REASONING_EFFORT`、`ANTHROPIC_EFFORT`、`ANTHROPIC_THINKING_TYPE`、`ANTHROPIC_MAX_TOKENS`。请改用 `setting.json` 的 `params` 调这些。

仍然生效的 env 只有三类:

- `*_API_KEY`(鉴权):始终从环境读取。
- `*_BASE_URL`(传输):`DEEPSEEK_BASE_URL` / `OPENROUTER_BASE_URL` 仅在对应内置 preset 或 preset alias 未设 `base_url` 时作回退;`ANTHROPIC_BASE_URL` / `OPENAI_BASE_URL` 是对应标准 adapter 的默认传输回退。
- `LLM_USER_AGENT`(User-Agent 回退):顶层 `llm_user_agent` 未配置时,用于设置 LLM SDK client 的 `User-Agent`。可以设成简单值如 `austere`,或更规范的 `austere/0.1`。

## 内置 preset → adapter kind 翻译

内置 preset 分支会**自动注入** vendor 专属的生成默认;普通 `type` alias **不会**。若想在 `setting.json` 里复用这些默认,优先写 `preset`,不要手动复制。

| 内置 preset | 推荐写法 | 普通 `type` alias 需要手动写出 |
|---|---|---|
| `deepseek` | `preset: "deepseek"` | `extra_body.thinking.type = "enabled"`、`reasoning_effort = "high"`、`base_url = ".../v1"` |
| `openrouter` | `preset: "openrouter"` | `extra_body.reasoning.effort = "medium"`、`base_url = ".../api/v1"`、run-scoped `session_id` |

`temperature` 例外:`resolve_config` 会先种入 `temperature = 0.3`,再被文件参数覆盖,所以即使不写也是 0.3。Anthropic Messages 普通请求会发送该参数;如果同一请求开启 `thinking.type = "enabled"` 或 `"adaptive"`,adapter 会在发请求前过滤 `temperature`。

本地 endpoint 使用普通 `chat_completions` alias 并显式写 `base_url` / `api_key`;Anthropic 和 OpenAI 分别使用 `anthropic_messages` / `openai_responses` alias。可直接参考 [`setting.example.json`](./setting.example.json)。

## SDK

公共 SDK 通过 `ClientConfig` 配置，再传入 `austere.ask(..., config=config)` 或
`austere.Client(config)`；默认与 CLI 一样读取 `setting.json`。
下列字段均属于 `ClientConfig`，不再是 ask／Client 的扁平关键字参数。
底层 `build_headless_runtime` 继续接收 `HeadlessRuntimeConfig`。

- `read_settings=False`:完全忽略文件,纯显式配置嵌入。
- `settings_file=<路径>`:指向自定义文件(测试常用,保证 hermetic)。
- 显式传入的 `provider` / `model` / `compact_threshold` 等优先于文件;不传(`None`)则跟随 `active` / 文件。
- `tool_selection=ToolSelection(...)`:本文件没有对应键,它只走 SDK 参数——在 listing 层裁剪工具面
  (被裁掉的工具不进 LLM 视野,也不注入对应指导),与 plan mode 的限制是**叠加**关系,不会放松它。
- `system_prompt="..."`:直接传自定义 persona 文本(见「`prompts`」节的替换语义与警告),
  优先于文件 `prompts.active`;嵌入方不必写 `~/.austere` 文件。命名 preset 走
  `settings_file=` + 文件 `prompts.active`。
