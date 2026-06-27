# Provider Adapter 与多模态消息模型迁移计划

## 问题

本节描述迁移启动时的原始问题。Phase 2/3/4 已经把 core context、runtime output、
persistence 和 provider adapter 的主路径迁移到 provider-neutral `LLMMessage` / `LLMToolSchema`；
下面的条目保留为迁移背景和风险来源。

当前 Austere 的 LLM 链路实际绑定在 OpenAI Chat Completions 兼容形状上：

- `ContextWindow.messages` 是 `list[dict]`，基本直接保存 provider-shaped message。
- `ChatCompletionsCompatibleLLM` 调用 `client.chat.completions.create(messages=..., tools=...)`。
- tool schema 使用 OpenAI function-calling 格式。
- assistant tool call 使用 `message.tool_calls`。
- 工具结果使用 `role="tool"` + `tool_call_id`。
- stream parser 解析 `choices[0].delta`。
- system prompt 作为 `{"role": "system"}` 放在 messages 里。

这对 DeepSeek、OpenRouter、local OpenAI-compatible endpoint 很方便，但不适合直接接入
Anthropic Messages API，也不适合长期承载 OpenAI Responses API 和多模态能力。

Anthropic Messages API 的关键差异：

- `system` 是顶层请求参数，不是 message role。
- tool schema 是 `name` / `description` / `input_schema`。
- assistant 工具调用是 content block 中的 `tool_use`。
- 工具结果是下一条 `role="user"` message 里的 `tool_result` content block。
- stream 是 message/content-block 事件，不是 `choices[0].delta`。
- thinking / reasoning 的字段形态与 DeepSeek/OpenAI-compatible 不同。

如果继续把这些格式都塞进现有 OpenAI-shaped dict，core context、tool result、compact、
record/replay 和多模态输入会越来越难维护。

## 最终目标

把 Austere 演进为：

```text
runtime history / context projection
  -> provider-neutral LLMMessage / LLMToolSchema
  -> provider-specific adapter
  -> OpenAI Chat Completions / OpenAI Responses / Anthropic Messages
```

最终状态：

- core context、runtime output、compact、record/replay、SDK/REPL 输入都使用 provider-neutral
  的 LLM 语义模型。
- OpenAI Chat Completions、OpenAI Responses、Anthropic Messages 的差异只存在于 adapter
  中。
- `reasoning_content`、`thinking`、OpenAI `tool_calls` shape、Anthropic `tool_use`
  block 等 provider-specific 字段不泄露到 core 主路径。
- 多模态输入通过 content block 和 artifact/object store 引用进入上下文，普通 history、
  compact、summary、replay 不保存大块 base64 文本。
- 旧 run snapshot、旧 replay fixture、旧 OpenAI-shaped history 不做迁移支持；遇到旧格式时
  显式失败并提示需要重新开始 run 或重录 fixture。

## 过渡原则

- 允许第一阶段保留 `ContextWindow.messages: list[dict]`，但这只是兼容层，不是最终架构。
- 每个阶段必须写清临时债务和退出条件，避免 `dict -> LLMMessage -> wire dict`
  的往返永久化。
- `ToolNode` / `ToolExecutor` / approval / tool journal / rollback checkpoint 不在第一阶段替换。
- 现有 DeepSeek、OpenRouter、local Chat Completions provider 行为不能回退。
- 不把 Anthropic 当作 OpenAI-compatible base URL provider。
- Provider-specific kwargs 必须在 provider adapter 边界过滤或转换，不能全局透传。
- 实时流显示链路是稳定契约：

  ```text
  provider stream -> StreamChunk -> LLMNode -> EventKind -> RunEventSink
  ```

  Phase 1 必须让新 provider 适配现有 `StreamChunk` / `EventKind` 语义，而不是要求
  adapter 适配 provider-specific stream event。
- 本迁移允许 breaking persistence/replay artifacts。项目当前没有真实历史包袱，不为旧
  run snapshot、旧 replay fixture、旧 OpenAI-shaped history 维护 legacy 读取路径。
- 旧格式必须显式失败，不能静默错读或自动猜测迁移。
- 任何检查 API key 的行为只能报告 set/unset，不能输出实际值、长度、前后缀或 hash。

## Provider-neutral 模型草案

新增 `austere/core/llm/messages.py`，定义内部 LLM 语义模型。第一阶段它可以只在 adapter
内部使用；后续阶段逐步成为 context/runtime/persistence 主模型。

```python
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


ContentBlock = TextBlock | ImageBlock


@dataclass(frozen=True)
class LLMMessage:
    role: Literal["system", "user", "assistant", "tool"]
    content: list[ContentBlock] = field(default_factory=list)
    reasoning: ReasoningContent | None = None
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    # role="tool" 时表达工具结果；Anthropic adapter 再序列化为 user/tool_result block。
    tool_result: LLMToolResult | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TextBlock:
    text: str


@dataclass(frozen=True)
class ImageBlock:
    source: Literal["url", "base64", "file", "artifact"]
    uri: str = ""
    data: str = ""
    mime_type: str = ""
    artifact_id: str = ""


@dataclass(frozen=True)
class ReasoningContent:
    text: str = ""
    details: list[dict[str, Any]] | None = None
    visibility: Literal["hidden", "summary", "visible"] = "hidden"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMToolResult:
    tool_call_id: str
    content: list[ContentBlock]
    is_error: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMToolSchema:
    name: str
    description: str
    input_schema: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)
```

边界约定：

- core 字段统一叫 `reasoning`，不要叫 `thinking`。
- `thinking`、`reasoning_content`、`reasoning_details` 只作为 provider adapter 或一次性
  测试 fixture 重写时的输入/输出字段。
- `ContentBlock` 只表达普通内容块；tool use/result 分别由 `LLMToolCall` /
  `LLMToolResult` 表达，不再新增 `ToolUseBlock` / `ToolResultBlock`。
- `LLMMessage(role="tool")` 必须设置 `tool_result`；此时 `message.content` 只是可选的
  展示/摘要缓存，权威内容来自 `tool_result.content`。
- `LLMMessage(role!="tool")` 不得设置 `tool_result`。
- `LLMMessage.tool_calls` 只允许出现在 assistant message 上。
- provider 原始字段名只能进入 adapter-private raw/metadata，不能作为 core dataclass
  的一等字段。
- 现有 `austere.core.tools.contracts.call.ToolCall` 继续作为 runtime 与 `ToolNode` 的协议，直到
  runtime output 迁移阶段再收口转换点。

## 分阶段计划

### Phase 0 - Characterization 与契约冻结

目标：先冻结现有运行语义，避免后续迁移时破坏 tool chain、reasoning 和 record/replay。

状态：已落地。Phase 0 的 characterization tests 集中在
`tests/test_provider_adapter_phase0_contracts.py`，并复用现有 context、runtime、recording
测试。此阶段只冻结当前行为，不引入新 provider，不迁移主数据结构。

改动：

- 补或整理 characterization tests，覆盖当前 OpenAI-shaped 请求、stream parsing、
  tool call 聚合、tool result 投影、reasoning stripping、record/replay hash。
- 明确 `RunState.pending_tool_calls`、`ToolCall.arguments: str`、
  `ToolObservation.to_message()`、`NodeResult.messages` 的当前契约。
- 明确旧 run snapshot 和旧 replay fixture 不作为兼容目标；这些测试用于保护语义，不用于
  保留旧数据格式。

当前冻结契约：

- Chat Completions 请求仍由 `build_chat_completion_kwargs()` 生成：
  - `messages` 原样作为 OpenAI-shaped `list[dict]` 传入。
  - `tools` 非 `None` 时原样作为 OpenAI function-calling schema 传入；`None` 时不写
    `tools` key。
  - `default_kwargs` 与 call kwargs 直接合并，call kwargs 覆盖默认值。
  - streaming 请求只额外写入 `stream=True` 与默认
    `stream_options={"include_usage": True}`。
