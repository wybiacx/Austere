from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import anthropic

from austere.core.llm.adapter_constants import DEFAULT_MAX_TOKENS
from austere.core.llm.base import BaseLLM, LLMCallResult, StreamChunk, resolve_default_headers
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.capability_policy import (
    cap_max_output_tokens,
    require_tool_capability,
    require_vision_capability,
    should_pass_reasoning_option,
)
from austere.core.llm.errors import LLMProviderStreamError
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolResult,
    LLMToolSchema,
    ReasoningContent,
    TextBlock,
)
from austere.core.llm.retry import LLM_REQUEST_TIMEOUT

DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_CACHE_CONTROL = {"type": "ephemeral"}
# Anthropic 允许打 cache_control 断点的 block 类型;thinking/redacted_thinking 不接受断点。
_CACHEABLE_BLOCK_TYPES = frozenset({"text", "image", "tool_use", "tool_result", "document"})
_UNSET = object()
_OPENAI_ONLY_KWARGS = frozenset({"response_format", "extra_body", "reasoning_effort", "stream_options"})
_ANTHROPIC_KWARGS = frozenset(
    {
        "max_tokens",
        "temperature",
        "top_p",
        "top_k",
        "stop_sequences",
        "metadata",
        "output_config",
        "service_tier",
        "tool_choice",
        "thinking",
    }
)


@dataclass
class AnthropicRequest:
    payload: dict[str, Any]
    ignored_kwargs: dict[str, Any] = field(default_factory=dict)


@dataclass
class AnthropicStreamParseState:
    finish_reason: str = ""
    usage: dict[str, Any] | None = None
    reasoning_details: list[dict[str, Any]] = field(default_factory=list)
    reasoning_blocks: dict[int, dict[str, Any]] = field(default_factory=dict)
    tool_blocks: dict[int, dict[str, str]] = field(default_factory=dict)


class AnthropicStreamError(LLMProviderStreamError):
    def __init__(self, error_type: str, message: str, *, param: str = ""):
        super().__init__(
            message or ("" if error_type else "Anthropic stream error"), error_type=error_type, param=param
        )


def build_anthropic_messages_request(
    *,
    model_name: str,
    default_kwargs: dict[str, Any],
    messages: list[LLMMessage],
    tools: list[LLMToolSchema] | None = None,
    stream: bool = False,
    call_kwargs: dict[str, Any] | None = None,
    capabilities: ModelCapabilities | None = None,
) -> AnthropicRequest:
    llm_messages = _coerce_llm_messages(messages)
    llm_tools = _coerce_llm_tools(tools)
    effective_capabilities = capabilities or ModelCapabilities()
    if capabilities is not None:
        require_tool_capability(llm_tools, capabilities, llm_messages)
        require_vision_capability(llm_messages, capabilities)
    system, anthropic_messages = serialize_llm_messages_to_anthropic(
        llm_messages,
        include_reasoning=should_pass_reasoning_option(effective_capabilities),
    )
    payload: dict[str, Any] = {
        "model": model_name,
        "max_tokens": cap_max_output_tokens(DEFAULT_MAX_TOKENS, effective_capabilities),
        "messages": anthropic_messages,
    }
    if system:
        payload["system"] = system
    if llm_tools:
        payload["tools"] = [serialize_tool_schema_to_anthropic(tool) for tool in llm_tools]
    if stream:
        payload["stream"] = True

    merged_kwargs = {**default_kwargs, **(call_kwargs or {})}
    cache_setting = merged_kwargs.pop("cache_control", _UNSET)
    if cache_setting is _UNSET:
        cache_setting = DEFAULT_CACHE_CONTROL

    ignored: dict[str, Any] = {}
    for key, value in merged_kwargs.items():
        if key in _OPENAI_ONLY_KWARGS:
            ignored[key] = value
        elif key == "thinking" and capabilities is not None and not should_pass_reasoning_option(capabilities):
            ignored[key] = value
        elif key == "parallel_tool_calls":
            ignored[key] = value
        elif key == "max_tokens":
            payload[key] = cap_max_output_tokens(value, effective_capabilities)
        elif key in _ANTHROPIC_KWARGS:
            payload[key] = value
        else:
            ignored[key] = value
    if _anthropic_thinking_enabled(payload.get("thinking")):
        temperature = payload.pop("temperature", None)
        if temperature is not None:
            ignored["temperature"] = temperature
    if cache_setting:
        _apply_prompt_cache_breakpoints(
            payload,
            cache_setting if isinstance(cache_setting, dict) else DEFAULT_CACHE_CONTROL,
        )
    return AnthropicRequest(payload=payload, ignored_kwargs=ignored)


