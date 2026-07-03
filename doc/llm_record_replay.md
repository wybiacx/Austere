# LLM Raw Record/Replay

本文说明 Austere 的 Chat Completions raw record/replay 机制。它的目标是让 CI 和本地测试在不访问真实 API 的情况下，回归 Chat Completions provider adapter、planner Markdown draft、tool call streaming、reasoning 字段和 runtime 路径。

录制文件本身只是固定的 API 返回内容。它不是产品功能，也不能证明当前线上 provider 行为仍然相同；真正的价值来自把 fixture 接进 pytest，用固定 raw 返回去测试 Austere 自己的解析、聚合、状态机和持久化边界。

## 作用和非目标

适合用 record/replay 做的事：

- 回归 provider adapter：raw `reasoning_content` / `reasoning` / usage-only chunk / tool call 分片是否仍解析正确。
- 回归 runtime 路径：固定 LLM 输出后，断言 `RunState.pending_tool_calls`、tool observation、history message、planner state 是否正确。
- 回归重构风险：修改 context builder、planner、tool-call 聚合、LLM adapter 时，用真实 API 样本跑无网络测试。
- 降低 contributor/CI 门槛：没有 API key 也能跑接近真实 provider shape 的测试。

不适合用 record/replay 证明的事：

- 当前线上 provider 没有变。
- prompt 质量好或模型回答正确。
- 未录制路径没有问题。
- 模型推理稳定或非确定性行为可控。

因此，不应只把录制文件放进仓库就结束。每个 committed fixture 都应该至少有一个 pytest 消费它：要么校验 raw -> parsed 的 provider adapter 行为，要么驱动一条 runtime/planner/tool 路径并断言状态。

## 边界

录制边界在 `ChatCompletionsCompatibleLLM` 的 raw SDK response/chunk 层：

```text
OpenAI SDK object
  -> model_dump() raw dict
  -> parse_chat_completion_*()
  -> LLMCallResult / StreamChunk
  -> LLMNode / LLMStructNode / SummarizeNode / PlanDraftNode
```

fixture 保存 `model_dump()` 后的 raw dict，而不是保存解析后的 `StreamChunk`。这样 replay 时仍会执行 `parse_chat_completion_response()`、`parse_chat_completion_stream_chunk()` 和 `finish_chat_completion_stream()`，可以发现 provider 字段映射是否损坏。例如 DeepSeek 的 `delta.reasoning_content`、OpenAI-style 的 `delta.reasoning`、stream usage-only chunk、tool call 分片都会经过同一套 parser。显式传入的 `response_format={"type":"json_object"}` 仍可由 provider adapter 测试覆盖，但 planner draft 路径不再依赖该 kwargs。

不要把主 fixture 降级为只保存 `StreamChunk`。`StreamChunk` 可以作为 `expected_parsed_chunks` 辅助 debug，但不能作为 replay 的可信输入，否则会绕过 provider adapter。

## CLI 使用

录制 fixture：

```bash
uv run austere --provider deepseek --llm-record planner-basic
```

回放 fixture：

```bash
uv run austere --provider deepseek --llm-replay planner-basic
```

常用选项：

```bash
--llm-fixture-dir tests/fixtures/llm
--llm-record-overwrite
```

record 模式会访问真实 provider，因此需要对应 API key。replay 模式不访问真实 API、不实例化真实 OpenAI client，也允许缺少 API key；`resolve_config(..., require_api_key=False)` 会使用占位 key。

注意：`fs_auto_safety` 审批档的 LLM 安全审查器（`CommandSafetyReviewer`）不经过 record/replay 包装——它按 `safety_review` 配置（或主模型配置回落）懒构建独立 client。replay 场景不要切入 `fs_auto_safety` 档；若测试需要覆盖该档位，直接 stub 审查器。

## Fixture 格式

默认路径：

```text
tests/fixtures/llm/<fixture>.json
```

顶层格式：

```json
{
  "schema_version": 1,
  "fixture": "planner-basic",
  "entries": []
}
```

每个 entry 对应一次 LLM 调用，按调用顺序消费：

```json
{
  "provider": "deepseek",
  "model": "deepseek-v4-pro",
  "method": "generate_stream",
  "request_hash": "...",
  "request_summary": {
    "message_count": 2,
    "message_roles": ["system", "user"],
    "tool_names": ["read_file"],
    "kwargs_keys": ["extra_body", "reasoning_effort", "response_format", "temperature"],
    "json_mode": true
  },
  "raw_stream_chunks": [],
  "expected_parsed_chunks": []
}
```

Non-streaming `generate()` 使用 `raw_response`；streaming `generate_stream()` 使用 `raw_stream_chunks`。严格 replay 会校验 `provider`、`model`、`method` 和 `request_hash`。如果 fixture entry 被耗尽、顺序不符、hash 不匹配，或者 strict replay 结束后还有未消费 entry，会抛出 `RuntimeError`。

## 安全约束

fixture 不应保存：

- API key
- base URL
- 环境变量值
- 用户消息、system prompt、tool results、tool schema、完整 kwargs
- 完整 provider 请求正文

`request_hash` 会基于完整请求内容计算，用来发现 prompt/tools/kwargs 变化；`request_summary` 只保存角色、数量、tool 名称、kwargs key 和 JSON mode 标记，供人工查看。错误信息只打印 provider、model、method、request hash 和 fixture hash，不应打印 prompt 或密钥。未来如果需要完整会话复现，应由 run cassette/test harness 显式记录用户 transcript，而不是从 provider-shaped messages 中反推。

raw provider 输出会保存模型返回的文本、reasoning、tool call 和 usage。这些是回放 provider 行为所需数据，提交 fixture 前应确认内容不包含用户秘密或生产数据。

## 测试建议

最基础的测试模式是 cassette 解析回归：读取 committed fixture，把 `raw_stream_chunks` 重新交给 parser，再和录制时保存的 `expected_parsed_chunks` 精确比对。这能发现 parser 对真实 provider 字段的兼容性回归。

更有价值的测试模式是 runtime 回归：用 `ChatCompletionsRecordingLLM(mode="replay")` 消费 fixture，配合 fake 或真实 read-only tools 跑 graph，然后断言 Austere 的行为。例如一条 ReAct tool-call fixture 可以验证：

- 第一次 LLM 输出写入 assistant message。
- 第二次 LLM 输出聚合为正确 `ToolCall`。
- `ToolNode` 执行后写入 `ToolObservation`。
- 第三次 LLM 能消费 tool result 并生成最终回复。
- graph 最终停在 `human` waiting state，且 `pending_tool_calls` 清空。

新增 provider adapter 行为时，优先添加 raw parser 测试：

- `delta.reasoning_content` -> `StreamChunk(reasoning_field="reasoning_content")`
- `delta.reasoning` -> `StreamChunk(reasoning_field="reasoning")`
- 未支持的新字段保持显式测试，例如 v1 不解析 `delta.thinking`
- tool call 分片、usage-only chunk、finish reason、reasoning details 聚合

新增集成回归时，使用 committed raw fixture 覆盖一条真实 runtime 路径，例如：

- ReAct tool call 路径
- planner direct Markdown draft / tool-call 路径
- summarization/compact 路径

如果 provider 新增非 Chat Completions 响应形态，应为该 provider 定义自己的 raw fixture adapter，再映射到 `BaseLLM` 抽象；不要通过录制 `StreamChunk` 来规避 adapter 解析。当前 raw record/replay 只支持 DeepSeek、OpenRouter 和 `chat_completions` 这类 Chat Completions provider；Anthropic Messages 和 OpenAI Responses 不走这个 wrapper。