- DeepSeek、OpenRouter、local provider 都仍走 `ChatCompletionsCompatibleLLM` 的
  Chat Completions 请求形状。Phase 1 之前不得把它们改成其他 wire shape。
- Chat Completions stream parser 只把 `content` 解析为 text delta；`tool_calls[*].function.arguments`
  聚合为 `StreamChunk(delta_type="tool_call").tool_args`，不得作为 text delta 显示。
- reasoning delta 当前只识别 `reasoning_content` 和 `reasoning`，并通过
  `StreamChunk.reasoning_field` 保留 provider 字段名。未知字段如 `thinking` 不进入
  reasoning。
- `LLMNode` 将 tool call delta 按 `tool_index` 聚合为
  `austere.core.tools.contracts.call.ToolCall`：
  - `ToolCall.arguments` 是原始 JSON 字符串。
  - `ToolCall.raw` 和 persisted assistant message 使用 OpenAI `tool_calls` shape。
  - active tool chain 中的 reasoning 与 `reasoning_details` 仍保留在当前 assistant
    message 上，供下一轮工具结果后的 LLM 调用使用。
- `RunState.pending_tool_calls` 是 LLM 到 ToolNode 的运行时协议：
  - `NodeResult.tool_calls` 非空时替换 pending list。
  - `NodeResult.tool_observations` 非空时清空 pending list。
  - 普通 assistant message 不隐式修改 pending list。
- `ToolNode` 消费 `ToolCall.arguments` 时按 JSON string 解析；解析失败时走当前错误
  observation 路径，不改变 `ToolCall.arguments` 的类型契约。
- `ToolObservation.to_message()` 仍输出 Chat Completions tool result：
  `{"role": "tool", "tool_call_id": ..., "content": ...}`。artifact summary 会追加到
  `content`，权威 tool result 仍存在 `ToolObservation.result`。
- `NodeResult.messages` 仍是 provider-shaped dict list。`message_metadata` 按 message index
  合并进 history metadata；不要引入平行 message 抽象。
- record/replay 的 request hash 覆盖 provider、model、messages、tools 与合并后的 kwargs；
  fixture 只保存 summary 和 raw response/stream chunks，不保存完整 prompt 或 tool schema。
- Phase 0 测试只保护“当前语义”。Phase 1+ 若 bump schema 或改 replay fixture，可重录或删除
  旧 fixture；旧 run snapshot、旧 OpenAI-shaped history 不作为新 runtime 的兼容目标。

不改：

- 不新增 provider。
- 不迁移 context/window/runtime/persistence 数据结构。

退出条件：

- 现有 `uv run pytest` 通过。
- 有测试证明 DeepSeek/OpenRouter/local 的 Chat Completions 请求形状不变。
- 有测试证明 active tool chain reasoning 仍按当前规则保留。

### Phase 1 - Adapter 内部中立模型兼容层

目标：建立 provider-neutral message/tool/reasoning 模型和 adapter 边界，同时接入
Anthropic Messages API。此阶段中立模型只在 adapter 内部作为兼容层使用。

状态：已落地。实现集中在 `austere/core/llm/messages.py`、
`austere/core/llm/anthropic_messages.py`、provider config / factory / CLI / SDK provider
枚举，以及 `tests/test_provider_adapter_phase1.py`。现有 DeepSeek/OpenRouter/local 生产路径
仍走 Chat Completions dict path，Phase 1 新增的 Chat Completions serializer 只由单元测试保护，
不替换生产请求构造。

已落地内容：

- 新增 provider-neutral `LLMMessage` / content block / reasoning / tool call / tool result /
  tool schema dataclass，并加入基本 invariant 校验。
- 新增 OpenAI-shaped dict normalization：
  - text content、OpenAI content parts、assistant `tool_calls`、`role="tool"` tool result。
  - invalid JSON tool arguments fallback 为结构化占位，运行时 `ToolCall.arguments` 仍保持 JSON string
    契约。
- 新增 Chat Completions 纯 serializer，证明 text-only、tool call、tool result 能回到当前
  OpenAI-shaped request message。
- 新增 Anthropic Messages adapter：
  - `system` messages 合并到顶层 `system`。
  - OpenAI function schema 转 Anthropic `name` / `description` / `input_schema`。
  - assistant `tool_calls` 转 `tool_use` content block。
  - `role="tool"` messages regroup 成下一条 user message 的 `tool_result` blocks，覆盖连续工具结果
    和工具结果后接用户输入。
  - Anthropic non-stream response 和 stream tool use 输出仍转换成当前 `LLMNode` 可聚合的
    OpenAI-shaped assistant dict / `StreamChunk`。
  - Anthropic `input_tokens` / `output_tokens` 在 adapter 边界转换为现有 runtime `Usage`
    语义：`prompt_tokens` / `completion_tokens` / `total_tokens`。
  - Anthropic SSE `type="error"` 显式抛 provider error；若已产出模型 delta，则包装为
    `LLMStreamInterrupted`，让 runtime 保留 partial output，不会再伪造正常 done chunk。
- 新增 provider 接入：
  - provider 名：`anthropic`
  - API key env：`ANTHROPIC_API_KEY`
  - optional base URL env：`ANTHROPIC_BASE_URL`
  - `ANTHROPIC_MAX_TOKENS` 默认 4096
  - CLI choices、SDK `ProviderSetting`、`LLMFactory`、默认模型和 token budget 同步增加
    `anthropic`。
- record/replay 对 Anthropic 显式 unsupported，避免进入 OpenAI-compatible recording wrapper。
- Phase 1 当时暂不支持 Anthropic extended thinking，后续已在 Phase 4 完整化：
  - `thinking` request kwarg 会被 adapter 过滤到 `ignored_kwargs`，不传给 Anthropic。
  - 原因是当前 core 主路径仍持久化 OpenAI-shaped assistant dict，无法在 tool loop 中原样保存并回传
    Anthropic `thinking` / `redacted_thinking` content blocks；强行透传会在工具回合造成无效历史或
    provider 400。
  - 完整 thinking / redacted thinking block preservation 已由 Phase 4 adapter 完整化落地。

#### Phase 1a - 模型与纯 serializer/parser

- 新增 `LLMMessage` / `ContentBlock` / `ReasoningContent` / `LLMToolCall` /
  `LLMToolResult` / `LLMToolSchema`。
- 新增 normalization helper：
  - `normalize_messages(messages: list[dict]) -> list[LLMMessage]`
  - `normalize_tools(tools: list[dict] | None) -> list[LLMToolSchema]`
  - `llm_tool_call_to_runtime_tool_call(call: LLMToolCall) -> ToolCall`
  - `tool_observation_message_to_llm_result(message: dict) -> LLMToolResult`
- 把 `chat_completions.py` 语义标定为 Chat Completions adapter。可以短期保留文件名，
  但文档和测试中称为 Chat Completions compatible adapter。
- 新增 Chat Completions serializer 的纯函数和单元测试，证明 `LLMMessage -> OpenAI Chat dict`
  能保持 text-only、tool call、tool result 的请求形状。
- 不要求生产 Chat Completions 请求立刻走 `dict -> LLMMessage -> OpenAI Chat dict` 往返。
  这条生产路径等 Phase 2/3 主模型迁移后再切换。
- 新增 Anthropic serializer/parser 纯函数和单元测试：
  - `system` messages 合并到顶层 `system`。
  - user/assistant content 转 Anthropic content blocks。
  - OpenAI function schema 转 Anthropic `name` / `description` / `input_schema`。
  - assistant tool calls 转 `tool_use` content blocks。
  - `role="tool"` messages regroup 成 Anthropic user `tool_result` content blocks。
  - Anthropic `tool_use.input` 转回 `ToolCall.arguments` JSON string，保证 `ToolNode` 不改。
  - Anthropic stream events 转统一 `StreamChunk`。

#### Phase 1b - Anthropic runtime 接入