def _anthropic_thinking_enabled(value: Any) -> bool:
    return isinstance(value, dict) and value.get("type") in {"adaptive", "enabled"}


def _apply_prompt_cache_breakpoints(payload: dict[str, Any], cache_control: dict[str, Any]) -> None:
    # Anthropic 的 prompt caching 是显式 opt-in:不打 cache_control 断点则完全不缓存。
    # 用手动 block 级断点而非顶层自动 cache_control——后者仅官方 API 支持,兼容网关/
    # Bedrock/Vertex 不认。渲染序是 tools -> system -> messages:
    # - system 末块断点把 tools + system 一起缓存(跨轮稳定的读取点);
    # - 消息尾断点让多轮工具循环增量命中(上一轮的尾断点是下一轮的读取点)。
    system = payload.get("system")
    if isinstance(system, str) and system:
        payload["system"] = [{"type": "text", "text": system, "cache_control": dict(cache_control)}]
    for message in reversed(payload.get("messages") or []):
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in reversed(content):
            if isinstance(block, dict) and block.get("type") in _CACHEABLE_BLOCK_TYPES:
                block["cache_control"] = dict(cache_control)
                return


def serialize_llm_messages_to_anthropic(
    messages: list[LLMMessage],
    *,
    include_reasoning: bool = True,
) -> tuple[str, list[dict[str, Any]]]:
    system_parts: list[str] = []
    serialized: list[dict[str, Any]] = []
    pending_tool_results: list[dict[str, Any]] = []

    def flush_tool_results() -> None:
        if pending_tool_results:
            serialized.append({"role": "user", "content": list(pending_tool_results)})
            pending_tool_results.clear()

    for message in messages:
        if message.role == "system":
            text = _text_from_blocks(message.content)
            if text:
                system_parts.append(text)
            continue
        if message.role == "tool":
            assert message.tool_result is not None
            pending_tool_results.append(serialize_tool_result_to_anthropic(message.tool_result))
            continue

        flush_tool_results()
        content = []
        if message.role == "assistant" and include_reasoning:
            content.extend(serialize_reasoning_to_anthropic(message.reasoning))
        content.extend(serialize_content_blocks_to_anthropic(message.content))
        if message.role == "assistant":
            content.extend(serialize_tool_call_to_anthropic(call) for call in message.tool_calls)
        if content:
            serialized.append({"role": message.role, "content": content})

    flush_tool_results()
    return "\n\n".join(system_parts), serialized


def serialize_content_blocks_to_anthropic(blocks: list) -> list[dict[str, Any]]:
    serialized: list[dict[str, Any]] = []
    for block in blocks:
        if isinstance(block, TextBlock):
            if block.text:
                serialized.append({"type": "text", "text": block.text})
        elif isinstance(block, ImageBlock):
            serialized.append(_serialize_image_block(block))
    return serialized


def serialize_tool_schema_to_anthropic(tool) -> dict[str, Any]:
    return {
        "name": tool.name,
        "description": tool.description,
        "input_schema": tool.input_schema,
    }


def serialize_reasoning_to_anthropic(reasoning: ReasoningContent | None) -> list[dict[str, Any]]:
    if reasoning is None:
        return []
    if reasoning.metadata.get("wire_format") not in {None, "anthropic_messages"}:
        return []
    blocks: list[dict[str, Any]] = []
    details = reasoning.details or []
    for detail in details:
        if not isinstance(detail, dict):
            continue
        detail_type = detail.get("type")
        if detail_type == "thinking":
            block: dict[str, Any] = {
                "type": "thinking",
                "thinking": str(detail.get("thinking") if detail.get("thinking") is not None else reasoning.text),
            }
            if detail.get("signature"):
                block["signature"] = str(detail["signature"])
            blocks.append(block)
        elif detail_type == "redacted_thinking":
            block = {"type": "redacted_thinking"}
            for key in ("data", "signature"):
                if detail.get(key):
                    block[key] = detail[key]
            blocks.append(block)
    return blocks


