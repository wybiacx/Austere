from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import openai

from austere.core.llm.base import BaseLLM, LLMCallResult, StreamChunk, resolve_default_headers
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.capability_policy import (
    apply_output_token_limit,
    cap_max_output_tokens,
    require_tool_capability,
    require_vision_capability,
    should_pass_parallel_tool_calls,
    should_pass_reasoning_option,
)
from austere.core.llm.errors import LLMProviderStreamError
from austere.core.llm.messages import (
    ContentBlock,
    ImageBlock,
    LLMMessage,
    LLMToolCall,
    LLMToolSchema,
    ReasoningContent,
    TextBlock,
    content_blocks_text,
    tool_call_wire_arguments,
)
from austere.core.llm.retry import LLM_REQUEST_TIMEOUT

DEFAULT_OPENAI_RESPONSES_BASE_URL = "https://api.openai.com/v1"
RESPONSES_OUTPUT_ITEMS_METADATA_KEY = "responses_output_items"
_OUTPUT_BUDGET_KEYS = ("max_output_tokens",)
_PROMPT_CACHE_KEY_PREFIX = "ar-v1-"
_PROMPT_CACHE_KEY_DIGEST_CHARS = 48
_RESPONSES_KWARGS = frozenset(
    {
        "background",
        "include",
        "max_output_tokens",
        "max_tool_calls",
        "metadata",
        "parallel_tool_calls",
        "previous_response_id",
        "prompt",
        "prompt_cache_key",
        "prompt_cache_retention",
        "reasoning",
        "safety_identifier",
        "service_tier",
        "store",
        "stream_options",
        "temperature",
        "text",
        "tool_choice",
        "top_logprobs",
        "top_p",
        "truncation",
        "user",
    }
)


@dataclass
class OpenAIResponsesRequest:
    payload: dict[str, Any]
    ignored_kwargs: dict[str, Any] = field(default_factory=dict)


@dataclass
class OpenAIResponsesStreamParseState:
    finish_reason: str = ""
    usage: dict[str, Any] | None = None
    reasoning_details: list[dict[str, Any]] = field(default_factory=list)
    reasoning_blocks: dict[int, dict[str, Any]] = field(default_factory=dict)
    tool_blocks: dict[int, dict[str, Any]] = field(default_factory=dict)
    output_items: dict[int, dict[str, Any]] = field(default_factory=dict)


class OpenAIResponsesStreamError(LLMProviderStreamError):
    pass


def build_openai_responses_request(
    *,
    model_name: str,
    default_kwargs: dict[str, Any],
    messages: list[LLMMessage],
    tools: list[LLMToolSchema] | None = None,
    stream: bool = False,
    call_kwargs: dict[str, Any] | None = None,
    capabilities: ModelCapabilities | None = None,
    prompt_cache_run_id: str | None = None,
) -> OpenAIResponsesRequest:
    effective_capabilities = capabilities or ModelCapabilities()
    if capabilities is not None:
        require_tool_capability(tools, capabilities, messages)
        require_vision_capability(messages, capabilities)
    instructions, input_items = serialize_llm_messages_to_openai_responses(
        messages,
        include_reasoning=should_pass_reasoning_option(effective_capabilities),
    )
    payload: dict[str, Any] = {
        "model": model_name,
        "input": input_items,
    }
    if instructions:
        payload["instructions"] = instructions
    if tools:
        payload["tools"] = [serialize_tool_schema_to_openai_responses(tool) for tool in tools]
    if stream:
        payload["stream"] = True

    ignored: dict[str, Any] = {}
    merged_kwargs = apply_output_token_limit(
        {**default_kwargs, **(call_kwargs or {})},
        effective_capabilities,
        output_key="max_output_tokens",
        budget_keys=_OUTPUT_BUDGET_KEYS,
    )
    for key, value in merged_kwargs.items():
        if key == "response_format":
            translated = _translate_response_format(value)
            if translated is None:
                ignored[key] = value
            else:
                payload["text"] = translated
        elif key == "reasoning_effort":
            if capabilities is not None and not should_pass_reasoning_option(capabilities):
                ignored[key] = value
            else:
                payload["reasoning"] = {**payload.get("reasoning", {}), "effort": value}
        elif key == "reasoning":
            if capabilities is not None and not should_pass_reasoning_option(capabilities):
                ignored[key] = value
            else:
                payload["reasoning"] = {**payload.get("reasoning", {}), **value}
        elif key == "extra_body" and isinstance(value, dict):
            ignored[key] = value
        elif key == "parallel_tool_calls":
            if capabilities is not None and not should_pass_parallel_tool_calls(capabilities):
                ignored[key] = value
            else:
                payload[key] = value
        elif key == "max_output_tokens":
            payload[key] = cap_max_output_tokens(value, effective_capabilities)
        elif key in _RESPONSES_KWARGS:
            payload[key] = value
        else:
            ignored[key] = value
    if "prompt_cache_key" not in payload and prompt_cache_run_id:
        payload["prompt_cache_key"] = _stable_openai_responses_prompt_cache_key(
            run_id=prompt_cache_run_id,
            model=str(payload.get("model") or model_name),
            instructions=str(payload.get("instructions") or ""),
            tools=payload.get("tools") if isinstance(payload.get("tools"), list) else [],
        )
    return OpenAIResponsesRequest(payload=payload, ignored_kwargs=ignored)