- 新增 `anthropic_messages.py` LLM adapter，使用 Phase 1a 的 serializer/parser。
- 新增 provider config：
  - provider 名：`anthropic`
  - API key env：`ANTHROPIC_API_KEY`
  - optional base URL env：`ANTHROPIC_BASE_URL`
  - 默认模型和 token budget
  - CLI choices、SDK `ProviderSetting`、`LLMFactory` 同步增加 `anthropic`
- Anthropic adapter 显式过滤 OpenAI-only kwargs：
  - `response_format`
  - `extra_body`
  - `reasoning_effort`
  - `stream_options`
- Anthropic adapter 在 Phase 1 也显式过滤 unsupported `thinking` kwarg；完整支持需要保留并回传
  Anthropic raw `thinking` / `redacted_thinking` blocks。该能力已在 Phase 4 落地。
- `response_format={"type": "json_object"}` 不传给 Anthropic；adapter 记录为 unsupported /
  ignored provider option。
- Anthropic stream 传输异常和 SSE `type="error"` 按现有 stream interruption 语义映射：
  只在已经产出模型 delta 后包装为 `LLMStreamInterrupted`；若尚未产出 delta，则保留 provider
  error。

#### Phase 1c - Record/replay 防误用

- record/replay 先改成 provider-aware guard：
  - replay/record wrapper 不再硬编码 OpenAI parser 名义覆盖所有 provider。
  - Anthropic + `--llm-record` / `--llm-replay` 在完整 fixture 支持前必须显式报
    unsupported。
  - 不能进入 `ChatCompletionsRecordingLLM`，也不能把 Anthropic raw event 喂给 OpenAI
    stream parser。
- 完整 Anthropic raw event fixture 和 replay parser 可放到 Phase 4。

#### Phase 1d - Streaming frontend compatibility

- Phase 1 不改变 `StreamChunk` dataclass 形状。
- Phase 1 不改变 `LLMNode` 发出的实时 frontend event 语义：
  - `EventKind.TEXT_DELTA`
  - `EventKind.THINKING_DELTA`
  - `EventKind.CONTENT`
- Anthropic stream parser 必须把 provider stream events 折叠成现有 `StreamChunk` 类型：
  - text delta -> `StreamChunk(delta_type="text")`
  - thinking delta -> `StreamChunk(delta_type="reasoning")`
  - `tool_use` / `input_json_delta` -> `StreamChunk(delta_type="tool_call")`
  - final usage / stop reason -> `StreamChunk(delta_type="done")`
  - `signature_delta` -> 累积到 parser state，并由 done chunk 的 `reasoning_details` 交给
    `LLMNode` 保存。
  - `type="error"` -> 抛错；不能作为空 chunk 忽略，也不能继续 yield done。
- tool call delta 不得作为 `TEXT_DELTA` 显示。
- reasoning delta 不得并入最终 assistant `content`。
- stream interruption 继续使用 `LLMStreamInterrupted` 语义，保留 partial content 和
  interrupted metadata。

不改：

- `ContextWindow.messages` 仍是 `list[dict]`。
- `LLMNode` 仍聚合并持久化 OpenAI-shaped assistant dict。
- `ToolObservation.to_message()` 仍输出 `role="tool"`。
- `NodeResult.messages` 和 snapshot 主结构不迁移。

临时债务：

- core 主路径仍保存 OpenAI-shaped dict。
- Chat Completions 生产路径暂时仍是旧 dict path；新 serializer 只通过单元测试保护。
- Anthropic adapter 需要从 OpenAI-shaped history regroup tool result。
- `StreamChunk.reasoning_field` 仍带 provider 命名。
- Anthropic extended thinking 是 Phase 1 的临时债务，已在 Phase 4 中通过 adapter-local raw
  `thinking` / `redacted_thinking` block preservation 和 serializer 回传补齐。

退出条件：

- DeepSeek/OpenRouter/local regression tests 通过。
- Chat Completions 生产请求形状未因 Phase 1 改动而改变。
- `anthropic` provider 能完成文本问答、tool call、tool result 回传、streaming text delta。
- Anthropic tool result regroup 覆盖连续工具结果、工具结果后接用户新输入、denied observation。
- Anthropic adapter 不原样透传 OpenAI-only kwargs。
- Anthropic adapter 不透传 Phase 1 尚不支持的 `thinking` kwarg。
- Anthropic stream usage 映射到现有 runtime `Usage` 字段。
- Anthropic stream error event 有明确异常语义，不能被当作正常完成。
- record/replay 对 Anthropic 有明确行为：Phase 1c 至少显式 unsupported，不能误用 OpenAI
  recording wrapper。
- 旧 replay fixture 若与新 provider-aware schema 不兼容，测试 fixture 已重录或删除。

### Phase 2 - ContextWindow 与 context projection 迁移到中立消息

目标：core context 不再以 OpenAI-shaped dict 作为主模型。

状态：已落地。实现集中在 `ContextWindow.llm_messages` / `llm_tools`、context builders、
token counter、LLM adapter 入参、step input persistence codec，以及
`tests/test_provider_adapter_phase2.py`。`messages` / `tools` 暂时保留为 Chat Completions
projection；runtime output 和 history 主体仍按 Phase 3 计划继续使用旧 `NodeResult.messages`
双写路径。

改动：

- `ContextWindow` 新增主字段，例如：

  ```python
  llm_messages: list[LLMMessage]
  llm_tools: list[LLMToolSchema] | None
  ```

- `messages: list[dict]` 暂时保留为 deprecated Chat Completions projection；不承担旧
  snapshot 兼容职责。
- `AdaptiveHistoryBuilder` 从 `HistoryStore` 直接投影 `LLMMessage`。
- reasoning stripping 作用在 `LLMMessage.reasoning`，不再依赖 `"reasoning_content"` 等 dict key。
- tool observation 投影为 `LLMMessage(role="tool", tool_result=...)`。
- compact flat transcript 从 `LLMMessage` 生成，附件和 tool result 只展示摘要。
- token counter 支持 text/image/artifact blocks；默认可按图片 payload 粗估 provider/wire
  风险，context builder 可用 context-only 计数避免图片 payload 触发 compact。

不改：

- runtime output 可以暂时双写旧 `messages`。
- `ToolNode` 仍消费 `RunState.pending_tool_calls`。

临时债务：

- `ContextWindow` 可能短期双持 `llm_messages` 和 `messages`。
- 仍有少量 Chat Completions projection helper，等待 Phase 6 清理。

退出条件：

- graph 运行主路径使用 `ctx.window.llm_messages` 调 LLM。
- Chat Completions request 由 `LLMMessage` serialize 得到。
- reasoning stripping 测试不再依赖 provider key。
- 旧 snapshot /旧 history dict 不恢复；遇到旧 schema 时给出明确错误。

### Phase 3 - Runtime output 与 persistence 迁移到中立消息

目标：LLM 节点输出和持久化不再生成 OpenAI-shaped assistant dict。

状态：已落地。实现集中在 `NodeResult.llm_messages`、`HistoryStore.append_message()`、
`LLMNode` / `LLMStructNode` / plan 节点输出、message history persistence codec、
snapshot schema v2，以及 SDK/result、run summary、rollback 和 SQLite projection 的结构化
message 读取路径。schema v2 full step input snapshot 只保存 `llm_messages` / `llm_tools`，
deprecated `messages` / `tools` 投影清空；SQLiteRunStore 的 checkpoint
load 路径会对旧 snapshot schema 抛明确 `SnapshotVersionError`。`NodeResult.messages`
和 `LLMMessage.__getitem__()` / `get()` / dict-equality 仍作为 deprecated Chat Completions
projection 过渡层保留。

改动：

- Phase 3 开始时 bump snapshot schema。新 runtime 明确拒绝旧 schema，不做旧 run
  自动迁移。
- `LLMNode` 聚合 stream 后产出 `LLMMessage(role="assistant", ...)`。
- `StreamChunk` 去掉或弱化 provider-specific `reasoning_field`，改为统一 reasoning delta
  语义；provider 原始字段只保留在 metadata/raw。