def serialize_tool_call_to_anthropic(call: LLMToolCall) -> dict[str, Any]:
    return {
        "type": "tool_use",
        "id": call.id,
        "name": call.name,
        "input": call.arguments,
    }


def serialize_tool_result_to_anthropic(result: LLMToolResult) -> dict[str, Any]:
    content = serialize_content_blocks_to_anthropic(result.content)
    if not content:
        content = [{"type": "text", "text": ""}]
    block: dict[str, Any] = {
        "type": "tool_result",
        "tool_use_id": result.tool_call_id,
        "content": content,
    }
    if result.is_error:
        block["is_error"] = True
    return block


def parse_anthropic_message_response(raw: dict[str, Any]) -> LLMCallResult:
    message = anthropic_response_to_openai_message(raw)
    return LLMCallResult(
        usage=normalize_anthropic_usage(raw.get("usage")),
        message_raw=message,
        message=anthropic_response_to_llm_message(raw),
    )


def anthropic_response_to_llm_message(raw: dict[str, Any]) -> LLMMessage:
    text_parts: list[str] = []
    tool_calls: list[LLMToolCall] = []
    reasoning_text_parts: list[str] = []
    reasoning_details: list[dict[str, Any]] = []
    for block in raw.get("content") or []:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if text:
                text_parts.append(str(text))
        elif block_type == "tool_use":
            input_value = block.get("input") if isinstance(block.get("input"), dict) else {}
            tool_calls.append(
                LLMToolCall(
                    id=str(block.get("id") or ""),
                    name=str(block.get("name") or ""),
                    arguments=dict(input_value),
                    raw=dict(block),
                )
            )
        elif block_type == "thinking":
            thinking = str(block.get("thinking") or "")
            if thinking:
                reasoning_text_parts.append(thinking)
            detail = {"type": "thinking", "thinking": thinking}
            if block.get("signature"):
                detail["signature"] = str(block["signature"])
            reasoning_details.append(detail)
        elif block_type == "redacted_thinking":
            detail = {"type": "redacted_thinking"}
            for key in ("data", "signature"):
                if block.get(key):
                    detail[key] = block[key]
            reasoning_details.append(detail)

    reasoning = None
    if reasoning_text_parts or reasoning_details:
        reasoning = ReasoningContent(
            text="".join(reasoning_text_parts),
            details=reasoning_details or None,
            metadata={"wire_format": "anthropic_messages"},
        )
    return LLMMessage(
        role="assistant",
        content=[TextBlock("".join(text_parts))] if text_parts else [],
        reasoning=reasoning,
        tool_calls=tool_calls,
    )


def anthropic_response_to_openai_message(raw: dict[str, Any]) -> dict[str, Any]:
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in raw.get("content") or []:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if text:
                text_parts.append(str(text))
        elif block_type == "tool_use":
            tool_calls.append(
                {
                    "id": str(block.get("id") or ""),
                    "type": "function",
                    "function": {
                        "name": str(block.get("name") or ""),
                        "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False, separators=(",", ":")),
                    },
                }
            )

    message: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts) or None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return message