def _stable_openai_responses_prompt_cache_key(
    *,
    run_id: str,
    model: str,
    instructions: str,
    tools: list[Any],
) -> str:
    scope = {
        "version": 1,
        "run_id": run_id,
        "model": model,
        "instructions": instructions,
        "tools": tools,
    }
    digest = hashlib.sha256(
        json.dumps(scope, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"{_PROMPT_CACHE_KEY_PREFIX}{digest[:_PROMPT_CACHE_KEY_DIGEST_CHARS]}"


def serialize_llm_messages_to_openai_responses(
    messages: list[LLMMessage],
    *,
    include_reasoning: bool = True,
) -> tuple[str, list[dict[str, Any]]]:
    instructions: list[str] = []
    input_items: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            text = content_blocks_text(message.content, include_non_text_refs=True)
            if text:
                instructions.append(text)
            continue
        if message.role == "tool":
            assert message.tool_result is not None
            blocks = message.tool_result.content
            # Image-bearing tool results use the content-parts form the API
            # accepts for function_call_output; text-only results keep the
            # plain-string flatten so existing wire shapes (and their cached
            # prefixes) stay byte-identical.
            if any(isinstance(block, ImageBlock) for block in blocks):
                output: Any = serialize_content_blocks_to_openai_responses(blocks)
            else:
                output = content_blocks_text(blocks, include_non_text_refs=True)
            input_items.append(
                {
                    "type": "function_call_output",
                    "call_id": message.tool_result.tool_call_id,
                    "output": output,
                }
            )
            continue

        if message.role == "assistant":
            input_items.extend(
                serialize_assistant_message_to_openai_responses(message, include_reasoning=include_reasoning)
            )
            continue

        content = serialize_content_blocks_to_openai_responses(message.content)
        if content:
            input_items.append({"role": message.role, "content": content})
    return "\n\n".join(instructions), input_items


def serialize_assistant_message_to_openai_responses(
    message: LLMMessage,
    *,
    include_reasoning: bool = True,
) -> list[dict[str, Any]]:
    raw_items = _responses_output_items_from_metadata(message)
    if raw_items:
        return [item for item in raw_items if include_reasoning or item.get("type") != "reasoning"]

    input_items: list[dict[str, Any]] = []
    if include_reasoning:
        input_items.extend(serialize_reasoning_to_openai_responses(message.reasoning))

    content = serialize_assistant_content_blocks_to_openai_responses(message.content)
    if content:
        input_items.append({"type": "message", "role": "assistant", "content": content})
    input_items.extend(serialize_tool_call_to_openai_responses(call) for call in message.tool_calls)
    return input_items


def _responses_output_items_from_metadata(message: LLMMessage) -> list[dict[str, Any]]:
    raw_items = message.metadata.get(RESPONSES_OUTPUT_ITEMS_METADATA_KEY)
    if not isinstance(raw_items, list):
        return []
    items: list[dict[str, Any]] = []
    for item in raw_items:
        if _is_safe_responses_output_item(item):
            items.append(_sanitize_responses_input_item(item))
    return items


def _sanitize_responses_input_item(item: dict[str, Any]) -> dict[str, Any]:
    # 响应侧专属字段不能回传进 input:status 是 response output 的状态标记,
    # 部分严格校验的兼容网关会以 "Unknown parameter" 拒绝整个请求。
    sanitized = dict(item)
    sanitized.pop("status", None)
    item_type = sanitized.get("type")
    if item_type == "message":
        sanitized.pop("id", None)
    elif item_type == "function_call":
        # Older histories may contain the SDK's Python name instead of its wire alias.
        if "async_" in sanitized:
            legacy_async = sanitized.pop("async_")
            sanitized.setdefault("async", legacy_async)
        if sanitized.get("async") is None:
            sanitized.pop("async", None)
        # input 侧 call_id 是必填字段;id-only item 的 id 值就是配对
        # function_call_output.call_id 所用的值(解析侧 call_id or id 的 fallback)。
        if not sanitized.get("call_id"):
            sanitized["call_id"] = sanitized.get("id")
        sanitized.pop("id", None)
    return sanitized


def _is_safe_responses_output_item(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    item_type = item.get("type")
    if item_type == "reasoning":
        return True
    if item_type == "function_call":
        return bool(item.get("call_id") or item.get("id")) and isinstance(item.get("arguments"), str)
    if item_type != "message":
        return False
    if item.get("role") not in {None, "assistant"}:
        return False
    content = item.get("content")
    return isinstance(content, list) and all(_is_safe_assistant_content_part(part) for part in content)


def _is_safe_assistant_content_part(part: Any) -> bool:
    if not isinstance(part, dict):
        return False
    return part.get("type") in {"output_text", "refusal"}


def serialize_reasoning_to_openai_responses(reasoning: ReasoningContent | None) -> list[dict[str, Any]]:
    if reasoning is None:
        return []
    wire_format = reasoning.metadata.get("wire_format")
    if wire_format is not None and wire_format != "openai_responses":
        return []
    blocks: list[dict[str, Any]] = []
    for detail in reasoning.details or []:
        if isinstance(detail, dict) and detail.get("type") == "reasoning":
            blocks.append(dict(detail))
    return blocks


def serialize_content_blocks_to_openai_responses(blocks: list[ContentBlock]) -> list[dict[str, Any]]:
    serialized: list[dict[str, Any]] = []
    for block in blocks:
        if isinstance(block, TextBlock):
            if block.text:
                serialized.append({"type": "input_text", "text": block.text})
        elif isinstance(block, ImageBlock):
            serialized.append(_serialize_image_block(block))
    return serialized


def serialize_assistant_content_blocks_to_openai_responses(blocks: list[ContentBlock]) -> list[dict[str, Any]]:
    serialized: list[dict[str, Any]] = []
    for block in blocks:
        if isinstance(block, TextBlock):
            if block.text:
                serialized.append({"type": "output_text", "text": block.text})
        elif isinstance(block, ImageBlock):
            ref = block.artifact_id or block.uri
            if ref:
                serialized.append({"type": "output_text", "text": ref})
    return serialized


def serialize_tool_schema_to_openai_responses(tool: LLMToolSchema) -> dict[str, Any]:
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.input_schema,
        "strict": bool(tool.raw["strict"]) if "strict" in tool.raw else False,
    }


def serialize_tool_call_to_openai_responses(call: LLMToolCall) -> dict[str, Any]:
    return {
        "type": "function_call",
        "call_id": call.id,
        "name": call.name,
        "arguments": tool_call_wire_arguments(call),
    }


def parse_openai_responses_response(raw: dict[str, Any]) -> LLMCallResult:
    message = openai_responses_response_to_llm_message(raw)
    return LLMCallResult(
        usage=normalize_openai_responses_usage(raw.get("usage")),
        message_raw=_llm_message_to_compat_raw(message),
        message=message,
    )


def openai_responses_response_to_llm_message(raw: dict[str, Any]) -> LLMMessage:
    text_parts: list[str] = []
    tool_calls: list[LLMToolCall] = []
    reasoning_details: list[dict[str, Any]] = []
    output_items: list[dict[str, Any]] = []
    for item in raw.get("output") or []:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if _is_safe_responses_output_item(item):
            output_items.append(dict(item))
        if item_type == "message":
            for part in item.get("content") or []:
                text = _response_content_part_text(part)
                if text:
                    text_parts.append(text)
        elif item_type == "function_call":
            tool_calls.append(_llm_tool_call_from_responses_function_call(item))
        elif item_type == "reasoning":
            reasoning_details.append(dict(item))

    reasoning = (
        ReasoningContent(details=reasoning_details, metadata={"wire_format": "openai_responses"})
        if reasoning_details
        else None
    )
    return LLMMessage(
        role="assistant",
        content=[TextBlock("".join(text_parts))] if text_parts else [],
        reasoning=reasoning,
        tool_calls=tool_calls,
        metadata={RESPONSES_OUTPUT_ITEMS_METADATA_KEY: output_items} if output_items else {},
    )


def _llm_tool_call_from_responses_function_call(item: dict[str, Any]) -> LLMToolCall:
    arguments_raw = str(item.get("arguments") or "{}")
    try:
        arguments = json.loads(arguments_raw)
    except json.JSONDecodeError:
        arguments = {"_raw": arguments_raw}
    if not isinstance(arguments, dict):
        arguments = {"value": arguments}
    call_id = str(item.get("call_id") or item.get("id") or "")
    return LLMToolCall(
        id=call_id,
        name=str(item.get("name") or ""),
        arguments=arguments,
        wire_arguments=arguments_raw,
        raw=dict(item),
    )


def _response_content_part_text(part: Any) -> str:
    if not isinstance(part, dict):
        return ""
    part_type = part.get("type")
    if part_type == "output_text":
        return str(part.get("text") or "")
    if part_type == "refusal":
        return str(part.get("refusal") or part.get("text") or "")
    return ""


def parse_openai_responses_stream_event(
    raw: dict[str, Any],
    state: OpenAIResponsesStreamParseState,
) -> list[StreamChunk]:
    event_type = raw.get("type")
    chunks: list[StreamChunk] = []
    if event_type in {"response.output_text.delta", "response.refusal.delta"}:
        part_type = "refusal" if event_type == "response.refusal.delta" else "output_text"
        delta = str(raw.get("delta") or "")
        _append_stream_message_content_delta(raw, state, part_type=part_type, delta=delta)
        chunks.append(StreamChunk(delta_type="text", text=delta))
    elif event_type in {"response.reasoning_text.delta", "response.reasoning_summary_text.delta"}:
        chunks.append(
            StreamChunk(
                delta_type="reasoning",
                text=str(raw.get("delta") or ""),
                reasoning_metadata={"wire_format": "openai_responses"},
            )
        )
    elif event_type in {"response.reasoning_text.done", "response.reasoning_summary_text.done"}:
        text = raw.get("text") or raw.get("summary_text")
        detail = {"type": event_type.removeprefix("response.")}
        if text:
            detail["text"] = text
        state.reasoning_details.append(detail)
    elif event_type == "response.output_item.added":
        output_index = int(raw.get("output_index") or 0)
        item = raw.get("item") if isinstance(raw.get("item"), dict) else {}
        if item:
            state.output_items[output_index] = dict(item)
        if item.get("type") == "function_call":
            call_id = str(item.get("call_id") or item.get("id") or "")
            name = str(item.get("name") or "")
            state.tool_blocks[output_index] = {
                "id": call_id,
                "name": name,
                "arguments": str(item.get("arguments") or ""),
                "yielded_args": False,
            }
            chunks.append(StreamChunk(delta_type="tool_call", tool_index=output_index, tool_id=call_id, tool_name=name))
        elif item.get("type") == "reasoning":
            state.reasoning_blocks[output_index] = dict(item)
    elif event_type == "response.output_item.done":
        output_index = int(raw.get("output_index") or 0)
        item = raw.get("item") if isinstance(raw.get("item"), dict) else {}
        if _is_safe_responses_output_item(item):
            state.output_items[output_index] = dict(item)
        if item.get("type") == "reasoning":
            state.reasoning_details.append(dict(item))
            state.reasoning_blocks.pop(output_index, None)
        elif not item and output_index in state.reasoning_blocks:
            item = dict(state.reasoning_blocks.pop(output_index))
            state.reasoning_details.append(item)
            if _is_safe_responses_output_item(item):
                state.output_items[output_index] = item
    elif event_type == "response.function_call_arguments.delta":
        output_index = int(raw.get("output_index") or 0)
        block = state.tool_blocks.setdefault(
            output_index,
            {"id": "", "name": "", "arguments": "", "yielded_args": False},
        )
        delta = str(raw.get("delta") or "")
        block["arguments"] = str(block.get("arguments") or "") + delta
        block["yielded_args"] = True
        _update_stream_function_call_item(raw, state, arguments=str(block["arguments"]))
        chunks.append(StreamChunk(delta_type="tool_call", tool_index=output_index, tool_args=delta))
    elif event_type == "response.function_call_arguments.done":
        output_index = int(raw.get("output_index") or 0)
        block = state.tool_blocks.setdefault(
            output_index,
            {"id": "", "name": "", "arguments": "", "yielded_args": False},
        )
        arguments = str(raw.get("arguments") or "")
        if arguments:
            block["arguments"] = arguments
        _update_stream_function_call_item(raw, state, arguments=str(block.get("arguments") or ""))
        if arguments and not block.get("yielded_args"):
            chunks.append(StreamChunk(delta_type="tool_call", tool_index=output_index, tool_args=arguments))
    elif event_type in {"response.completed", "response.incomplete"}:
        response = raw.get("response") if isinstance(raw.get("response"), dict) else {}
        state.finish_reason = str(response.get("status") or event_type.removeprefix("response."))
        if isinstance(response.get("usage"), dict):
            state.usage = normalize_openai_responses_usage(response["usage"])
    elif event_type in {"response.failed", "error"}:
        raise OpenAIResponsesStreamError(
            _openai_responses_stream_error_message(raw),
            error_code=_openai_responses_stream_error_code(raw),
        )
    return chunks


def _append_stream_message_content_delta(
    raw: dict[str, Any],
    state: OpenAIResponsesStreamParseState,
    *,
    part_type: str,
    delta: str,
) -> None:
    output_index = _stream_output_index(raw)
    content_index = _stream_content_index(raw)
    item = state.output_items.setdefault(output_index, {"type": "message", "role": "assistant", "content": []})
    if item.get("type") != "message":
        return
    item["role"] = item.get("role") or "assistant"
    content = item.setdefault("content", [])
    if not isinstance(content, list):
        content = []
        item["content"] = content
    while len(content) <= content_index:
        content.append(_empty_stream_content_part(part_type))
    part = content[content_index]
    if not isinstance(part, dict) or part.get("type") not in {"output_text", "refusal"}:
        part = _empty_stream_content_part(part_type)
        content[content_index] = part
    if part_type == "refusal":
        part["type"] = "refusal"
        part["refusal"] = str(part.get("refusal") or "") + delta
    else:
        part["type"] = "output_text"
        part["text"] = str(part.get("text") or "") + delta


def _empty_stream_content_part(part_type: str) -> dict[str, Any]:
    if part_type == "refusal":
        return {"type": "refusal", "refusal": ""}
    return {"type": "output_text", "text": ""}


def _update_stream_function_call_item(
    raw: dict[str, Any],
    state: OpenAIResponsesStreamParseState,
    *,
    arguments: str,
) -> None:
    output_index = _stream_output_index(raw)
    block = state.tool_blocks.setdefault(
        output_index,
        {"id": "", "name": "", "arguments": "", "yielded_args": False},
    )
    item = state.output_items.setdefault(
        output_index,
        {
            "type": "function_call",
            "call_id": str(block.get("id") or ""),
            "name": str(block.get("name") or ""),
            "arguments": "",
        },
    )
    if item.get("type") != "function_call":
        return
    if block.get("id") and not item.get("call_id"):
        item["call_id"] = str(block["id"])
    if block.get("name") and not item.get("name"):
        item["name"] = str(block["name"])
    item["arguments"] = arguments


def _openai_responses_stream_message(state: OpenAIResponsesStreamParseState) -> LLMMessage | None:
    output_items = _safe_stream_output_items(state)
    if not output_items:
        return None
    text_parts: list[str] = []
    tool_calls: list[LLMToolCall] = []
    for item in output_items:
        item_type = item.get("type")
        if item_type == "message":
            for part in item.get("content") or []:
                text = _response_content_part_text(part)
                if text:
                    text_parts.append(text)
        elif item_type == "function_call":
            tool_calls.append(_llm_tool_call_from_responses_function_call(item))
    reasoning_details = state.reasoning_details if state.reasoning_details else None
    reasoning = (
        ReasoningContent(details=reasoning_details, metadata={"wire_format": "openai_responses"})
        if reasoning_details
        else None
    )
    return LLMMessage(
        role="assistant",
        content=[TextBlock("".join(text_parts))] if text_parts else [],
        reasoning=reasoning,
        tool_calls=tool_calls,
        metadata={RESPONSES_OUTPUT_ITEMS_METADATA_KEY: output_items},
    )


def _safe_stream_output_items(state: OpenAIResponsesStreamParseState) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for output_index in sorted(state.output_items):
        item = state.output_items[output_index]
        if _is_safe_responses_output_item(item):
            items.append(dict(item))
    return items


def _stream_output_index(raw: dict[str, Any]) -> int:
    try:
        return int(raw.get("output_index") or 0)
    except (TypeError, ValueError):
        return 0


def _stream_content_index(raw: dict[str, Any]) -> int:
    try:
        return int(raw.get("content_index") or 0)
    except (TypeError, ValueError):
        return 0


def _openai_responses_stream_error_message(raw: dict[str, Any]) -> str:
    error = raw.get("error") if isinstance(raw.get("error"), dict) else {}
    response = raw.get("response") if isinstance(raw.get("response"), dict) else {}
    response_error = response.get("error") if isinstance(response.get("error"), dict) else {}
    return str(
        error.get("message")
        or error.get("code")
        or response_error.get("message")
        or response_error.get("code")
        or raw.get("message")
        or raw.get("code")
        or "OpenAI Responses stream error"
    )


def _openai_responses_stream_error_code(raw: dict[str, Any]) -> str:
    error = raw.get("error") if isinstance(raw.get("error"), dict) else {}
    response = raw.get("response") if isinstance(raw.get("response"), dict) else {}
    response_error = response.get("error") if isinstance(response.get("error"), dict) else {}
    return str(error.get("code") or response_error.get("code") or raw.get("code") or "")


def finish_openai_responses_stream(state: OpenAIResponsesStreamParseState) -> StreamChunk:
    reasoning_details = state.reasoning_details if state.reasoning_details else None
    return StreamChunk(
        delta_type="done",
        finish_reason=state.finish_reason,
        reasoning_details=reasoning_details,
        reasoning_metadata={"wire_format": "openai_responses"} if reasoning_details else {},
        usage=state.usage,
        message=_openai_responses_stream_message(state),
    )


def normalize_openai_responses_usage(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    if "prompt_tokens" in raw or "completion_tokens" in raw:
        return dict(raw)
    input_tokens = _int_token_count(raw.get("input_tokens"))
    output_tokens = _int_token_count(raw.get("output_tokens"))
    total_tokens = _int_token_count(raw.get("total_tokens")) or input_tokens + output_tokens
    usage = {
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": total_tokens,
    }
    input_details = raw.get("input_tokens_details")
    if isinstance(input_details, dict) and "cached_tokens" in input_details:
        cached_tokens = _int_token_count(input_details.get("cached_tokens"))
        usage["cache_hit_tokens"] = cached_tokens
        usage["cache_miss_tokens"] = max(input_tokens - cached_tokens, 0)
    return usage


_DEFAULT_CAPABILITIES = ModelCapabilities(
    tool_calling=True,
    json_mode=True,
    structured_output=True,
    reasoning=True,
    vision=True,
    stream_usage=True,
    parallel_tool_calls=True,
    context_window=200_000,
)


class OpenAIResponsesLLM(BaseLLM):
    _output_budget_keys = _OUTPUT_BUDGET_KEYS

    def __init__(
        self,
        model_name: str,
        api_key: str,
        base_url: str = DEFAULT_OPENAI_RESPONSES_BASE_URL,
        *,
        capabilities: ModelCapabilities | None = None,
        current_run_id: Callable[[], str] | None = None,
        **kwargs,
    ):
        self.current_run_id = current_run_id
        super().__init__(
            model_name,
            api_key,
            base_url,
            capabilities=_DEFAULT_CAPABILITIES.merge(capabilities),
            **kwargs,
        )
        self.client = openai.AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=LLM_REQUEST_TIMEOUT,
            max_retries=0,
            default_headers=resolve_default_headers(self.llm_user_agent),
        )

    async def close(self) -> None:
        await self.client.close()

    async def generate(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> LLMCallResult:
        request = build_openai_responses_request(
            model_name=self.model_name,
            default_kwargs=self.kwargs,
            messages=messages,
            tools=tools,
            call_kwargs=kwargs,
            capabilities=self.capabilities,
            prompt_cache_run_id=self._prompt_cache_run_id(),
        )
        response = await self.client.responses.create(**request.payload)
        return parse_openai_responses_response(response.model_dump(by_alias=True))

    async def generate_stream(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        request = build_openai_responses_request(
            model_name=self.model_name,
            default_kwargs=self.kwargs,
            messages=messages,
            tools=tools,
            stream=True,
            call_kwargs=kwargs,
            capabilities=self.capabilities,
            prompt_cache_run_id=self._prompt_cache_run_id(),
        )
        stream = await self.client.responses.create(**request.payload)
        state = OpenAIResponsesStreamParseState()
        try:
            async for event in stream:
                raw = event.model_dump(by_alias=True) if hasattr(event, "model_dump") else dict(event)
                for chunk in parse_openai_responses_stream_event(raw, state):
                    yield chunk
        except openai.APIError as exc:
            # The SDK pre-empts gateway-style top-level `{"error": ...}` SSE
            # payloads on an established (HTTP 200) stream and raises the bare
            # APIError class; native `error` / `response.failed` events reach
            # the parser above instead. Exact-type check on purpose: subclasses
            # (APIStatusError/APIConnectionError) keep their status/transport
            # classification in the retry layer, which owns all
            # retry/restart/pause decisions.
            if type(exc) is openai.APIError:
                raise OpenAIResponsesStreamError(
                    str(exc),
                    error_type=str(exc.type or ""),
                    error_code=str(exc.code or ""),
                ) from exc
            raise

        yield finish_openai_responses_stream(state)

    def _prompt_cache_run_id(self) -> str | None:
        if self.current_run_id is None:
            return None
        run_id = self.current_run_id()
        return str(run_id) if run_id else None


def _serialize_image_block(block: ImageBlock) -> dict[str, Any]:
    if block.source == "url":
        return {"type": "input_image", "image_url": block.uri, "detail": "auto"}
    if block.source == "base64":
        return {"type": "input_image", "image_url": f"data:{block.mime_type};base64,{block.data}", "detail": "auto"}
    ref = block.artifact_id or block.uri
    return {"type": "input_image", "file_id": ref, "detail": "auto"}


def _translate_response_format(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    if value.get("type") == "json_object":
        return {"format": {"type": "json_object"}}
    if value.get("type") == "json_schema":
        schema = value.get("json_schema")
        if isinstance(schema, dict):
            return {"format": _responses_json_schema_format(schema)}
        return {"format": _responses_json_schema_format(value)}
    return None


def _responses_json_schema_format(schema: dict[str, Any]) -> dict[str, Any]:
    if schema.get("type") == "json_schema" and "schema" in schema:
        return dict(schema)
    name = schema.get("name") or "structured_output"
    raw_schema = schema.get("schema") or schema.get("parameters") or {}
    result: dict[str, Any] = {
        "type": "json_schema",
        "name": str(name),
        "schema": raw_schema,
    }
    if "description" in schema:
        result["description"] = schema["description"]
    if "strict" in schema:
        result["strict"] = bool(schema["strict"])
    return result


def _llm_message_to_compat_raw(message: LLMMessage) -> dict[str, Any]:
    content = content_blocks_text(message.content, include_non_text_refs=True) or None
    raw: dict[str, Any] = {"role": "assistant", "content": content}
    if message.tool_calls:
        raw["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": tool_call_wire_arguments(call),
                },
            }
            for call in message.tool_calls
        ]
    return raw


def _int_token_count(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