- 如果 Phase 3 修改 `StreamChunk` 或 `THINKING_DELTA` payload，这必须作为 frontend event
  contract migration 同步完成：
  - 更新 `LLMNode` 的 `StreamChunk -> EventKind` 映射。
  - 更新 TUI renderer / frontend view 对 reasoning delta payload 的读取。
  - 更新 step output / replay 中 reasoning metadata 的保存和回放。
  - 新 payload 使用 provider-neutral 字段，例如 `visibility` / `metadata`，不使用
    `reasoning_content` / `thinking` 作为一等字段。
- `NodeResult` 新增 `llm_messages` 或把 `messages` 迁移为 `list[LLMMessage]`，旧字段双写过渡。
- persistence codec 支持 `LLMMessage`、`ContentBlock`、`ReasoningContent`、tool call/result。
- history store 支持结构化 LLM message；旧 dict history 不做读取迁移。
- `ToolObservation.to_message()` 从 core 主路径移除，必要时保留为 Chat Completions projection helper。

不改：

- `ToolCall` 可以继续作为 `RunState.pending_tool_calls` 和 `ToolNode` 协议，直到有明确收益再迁移。

临时债务：

- snapshot schema 已 bump，并在 load 路径拒绝旧版本。
- `NodeResult.messages`、`ContextWindow.messages` 和 `LLMMessage` 的 dict-like projection 仍作为
  Chat Completions 兼容层保留，等待 Phase 6 清理。
- `ToolObservation.to_message()` 仍存在为旧 Chat Completions projection helper，但 context builder
  主路径已经使用结构化 `LLMMessage(role="tool", tool_result=...)`。

退出条件：

- 新 run 的 history/persistence 主体不包含 OpenAI `tool_calls` shape。
- 旧 run 不能恢复时有明确 schema error，不静默错读。
- `LLMNode` 不再手写 OpenAI-shaped assistant message。
- frontend 实时 text/reasoning/content 事件顺序和显示语义由 regression tests 覆盖。

### Phase 4 - Provider adapter 完整化

目标：provider 差异收敛到 adapter/capability 层。

状态：已落地。实现集中在 Chat Completions compatibility 拆分、Anthropic Messages adapter
完整化、新增 OpenAI Responses adapter、`ModelCapabilities` / capability policy，以及
显式 structured-output kwargs 的 provider-aware 降级路径。planner draft 现已改为直接
Markdown，不依赖 JSON mode。测试集中在
`tests/test_provider_adapter_phase4.py`，并补充了 runtime / planner regression 覆盖。

已落地内容：

- 模块边界已经收口：
  - `austere/core/llm/chat_completions_compatible.py` 承载 DeepSeek、OpenRouter、local 等
    Chat Completions-compatible provider。
  - `austere/core/llm/chat_completions.py` 仅保留兼容 re-export。
  - `austere/core/llm/anthropic_messages.py` 承载 Anthropic Messages API。
  - `austere/core/llm/openai_responses.py` 承载 OpenAI Responses API。
- OpenAI provider 已接入 Responses adapter：
  - provider 名：`openai`
  - API key env：`OPENAI_API_KEY`
  - optional base URL env：`OPENAI_BASE_URL`
  - 默认模型、默认 token budget、CLI choices、SDK `ProviderSetting`、`LLMFactory` 均已同步。
  - record/replay 对 OpenAI Responses 先显式 unsupported，避免误走 OpenAI-compatible recording
    wrapper。
- OpenAI Responses adapter 已覆盖：
  - system -> 顶层 `instructions`。
  - text/image content block -> `input_text` / `input_image`，其中 `input_image` 显式写入
    `detail="auto"`。
  - artifact/file image reference -> `file_id`。
  - assistant tool call / tool result -> Responses tool loop items。
  - Responses reasoning item 在手动上下文 / tool loop 中作为 `type="reasoning"` input item 回传；
    stream parser 会从 `response.output_item.added` / `response.output_item.done` 捕获完整 reasoning
    item。
  - function tool schema -> Responses `function` tool；默认 `strict=False`，仅在
    `tool.raw["strict"]` 明确给出时尊重。
  - non-stream response parser 输出 provider-neutral `LLMMessage`，同时保留 legacy
    `message_raw` projection。
  - non-stream refusal content 读取 Responses `refusal` 字段；stream `response.refusal.delta`
    映射为普通 text chunk，避免拒答内容被静默丢弃。
  - stream parser 覆盖 text delta、reasoning delta、tool call argument delta、usage、done、
    failed/error 和 partial interruption。
  - Responses stream 顶层 `type="error"` 事件会读取顶层 `message` / `code`，保留真实 provider
    错误信息。
- Anthropic Messages adapter 已完整化：
  - 支持 text、tools、streaming、usage / stop_reason。
  - 支持 request `thinking` capability-aware 透传。
  - 支持 response / stream 中 `thinking`、`redacted_thinking`、`signature_delta` 的
    reasoning metadata 保存，并能在后续 tool loop 中回传 Anthropic thinking blocks。
  - thinking 回传只 preserve Anthropic 原始 `thinking` / `redacted_thinking` details，不从普通
    `ReasoningContent.text` 合成 provider-native thinking block。
  - 默认 `max_tokens` 和显式 `max_tokens` 都会受 `ModelCapabilities.max_output_tokens` cap。
  - `response_format`、`extra_body`、`reasoning_effort` 等 OpenAI-only kwargs 不进入 Anthropic
    payload；不支持的 provider option 会进入 `ignored_kwargs`。
- `ModelCapabilities` 已实际驱动 provider option 决策：
  - `tool_calling=False` 时 adapter 在边界拒绝本轮 tools 和历史 tool loop。
  - `vision=False` 时 adapter 在边界拒绝图片输入；policy 同时支持 provider-neutral
    `LLMMessage` 和迁移期 legacy dict messages。
  - `reasoning=False` 时过滤 `reasoning_effort`、Responses `reasoning`、Anthropic `thinking`，
    以及 Chat Completions `extra_body.reasoning` / `extra_body.thinking`。
  - `reasoning=False` 时也会剥离历史 provider-native reasoning blocks：
    Chat Completions `reasoning` / `reasoning_content` / `reasoning_details`、Anthropic
    `thinking` / `redacted_thinking`、Responses `type="reasoning"` item。
  - `json_mode=False` 时，adapter 会过滤或拒绝调用方显式传入的 JSON mode 请求；当前
    planner draft 路径不再依赖 JSON mode。
  - `parallel_tool_calls=False` 时过滤对应 provider option。
  - `max_output_tokens` 会在 adapter 边界 cap 请求输出 token。
  - `context_window` 会在 runtime start 时 cap token budget。
- Structured output kwargs 已 provider-aware：
  - 调用方显式传入的 `response_format` 由 adapter 按 provider 能力过滤、翻译或记录
    ignored kwargs。
  - planner draft 现在直接输出 Markdown plan；`LLMStructNode` 不再主动传
    `response_format={"type":"json_object"}`，也不写 `message_metadata["structured_output"]`。
  - acquire 阶段取消不会因节点内部 metadata 初始化覆盖原始 cancellation。
- Provider-specific kwargs 透传已收口：
  - OpenAI Responses 不再展开 `extra_body` 为 SDK 顶层未知参数。
  - Responses `response_format` 会从 Chat Completions 风格
    `{"type":"json_schema","json_schema":...}` 翻译为 Responses `text.format` 形状。
  - Chat Completions 在 reasoning disabled 时只删除 `extra_body` 内 reasoning/thinking 相关
    字段，保留其它 provider 扩展。
  - Chat Completions record/replay wrapper 复用 capability-aware request 构造；fixture hash /
    summary 基于过滤后的实际请求，避免 `--llm-record` / replay 绕过 adapter policy。

改动：