def parse_anthropic_stream_event(
    raw: dict[str, Any],
    state: AnthropicStreamParseState,
) -> list[StreamChunk]:
    event_type = raw.get("type")
    chunks: list[StreamChunk] = []

    if event_type == "message_start":
        message = raw.get("message")
        if isinstance(message, dict) and isinstance(message.get("usage"), dict):
            state.usage = _merge_anthropic_usage(state.usage, message["usage"])
    elif event_type == "error":
        error = raw.get("error") if isinstance(raw.get("error"), dict) else {}
        raise AnthropicStreamError(
            str(error.get("type") or ""), str(error.get("message") or ""), param=str(error.get("param") or "")
        )
    elif event_type == "content_block_start":
        index = int(raw.get("index") or 0)
        block = raw.get("content_block") if isinstance(raw.get("content_block"), dict) else {}
        block_type = block.get("type")
        if block_type == "tool_use":
            tool_id = str(block.get("id") or "")
            tool_name = str(block.get("name") or "")
            state.tool_blocks[index] = {"id": tool_id, "name": tool_name}
            chunks.append(
                StreamChunk(
                    delta_type="tool_call",
                    tool_index=index,
                    tool_id=tool_id,
                    tool_name=tool_name,
                )
            )
        elif block_type == "thinking":
            state.reasoning_blocks[index] = {
                "type": "thinking",
                "thinking": str(block.get("thinking") or ""),
                "signature": str(block.get("signature") or ""),
            }
        elif block_type == "redacted_thinking":
            detail = {"type": "redacted_thinking"}
            for key in ("data", "signature"):
                if block.get(key):
                    detail[key] = block[key]
            state.reasoning_blocks[index] = detail
    elif event_type == "content_block_delta":
        index = int(raw.get("index") or 0)
        delta = raw.get("delta") if isinstance(raw.get("delta"), dict) else {}
        delta_type = delta.get("type")
        if delta_type == "text_delta":
            chunks.append(StreamChunk(delta_type="text", text=str(delta.get("text") or "")))
        elif delta_type == "thinking_delta":
            block = state.reasoning_blocks.setdefault(index, {"type": "thinking", "thinking": "", "signature": ""})
            block["thinking"] = str(block.get("thinking") or "") + str(delta.get("thinking") or "")
            chunks.append(
                StreamChunk(
                    delta_type="reasoning",
                    text=str(delta.get("thinking") or ""),
                    reasoning_metadata={"wire_format": "anthropic_messages"},
                )
            )
        elif delta_type == "input_json_delta":
            chunks.append(
                StreamChunk(
                    delta_type="tool_call",
                    tool_index=index,
                    tool_args=str(delta.get("partial_json") or ""),
                )
            )
        elif delta_type == "signature_delta":
            signature = delta.get("signature")
            if signature:
                block = state.reasoning_blocks.setdefault(index, {"type": "thinking", "thinking": "", "signature": ""})
                block["signature"] = str(signature)
    elif event_type == "content_block_stop":
        index = int(raw.get("index") or 0)
        block = state.reasoning_blocks.pop(index, None)
        if block:
            if block.get("type") == "thinking" and not block.get("thinking") and not block.get("signature"):
                return chunks
            state.reasoning_details.append(dict(block))
    elif event_type == "message_delta":
        delta = raw.get("delta") if isinstance(raw.get("delta"), dict) else {}
        if delta.get("stop_reason") is not None:
            state.finish_reason = str(delta.get("stop_reason") or "")
        if isinstance(raw.get("usage"), dict):
            state.usage = _merge_anthropic_usage(state.usage, raw["usage"])

    return chunks


def finish_anthropic_stream(state: AnthropicStreamParseState) -> StreamChunk:
    reasoning_details = state.reasoning_details if state.reasoning_details else None
    return StreamChunk(
        delta_type="done",
        finish_reason=state.finish_reason,
        reasoning_details=reasoning_details,
        reasoning_metadata={"wire_format": "anthropic_messages"} if reasoning_details else {},
        usage=normalize_anthropic_usage(state.usage),
    )


def normalize_anthropic_usage(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    if "prompt_tokens" in raw or "completion_tokens" in raw or "total_tokens" in raw:
        return dict(raw)
    input_tokens = _int_token_count(raw.get("input_tokens"))
    output_tokens = _int_token_count(raw.get("output_tokens"))
    cache_hit_tokens = _int_token_count(raw.get("cache_read_input_tokens"))
    cache_write_tokens = _int_token_count(raw.get("cache_creation_input_tokens"))
    # Anthropic 的 input_tokens 是未缓存残量,总输入 = input + cache_read + cache_creation;
    # 内部 prompt_tokens 约定跟随 OpenAI 语义(含缓存的输入总量)。
    prompt_tokens = input_tokens + cache_hit_tokens + cache_write_tokens
    usage = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": prompt_tokens + output_tokens,
    }
    if cache_hit_tokens or cache_write_tokens:
        usage["cache_hit_tokens"] = cache_hit_tokens
        usage["cache_miss_tokens"] = input_tokens + cache_write_tokens
        usage["cache_write_tokens"] = cache_write_tokens
    return usage


def _stream_error_from_status(exc: anthropic.APIStatusError) -> AnthropicStreamError:
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    return AnthropicStreamError(
        str(error.get("type") or ""),
        str(error.get("message") or "") or str(exc),
        param=str(error.get("param") or ""),
    )


_DEFAULT_CAPABILITIES = ModelCapabilities(
    tool_calling=True,
    json_mode=False,
    reasoning=True,
    vision=True,
    stream_usage=True,
    parallel_tool_calls=True,
    context_window=1_000_000,
)