- 形成明确模块边界：

  ```text
  austere/core/llm/chat_completions_compatible.py
  austere/core/llm/anthropic_messages.py
  austere/core/llm/openai_responses.py
  ```

- Chat Completions adapter 服务 DeepSeek、OpenRouter、local、OpenAI Chat-compatible provider。
- Anthropic Messages adapter 完整支持：
  - text
  - tools
  - streaming
  - usage / stop_reason
  - thinking / redacted thinking metadata
- OpenAI Responses adapter 支持：
  - `input_text`
  - `input_image`
  - file id / artifact reference
  - Responses stream
  - tool loop
- `ModelCapabilities` 实际参与 provider option 决策：
  - tools
  - vision
  - reasoning
  - JSON mode / structured output
  - parallel tool calls
  - max context / max output
- `response_format={"type":"json_object"}`、reasoning effort 等从全局 kwargs 透传改为
  capability-aware provider option；planner draft 不再使用 JSON 输出协议。

不改：

- 不新增没有实际第二实现的抽象基类，例如通用 `messages_api_compatible`。

退出条件：

- 每个 adapter 有独立 request serializer、response parser、stream parser、参数过滤测试。
- provider-specific raw fields 不进入 core 主模型。
- 显式 structured-output kwargs 在不支持 JSON mode 的 provider 上有明确过滤/降级路径和测试；
  planner direct Markdown draft 路径不依赖 JSON mode。

当前验证：

- `uv run pytest tests/test_provider_adapter_phase4.py`
- `uv run pytest`
- `uv run ruff check .`

### Phase 5 - 多模态输入链路

目标：从 SDK/REPL 到 context/adapter 完整支持附件和图片。

状态：已落地。Phase 5 当前只支持图片附件；其它文件/多模态类型会在入口显式拒绝，留待后续
需要时再设计。实现集中在 SDK/REPL attachments 入口、app 层 ingestion、artifact/object store
持久化、context projection 的历史附件降级、provider 调用前 artifact image materialization，以及
plan/structured path 的附件透传。

已具备的前置能力：

- `LLMMessage` content blocks 已包含 `ImageBlock(source="url" | "base64" | "file" | "artifact")`。
- OpenAI Responses、Chat Completions、Anthropic adapter 已能把 `ImageBlock` 序列化到各自
  provider wire shape。
- `ModelCapabilities(vision=False)` 会在 adapter 边界拒绝图片输入。
- token counter 可按图片 payload 估算 provider/wire 风险，也支持 context-only 计数；自动
  compact 使用 context-only 计数，避免当前轮图片在主模型看到之前被 compact 吞掉。
- persistence codec 能保存和恢复 `ImageBlock`。

当前能力：

- SDK / REPL 支持图片附件入口：
  - `ask(prompt, attachments=[...])`
  - `Client.ask(prompt, attachments=[...])`
  - REPL `/attach <path>`
- 图片附件当前只支持 image MIME，单张上限为 10 MiB；超限图片在附件入口或 provider
  调用前拒绝。
- 本地图片进入 artifact store；SQLite autosave 通过 content-addressed object store
  持久化用户附件 bytes；`LLMMessage` content blocks 只保存 `ImageBlock(source="artifact")`
  符号引用，不携带 base64 data；run snapshot 的 artifact codec 层通过标准 bytes 编码
  保存附件内容（手动 `/save` / MemoryRunStore 路径）。
- `LLMMessage` 用户消息只保存 prompt、附件摘要和 `ImageBlock(source="artifact")`。
- Provider 调用前临时把当前 turn 的 artifact image materialize 为 `ImageBlock(source="base64")`；
  该 materialized block 不写回 history、context snapshot 或 run snapshot。
- Context projection 只保留最新用户消息的真实 image block；历史附件默认降级为附件摘要文本，
  避免后续 turn 重复发送图片 payload。
- Plan mode 中 `/attach image && /plan ...` 会让 planner 看图；plan approve 后，approved-plan
  react context 会携带同一附件引用，ReAct 执行阶段也能看图。
- compact / summary 默认只看到附件摘要，不泄露原始 payload。
- `vision=False` provider 在 adapter 边界明确拒绝图片输入。
- LLM record/replay 遇到图片附件时显式 unsupported，避免 base64 进入 fixture hash 或产生
  不稳定/不完整的 replay 语义。

未落地内容：

- 非图片文件、多页文档、音频、视频等其它多模态附件。
- 图片附件下的 LLM record/replay fixture contract；当前策略是显式失败，不保存 payload。

改动：

- SDK：
  - `ask(prompt, attachments=[...])`
  - `Client.ask(prompt, attachments=[...])`
- REPL：
  - `/attach <path>`
- artifact/object store：
  - 图片进入 artifact store 或 content-addressed object store。
  - `LLMMessage` 只保存 `artifact_id`、URI、MIME、摘要，不直接保存大块 base64。
- context projection：
  - 当前 turn 可带真实附件引用。
  - summary/compact/run replay 默认只展示附件摘要；LLM record/replay 的图片附件 fixture
    contract 留到后续阶段，当前显式失败且不保存 payload。
- adapter：
  - OpenAI Responses：`input_image`。
  - OpenAI Chat：`image_url` content part。
  - Anthropic：`image.source`。
- token counter：
  - 默认对图片做 provider/wire payload 粗估。
  - context builder 使用 context-only 计数，图片 payload 不触发自动 compact。
  - 禁止把 base64 当普通 prompt 文本统计。

退出条件：

- SDK 和 REPL 都能传入图片附件。
- `LLMMessage` / context snapshot 不保存 materialized base64 image block。
- LLM record/replay 遇到图片附件时显式失败，且不把 base64 写入 fixture hash / summary。
- compact/summary 不泄露附件原始 payload。
- 不支持 vision 的 provider 能给出明确错误或降级说明。

### Phase 6 - 清理兼容层

目标：删除第一阶段引入的临时兼容债务。

状态：已落地。Phase 6 作为 breaking cleanup 删除 Phase 1-3 的兼容层，core/app/context/persistence
主路径已收敛到 provider-neutral `LLMMessage` / `LLMToolSchema`。

改动：

- 删除或隔离旧模块 / 类名兼容层：
  - `openai_compatible.py` re-export shim 删除。
  - `OpenAICompatibleLLM` 改名为 `ChatCompletionsCompatibleLLM`，DeepSeek/OpenRouter/local
    继承关系同步更新。
  - `OpenAICompatibleRecordingLLM` 改名为 `ChatCompletionsRecordingLLM`；CLI/help/docs 描述为
    Chat Completions raw record/replay。
- 删除 dict-like `LLMMessage` 兼容 API：
  - 移除 `LLMMessage.get()` / `__getitem__()` / `__eq__(dict)`。
  - 移除依赖这些 API 的测试和调用点。
- 收口 legacy dict normalization 入口：
  - `ContextWindow.messages` / `tools` 不再是输入兼容入口；`ContextWindow` 主字段只接受
    `llm_messages` / `llm_tools`。
  - `HistoryStore.append_message()` 不再接受 OpenAI-shaped dict。
  - persistence codec 不再把 dict history content 自动 normalize 成 `LLMMessage`。
  - adapter 内部如仍需 legacy fixture 解析，应放在 adapter-private helper 或测试 fixture
    rewrite 工具中。
- 删除 runtime/node 双写：
  - `NodeResult.messages` 移除，节点只返回 `llm_messages`。
  - `LLMNode` / `LLMStructNode` / summarize / plan 相关节点不再调用
    `serialize_llm_message_to_openai_chat()` 写 deprecated projection。
  - run summary、SDK result、SQLite projection 继续从结构化 `LLMMessage` 读取。
- prompt/context 主路径改为结构化消息：
  - `PromptLayer.to_message()` 或 prompt assembly 输出迁移为 `LLMMessage`。
  - context builders 不再读取或断言 `window.messages`，测试改读 `window.llm_messages`。
- tool observation legacy helper 清理：
  - `ToolObservation.to_message()` 删除或仅保留在 Chat Completions projection helper 中。
  - `tool_observation_to_llm_message()` 保留为 core 主路径。
  - `tool_observation_message_to_llm_result()` 这类 OpenAI `role="tool"` dict 反解 helper
    移到 adapter/legacy fixture 范围或删除。
- 测试和文档迁移：
  - 测试不再从 `austere.core.llm.openai_compatible` 导入旧 shim；需要验证 Chat Completions
    adapter / wire projection 的测试直接导入 `austere.core.llm.chat_completions_compatible`。
  - 旧 OpenAI-shaped characterization tests 改为 adapter projection tests，避免约束 core 主路径。
  - 文档明确 core 禁止新增 provider-specific message key；provider-specific shape 只允许出现在
    adapter 或 Chat Completions wire projection helper。

退出条件：

- 新代码路径中 provider-specific message shape 只出现在 adapter 或 Chat Completions projection helper。
- 没有 `dict -> LLMMessage -> dict` 的 Chat Completions 主路径往返。
- core/app/context/persistence 不接受、不产出 OpenAI-shaped message dict。
- `ContextWindow.messages`、`NodeResult.messages`、dict-like `LLMMessage` API、`ToolObservation.to_message()`
  均已删除或降级到 adapter-private legacy 工具。
- record/replay 命名和文档不再暗示只能处理 OpenAI-compatible provider；不支持的 provider 仍明确
  unsupported。
- 旧 run /旧 fixture 不兼容时有明确错误；内部测试 fixture 已重录或重写。

边界说明：

- Phase 6 已完成的是“旧兼容层清理”和 Chat Completions record/replay 命名收口；Anthropic
  Messages / OpenAI Responses 的 raw record/replay 不是 Phase 6 的遗留缺口，而是独立的
  provider raw fixture 能力，放入 Phase 8。

### Phase 7 - Tool provider API 中立化

目标：把工具 schema 的 core 主路径从 OpenAI function-calling dict 收敛到 provider-neutral
`ToolDefinition` / `LLMToolSchema`，避免工具定义先序列化成 OpenAI wrapper、再 normalize 回中立模型。

状态：已落地。实现集中在 tool provider / executor 协议收口、React / plan / runtime context
wiring、MCP provider schema 缓存清理，以及相关测试迁移。Phase 7 之前主链路曾存在：

```text
ToolDefinition
  -> OpenAI function dict via provider.schemas()
  -> normalize_tools(...)
  -> LLMToolSchema
  -> provider adapter serializes to provider wire shape
```

改动：

- 将 `ToolProvider` 主协议收口为：
  - `list() -> list[ToolDefinition]`
  - `invoke(name, arguments) -> ToolResult`
  - 可选 `preview()` / `preflight()` 生命周期能力保持不变。
- 新增或替换 `ToolExecutor.llm_tools() -> list[LLMToolSchema]`：
  - 从 `ToolDefinition` 直接构造 `LLMToolSchema`。
  - `LLMToolSchema.raw` 只保存确有价值的 provider/tool metadata，不保存 OpenAI function wrapper
    作为权威形状。
- React / plan context builder 改为接收 `list[LLMToolSchema]`：
  - `AdaptiveHistoryBuilder(..., tools=...)` 的主类型改为 `list[LLMToolSchema] | None`。
  - `PlanDraftContextBuilder` / `_plan_context_window()` 不再调用 `normalize_tools()` 反解
    OpenAI dict。
  - `build_react_graph()` / `build_plannable_react_graph()` 使用 `tool_executor.llm_tools()`。
- `ToolDefinition.to_openai_schema()` 和 `ToolProvider.schemas()`：
  - 删除，或降级为 Chat Completions adapter / legacy fixture helper。
  - 若短期保留，必须标记 deprecated，且不得被 core context 主路径调用。
- MCP provider：
  - 不再维护 `_schemas` OpenAI wrapper 缓存。
  - allowlist / exclude 基于 `ToolDefinition.name` 过滤。
  - MCP `inputSchema` 直接进入 `ToolDefinition.schema`，后续由 adapter serializer 转换。
- 测试迁移：
  - core/tool provider 测试断言 `ToolDefinition` / `LLMToolSchema`。
  - OpenAI function wrapper 形状只在 Chat Completions serializer/projection 测试中断言。
  - 覆盖 React、plan mode、MCP allowlist/exclude、token counter、record/replay request hash。

已落地内容：

- `ToolProvider` 主协议已只要求 `list()` / `invoke()`；`ToolDefinition.to_openai_schema()`、
  `ToolProvider.schemas()`、`ToolExecutor.schemas()` 已删除。
- `ToolExecutor.llm_tools()` 直接从 `ToolDefinition` 构造 `LLMToolSchema`，不保存 OpenAI wrapper。
- React / plan / runtime context builder 均直接传递 `LLMToolSchema`；core 主路径不再调用
  `normalize_tools()` 反解工具 schema。
- MCP provider 不再维护 `_schemas` OpenAI wrapper 缓存，MCP `inputSchema` 直接进入
  `ToolDefinition.schema`。

不改：

- `ToolCall` 继续作为 runtime 与 `ToolNode` 的协议，`ToolCall.arguments` 仍是 JSON string。
- `ToolInvocation` / approval / policy / journal / rollback 不因 schema API 中立化改变语义。
- Provider adapter 仍负责把 `LLMToolSchema` 转成各自 wire shape：
  - Chat Completions function tool。
  - Anthropic `input_schema` tool。
  - OpenAI Responses function tool。
- `StreamChunk.reasoning_field` / `THINKING_DELTA` metadata 的 provider 字段收口不属于工具 schema
  中立化，放入 Phase 8。

退出条件：

- core context / graph construction 不再调用 `ToolExecutor.schemas()` 或 `ToolProvider.schemas()`。
- `ToolProvider` 主协议不要求 OpenAI-shaped schema 返回值。
- React / plan / compact 相关 context builder 的工具入参均为 `LLMToolSchema`。
- MCP、本地、组合 provider 均只通过 `ToolDefinition` 暴露工具定义。
- `dict -> LLMToolSchema -> dict` 的工具 schema 主路径往返消失；provider-specific tool shape
  只出现在 adapter serializer 或 Chat Completions projection helper。
- 全量 `uv run pytest` 和 `uv run ruff check .` 通过。

### Phase 8 - Raw record/replay 与 reasoning stream 契约收口

目标：把 Phase 6/7 之后仍有意保留的两个后续项独立收口：

1. 清理 streaming reasoning 路径上的 provider 字段命名泄露，把实时 event 和 runtime reasoning
   metadata 收敛到 provider-neutral 契约。
2. 为 Anthropic Messages / OpenAI Responses 定义 provider-specific raw record/replay adapter，避免
   新 provider 继续只能显式 unsupported。

状态：Phase 8a 已落地；Phase 8b 未落地，且高度 deferred。当前 runtime 普通调用已经支持
`anthropic` 和 `openai`；只有 `--llm-record` / `--llm-replay` 对 Anthropic Messages 和
OpenAI Responses 显式 unsupported。8b 属于 provider raw fixture 测试基础设施增强，不是当前
主运行链路或 Phase 8a reasoning 契约收口的前置条件。

8a 落地前，`StreamChunk.reasoning_field` / `metadata.provider_field` 曾作为迁移期桥接字段存在，
用于：

- Chat Completions adapter 区分 DeepSeek `reasoning_content` 和 OpenAI-compatible `reasoning`。
- Anthropic stream 把 `thinking_delta` 折叠为 `StreamChunk(delta_type="reasoning")` 时保存来源。
- OpenAI Responses stream 把 reasoning delta 折叠为同一 runtime 语义。
- Chat Completions serializer 在 tool loop 中按原 wire 字段回传 reasoning，避免改变现有
  DeepSeek/OpenRouter/local 行为。

#### Phase 8a - Reasoning stream 契约收口

状态：已落地。当前结果：