def _sdk_arguments(payload: dict[str, Any]) -> dict[str, Any]:
    # The Anthropic SDK no longer accepts these Python keyword arguments.
    # Keep the existing wire format for servers supporting explicit sampling.
    arguments = payload.copy()
    sampling = {key: arguments.pop(key) for key in ("temperature", "top_p", "top_k") if key in arguments}
    if sampling:
        arguments["extra_body"] = sampling
    return arguments


class AnthropicMessagesLLM(BaseLLM):
    def __init__(
        self,
        model_name: str,
        api_key: str,
        base_url: str = DEFAULT_ANTHROPIC_BASE_URL,
        *,
        capabilities: ModelCapabilities | None = None,
        **kwargs,
    ):
        super().__init__(
            model_name,
            api_key,
            base_url,
            capabilities=_DEFAULT_CAPABILITIES.merge(capabilities),
            **kwargs,
        )
        self.client = anthropic.AsyncAnthropic(
            api_key=api_key,
            base_url=_normalize_anthropic_sdk_base_url(base_url),
            http_client=self._model_http_client(anthropic.DefaultAsyncHttpxClient, anthropic=True),
            timeout=LLM_REQUEST_TIMEOUT,
            max_retries=0,
            default_headers=resolve_default_headers(self.llm_user_agent),
        )

    async def generate(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> LLMCallResult:
        request = build_anthropic_messages_request(
            model_name=self.model_name,
            default_kwargs=self.kwargs,
            messages=messages,
            tools=tools,
            call_kwargs=kwargs,
            capabilities=self.capabilities,
        )
        # Anthropic SDK may reject large non-streaming max_tokens; Austere's runtime uses streaming for agentic work.
        response = await self.client.messages.create(**_sdk_arguments(request.payload))
        return parse_anthropic_message_response(_sdk_object_to_dict(response))

    async def generate_stream(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        request = build_anthropic_messages_request(
            model_name=self.model_name,
            default_kwargs=self.kwargs,
            messages=messages,
            tools=tools,
            stream=True,
            call_kwargs=kwargs,
            capabilities=self.capabilities,
        )
        state = AnthropicStreamParseState()
        try:
            stream = await self.client.messages.create(**_sdk_arguments(request.payload))
            async for event in stream:
                raw = _sdk_object_to_dict(event)
                for chunk in parse_anthropic_stream_event(raw, state):
                    yield chunk
        except anthropic.APIStatusError as exc:
            # An in-band `error` SSE event on an established stream: the SDK
            # maps it through `_make_status_error` against the streaming
            # response, whose HTTP status is 200, so it arrives as the generic
            # APIStatusError fallback. Normalize it so the retry layer (the
            # sole owner of retry/restart/pause decisions) can classify by
            # the provider's structured error type. Real status errors
            # (non-200) are raised before iteration starts and pass through.
            if exc.status_code == 200:
                raise _stream_error_from_status(exc) from exc
            raise

        yield finish_anthropic_stream(state)

    async def close(self) -> None:
        close = getattr(self.client, "close", None) or getattr(self.client, "aclose", None)
        if close is None:
            return
        result = close()
        if inspect.isawaitable(result):
            await result


def _sdk_object_to_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    for method_name in ("to_dict", "model_dump"):
        method = getattr(value, method_name, None)
        if method is None:
            continue
        result = method()
        if isinstance(result, dict):
            return result
    return dict(value)


def _normalize_anthropic_sdk_base_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/v1"):
        return base[: -len("/v1")]
    return base


def _merge_anthropic_usage(current: dict[str, Any] | None, raw: dict[str, Any]) -> dict[str, Any]:
    return {**(current or {}), **raw}


def _int_token_count(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _coerce_llm_messages(messages: list[LLMMessage]) -> list[LLMMessage]:
    return list(messages)


def _coerce_llm_tools(tools: list[LLMToolSchema] | None) -> list[LLMToolSchema]:
    if not tools:
        return []
    return list(tools)


def _serialize_image_block(block: ImageBlock) -> dict[str, Any]:
    if block.source == "url":
        return {"type": "image", "source": {"type": "url", "url": block.uri}}
    if block.source == "base64":
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": block.mime_type,
                "data": block.data,
            },
        }
    raise ValueError(f"Anthropic image source is not supported in Phase 1: {block.source}")


def _text_from_blocks(blocks: list) -> str:
    return "\n".join(block.text for block in blocks if isinstance(block, TextBlock) and block.text)