- `StreamChunk` 不再暴露 `reasoning_field`，stream parser 通过 `reasoning_metadata` 携带
  adapter-private wire metadata。
- `LLMNode` / `LLMStructNode` / summarize 发出的 `EventKind.THINKING_DELTA` payload 保持
  provider-neutral `{"text": ...}`，不再暴露 `reasoning_content` / `thinking` 等 wire 字段名。
- `ReasoningContent.metadata` 使用 `wire_format` / `wire_reasoning_field` 这类 adapter-private key；
  core 其它路径不依赖 provider 字段命名。
- Chat Completions serializer 只在 `wire_format in {None, "chat_completions"}` 时回传 reasoning，
  避免把 Anthropic / OpenAI Responses 的 raw reasoning details 写成 Chat Completions 字段。

建议分步改动：

1. 先清理实时 event payload：
   - `EventKind.THINKING_DELTA` payload 保留 provider-neutral `{"text": ...}`，必要时只保留通用
     `metadata`，不得暴露 `reasoning_content` / `thinking` 作为一等字段。
   - 更新 TUI / runtime / replay tests，证明显示语义不变。
2. 再重命名内部 adapter metadata：
   - 将 `provider_field` 收口为 adapter-private metadata，例如
     `wire_format="chat_completions"` / `wire_reasoning_field="reasoning_content"`。
   - Chat Completions serializer 只读取新的 adapter-private key；core 其它路径不依赖 provider 字段名。
3. 最后替换 `StreamChunk.reasoning_field`：
   - 引入 provider-neutral `reasoning_metadata` / `reasoning_details`，或把 provider raw 信息只放入
     adapter-local raw/details。
   - Chat Completions / Anthropic / OpenAI Responses stream parser 全部迁移到新字段。
   - 重写或重录保存 `expected_parsed_chunks` 的 fixture。

不改：

- 不改变 `StreamChunk(delta_type="reasoning") -> EventKind.THINKING_DELTA` 的基本语义。
- 不把 Anthropic `thinking` / `redacted_thinking` 合成为跨 provider 的普通文本回传；Anthropic
  adapter 只 preserve provider 原始 thinking details。
- 不破坏 DeepSeek/OpenRouter/local active tool chain reasoning 回传。

退出条件：

- `StreamChunk` 的 public runtime contract 不再暴露 `reasoning_field`。
- `THINKING_DELTA` payload 不包含 provider wire 字段名。
- core 主路径中的 `ReasoningContent` 只表达 provider-neutral reasoning；provider raw/wire 细节只存在于
  adapter-private metadata/details。
- Chat Completions、Anthropic、OpenAI Responses 的 streaming reasoning、tool loop reasoning 回传、
  stream interruption、TUI thinking display 均有 regression 覆盖。
- record/replay fixture 若保存 parsed chunks，已随新 `StreamChunk` schema 重录或重写。

#### Phase 8b - Provider-specific raw record/replay

状态：未落地，高度 deferred。当前策略是保留显式 unsupported，不让 Anthropic/OpenAI Responses
误走 Chat Completions recording wrapper。只有在需要为 Anthropic/OpenAI Responses 建立 provider-native
raw fixture 回归时，才应重新评估是否启动本阶段。

当前情况：

- `ChatCompletionsRecordingLLM` 只支持 DeepSeek / OpenRouter / local 这类 Chat Completions provider。
- fixture hash 基于 Chat Completions wire `messages` / `tools` / filtered kwargs。
- replay 把 `raw_response` / `raw_stream_chunks` 交回 Chat Completions parser；不能安全解析
  Anthropic SSE event 或 OpenAI Responses event。
- record/replay 遇到图片附件仍显式 unsupported，避免 base64 payload 进入 fixture 或 request hash。

改动：

- 引入 provider raw fixture adapter 边界，例如：

  ```text
  LLMRecordingLLM
    -> ChatCompletionsRawRecordingAdapter
    -> AnthropicMessagesRawRecordingAdapter
    -> OpenAIResponsesRawRecordingAdapter
  ```

- 每个 raw adapter 必须独立定义：
  - request serializer：使用该 provider 实际 adapter 的 payload，而不是 OpenAI projection。
  - raw record：保存 provider-native response / stream event。
  - raw replay：把 provider-native raw event 交给对应 provider parser。
  - request hash / summary：基于实际过滤后的 provider payload，但不保存完整 prompt、tool result、
    system prompt、tool schema、API key、base URL 或用户附件 payload。
- fixture schema bump，记录 `wire_format` / `provider` / `schema_version`，明确旧 fixture 不自动迁移。
- Anthropic record/replay 保存 Messages API response JSON 或 SSE `data:` event。
- OpenAI Responses record/replay 保存 Responses response JSON 或 `response.*` stream event。
- replay mismatch error 必须包含 provider/model/method/hash，不泄露 prompt 或 secret。
- CLI/help/docs 继续说明 raw record/replay 是测试基础设施，不是用户侧能力增强。

不改：

- 不通过录制 `StreamChunk` 来绕过 provider parser；fixture 必须保存 provider raw shape。
- 不在 Phase 8b 支持图片附件 record/replay；图片 fixture contract 需另行定义 content hash、MIME、
  block 位置等摘要规则，且不得保存 base64 payload。
- 不让 Anthropic/OpenAI Responses 误走 Chat Completions recording wrapper。

退出条件：

- Chat Completions 旧 fixture 语义继续通过，或明确按新 schema 重录。
- `--provider anthropic --llm-record/--llm-replay` 能覆盖 text、tool call、tool result、
  streaming text/reasoning、usage、stream error / interruption。
- `--provider openai --llm-record/--llm-replay` 能覆盖 Responses text、tool loop、reasoning item、
  refusal、usage、stream error / interruption。
- fixture summary 不包含 prompt、system prompt、tool result、tool schema 正文、API key、base URL、
  环境变量值或附件 payload。
- 记录/回放路径复用 adapter policy 和 capability filtering，request hash 基于实际 provider payload。

顺序说明：

- 先做 Phase 8a，再做 Phase 8b。原因是 raw record/replay 会固化 provider stream parser 的输出；
  若先扩展 Anthropic/OpenAI Responses fixture，再清理 `StreamChunk.reasoning_field`，fixture 迁移成本更高。

## 测试矩阵

默认测试使用 fake SDK/client 和 fake stream events，不依赖真实 provider API、网络或 API key。
真实 provider smoke tests 另列 integration，不进入常规 `uv run pytest` 必跑路径。

### Chat Completions regression

- DeepSeek/OpenRouter/local 的等价语义测试继续通过；旧 fixture 可按新 schema 重录或重写。
- OpenAI-shaped stream tool call 仍能拼出 `ToolCall`。
- text-only content 输出字符串，避免改变现有 provider 请求形状。
- reasoning stripping 行为不回退。

### Message normalization / serialization

- string content 转 `TextBlock`。
- OpenAI content parts 转内部 content blocks。
- `role="tool"` + `tool_call_id` 转 `LLMToolResult`。
- assistant `tool_calls` 转 `LLMToolCall`。
- invalid JSON tool arguments 有明确 fallback。
- `LLMMessage(role="tool", tool_result=...)` 能序列化回 OpenAI `role="tool"`。

### Anthropic serialization

- system messages 被抽到顶层 `system`。
- OpenAI function schema 正确转为 Anthropic `input_schema`。
- assistant tool call 正确转为 `tool_use` block。
- 单个和多个 tool observation 正确 regroup 为 user `tool_result` block。
- tool result 后接普通 user text 时，消息顺序合法且不丢内容。
- text block / image block 转 Anthropic content block。

### Anthropic stream parser

- `text_delta` -> `StreamChunk(delta_type="text")`。
- `thinking_delta` -> `StreamChunk(delta_type="reasoning")`。
- `signature_delta` 累积到 done chunk 的 `reasoning_details`。
- `tool_use` / input delta 能拼成完整 tool call。
- final usage / stop reason 能映射到 done chunk，且 Anthropic usage 转换为 runtime
  `prompt_tokens` / `completion_tokens` / `total_tokens`。
- stream `type="error"` 不会被静默忽略；已产出模型 delta 后转为 `LLMStreamInterrupted`，否则抛
  provider error。
- stream transport error 只在已经产出模型 delta 后包装为 `LLMStreamInterrupted`。

### Streaming / frontend event contract

- fake stream text delta -> `LLMNode` 按顺序 emit `EventKind.TEXT_DELTA`。
- fake stream reasoning delta -> `LLMNode` emit `EventKind.THINKING_DELTA`，且 reasoning
  不进入最终 assistant content。
- fake stream tool call deltas -> 聚合出 pending `ToolCall`，且 tool arguments 不 emit 为
  `EventKind.TEXT_DELTA`。
- done chunk usage -> `NodeResult.usage`。
- stream interruption after text delta -> partial assistant message + interrupted metadata。
- Anthropic fake stream events -> `StreamChunk` -> `LLMNode` 后，frontend event 序列与
  Chat Completions 等价语义一致。
- Anthropic `signature_delta` 通过 done chunk 的 `reasoning_details` 保存，不作为普通 text delta
  显示。

### Config / CLI / SDK

- `--provider anthropic` 可解析。
- `--provider openai` 可解析，并走 OpenAI Responses adapter。
- `HeadlessRuntimeConfig(provider="anthropic")` 可构建。
- `HeadlessRuntimeConfig(provider="openai")` 可构建。
- 缺少 `ANTHROPIC_API_KEY` 时只报未设置，不泄露 key 内容或长度。
- 缺少 `OPENAI_API_KEY` 时只报未设置，不泄露 key 内容或长度。
- `ANTHROPIC_BASE_URL` 可覆盖。
- `OPENAI_BASE_URL` 可覆盖。
- provider enum、default model、default token budget、banner/view 展示同步。
- `thinking` kwarg 在 Phase 1 被过滤；Phase 4 后仅在 reasoning capability 支持时进入
  Anthropic payload。

### Record / replay / persistence

- OpenAI-compatible fixture 按新 schema 重录或重写后继续覆盖同等语义。
- Phase 8b 落地前，Anthropic 和 OpenAI Responses raw fixture 仍明确 unsupported，不能误走
  Chat Completions parser。
- Phase 8b 落地后，Anthropic 和 OpenAI Responses fixture 使用对应 provider raw response / stream event，
  并由对应 provider parser 回放。
- Chat Completions record/replay wrapper 使用 capability-aware request 构造；request hash 基于
  过滤后的实际 messages、tools 和 provider kwargs。
- 旧 snapshot /旧 OpenAI-shaped history 遇到新 runtime 时显式失败。
- 新 snapshot 不保存 provider-specific message shape 作为主模型。

### Structured output / planner

- `response_format={"type":"json_object"}` 不被原样传给 Anthropic。
- 不支持 JSON mode 的 provider 通过 capability-aware filtering 或 explicit unsupported 降级。
- planner direct Markdown draft / no-`response_format` 路径有测试覆盖；adapter
  `response_format` 转换测试独立覆盖显式 structured-output kwargs。

### Anthropic extended thinking

- Phase 1 明确不支持 Anthropic extended thinking。
- Phase 4 已补完整 raw `thinking` / `redacted_thinking` block preservation 和 serializer 回传测试。
- adapter 只回传 Anthropic 原始 thinking details，不从普通 `ReasoningContent.text` 合成
  provider-native thinking block。

### Multimodal

- `ImageBlock`、adapter 图片序列化、token counter 的 payload/context-only 双模式和
  persistence codec 已具备。
- vision-capable provider 正确序列化图片；不支持 vision 的 provider 明确失败或降级。
- SDK attachments 和 REPL `/attach` 图片会进入 `LLMMessage` content blocks。
- artifact-backed image 的 `LLMMessage` content blocks 只保存符号引用
  (`source="artifact"`)，不携带 base64；artifact codec 通过标准 bytes 编码保存内容。
  SQLite autosave 通过 content-addressed object store 持久化用户附件 bytes。
- context projection 会把历史附件降级为摘要文本，只对最新用户消息保留真实 image block。
- compact/summary 只展示附件摘要。
- LLM record/replay 对图片附件显式 unsupported；后续若要支持，需要先定义 fixture hash / summary
  如何使用 content hash、MIME、block 位置等引用信息而不保存 payload。

建议验证命令：

```bash
uv run pytest
uv run ruff check .
```

## 风险矩阵

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 第一阶段 adapter normalization 永久化 | core 长期仍被 OpenAI dict 绑住 | Phase 2/3/6 写入退出条件，禁止把 Phase 1 当最终架构 |
| Anthropic tool_result regroup 错误 | 工具循环断裂或消息顺序非法 | 覆盖连续工具、用户 redirect、denied observation、multi-step tool chain |
| reasoning/provider 字段泄露 | context/replay 混入 `thinking` / `reasoning_content` | Phase 8a 收口 `StreamChunk` / `THINKING_DELTA` contract，core 主模型只用 `ReasoningContent`，provider raw 放 adapter-private metadata |
| record/replay 仍硬套 OpenAI parser | Anthropic replay 产生错误 chunk 或静默错配 | Phase 8b 前保持 unsupported；Phase 8b 后每个 provider 使用自己的 raw fixture adapter |
| provider kwargs 全局透传 | Anthropic/OpenAI Responses SDK 报错 | 每个 adapter 维护 allowlist/translator |
| streaming event contract drift | 前端实时显示错乱，thinking/text 混淆，tool args 被显示成正文，partial interruption 丢失 | 固定 `StreamChunk -> EventKind` 契约；Phase 8a 修改 payload 时必须同步 TUI/runtime/fixture regression tests |
| snapshot schema breaking change | 内部测试人员旧 run 无法 resume | 明确 schema error，提前通知并接受重新开始 run |
| 多模态 base64 进入 history | token/snapshot/compact 膨胀 | artifact/object store 引用，compact 只存摘要 |
| SDK/CLI provider 枚举不同步 | CLI 可用但 SDK 不可用，或反之 | Config/CLI/SDK 测试矩阵覆盖 |

## 全局验收标准

- 现有 DeepSeek/OpenRouter/local provider 行为不回退。
- `anthropic` provider 能完成普通文本问答。
- `anthropic` provider 能发起工具调用，并能把本地工具结果回传给模型继续回答。
- Anthropic streaming 能稳定输出 text delta 和 reasoning delta。
- Anthropic adapter 不把 OpenAI-only 参数原样传给 SDK。
- Phase 8a 后，core 主路径和实时 event 不泄露 provider-specific thinking/tool 字段命名；Phase 8a
  前允许 adapter-private metadata 为 Chat Completions tool loop 保留 wire reasoning 字段。
- `ContextWindow`、context builder、LLMNode、persistence 主路径最终迁移到 `LLMMessage`。
- Phase 8b 后 record/replay provider-aware；Phase 8b 前新 provider 必须显式 unsupported，不能静默误用旧 parser。
- `generate_stream()` 到 frontend 的实时 text/reasoning/tool/done 事件顺序稳定。
- Anthropic streaming 接入后，TUI 显示行为与 Chat Completions 等价语义一致。
- 多模态可以通过 content block 和 artifact reference 扩展，不需要重写 graph/runtime。

## 参考

- [OpenAI Function calling](https://developers.openai.com/api/docs/guides/function-calling)
- [OpenAI Images and vision](https://developers.openai.com/api/docs/guides/images-vision)
- [OpenAI Chat API](https://developers.openai.com/api/reference/resources/chat)
- [Anthropic Messages API](https://docs.anthropic.com/en/api/messages)
- [Anthropic tool use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview)
- [Anthropic vision](https://platform.claude.com/docs/en/build-with-claude/vision)
- [Anthropic streaming](https://platform.claude.com/docs/en/build-with-claude/streaming)
