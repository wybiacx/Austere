import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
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
    LLMToolResult,
    LLMToolSchema,
    ReasoningContent,
    TextBlock,
    serialize_llm_messages_to_openai_chat,
    serialize_llm_tools_to_openai_chat,
)
from austere.core.llm.reasoning_details import normalize_chat_reasoning_details
from austere.core.llm.retry import LLM_REQUEST_TIMEOUT

_OUTPUT_BUDGET_KEYS = ("extra_body", "max_tokens", "max_completion_tokens")


@dataclass
class StreamParseState:
    reasoning_details: list[Any]
    finish_reason: str = ""
    usage: dict[str, Any] | None = None


def build_chat_completion_kwargs(
    *,
    model_name: str,
    default_kwargs: dict[str, Any],
    messages: list[dict],
    tools: list[dict] | None = None,
    stream: bool = False,
    call_kwargs: dict[str, Any] | None = None,
    capabilities: ModelCapabilities | None = None,
) -> dict[str, Any]:
    default_kwargs, call_kwargs = _filter_chat_completion_options(
        default_kwargs,
        call_kwargs or {},
        capabilities,
    )
    client_kwargs = {
        "model": model_name,
        "messages": messages,
        **default_kwargs,
        **call_kwargs,
    }
    extra = client_kwargs.get("extra_body")
    uses_completion_tokens = "max_completion_tokens" in client_kwargs or (
        isinstance(extra, dict) and "max_completion_tokens" in extra
    )
    client_kwargs = apply_output_token_limit(
        client_kwargs,
        capabilities or ModelCapabilities(),
        output_key="max_completion_tokens" if uses_completion_tokens else "max_tokens",
        budget_keys=_OUTPUT_BUDGET_KEYS,
    )
    if stream:
        client_kwargs["stream"] = True
        client_kwargs.setdefault("stream_options", {"include_usage": True})
    if tools is not None:
        client_kwargs["tools"] = tools
    return client_kwargs


def parse_chat_completion_response(raw: dict[str, Any]) -> LLMCallResult:
    choices = raw.get("choices") or []
    message = {}
    if choices:
        message = dict(choices[0].get("message") or {})
    return LLMCallResult(
        usage=dict(raw.get("usage") or {}),
        message_raw=message,
        message=_parse_chat_completion_message(message) if message else None,
    )


def _parse_chat_completion_message(message: dict[str, Any]) -> LLMMessage:
    role = str(message.get("role") or "")
    if role not in {"system", "user", "assistant", "tool"}:
        raise ValueError(f"unsupported Chat Completions message role: {role!r}")

    content = _parse_chat_content(message.get("content"))
    reasoning = _parse_chat_reasoning(message)
    tool_calls = _parse_chat_tool_calls(message.get("tool_calls")) if role == "assistant" else []
    metadata = _provider_metadata(
        message,
        exclude={
            "role",
            "content",
            "tool_calls",
            "tool_call_id",
            "reasoning",
            "reasoning_content",
            "reasoning_details",
        },
    )
    if role == "tool":
        tool_result = LLMToolResult(
            tool_call_id=str(message.get("tool_call_id") or ""),
            content=content,
            metadata=metadata,
        )
        return LLMMessage(role="tool", content=content, reasoning=reasoning, tool_result=tool_result, metadata=metadata)
    return LLMMessage(
        role=role,  # type: ignore[arg-type]
        content=content,
        reasoning=reasoning,
        tool_calls=tool_calls,
        metadata=metadata,
    )


def _parse_chat_content(content: Any) -> list[ContentBlock]:
    if content is None:
        return []
    if isinstance(content, str):
        return [TextBlock(content)] if content else []
    if not isinstance(content, list):
        return [TextBlock(str(content))]

    blocks: list[ContentBlock] = []
    for block in content:
        if isinstance(block, str):
            if block:
                blocks.append(TextBlock(block))
            continue
        if not isinstance(block, dict):
            blocks.append(TextBlock(str(block)))
            continue
        block_type = block.get("type")
        if block_type == "text":
            text = str(block.get("text") or "")
            if text:
                blocks.append(TextBlock(text))
        elif block_type == "image_url":
            image_url = block.get("image_url")
            url = image_url.get("url") if isinstance(image_url, dict) else image_url
            if url:
                blocks.append(ImageBlock(source="url", uri=str(url)))
        elif block_type == "image":
            source = block.get("source")
            if isinstance(source, dict):
                source_type = str(source.get("type") or "")
                if source_type == "base64":
                    blocks.append(
                        ImageBlock(
                            source="base64",
                            data=str(source.get("data") or ""),
                            mime_type=str(source.get("media_type") or source.get("mime_type") or ""),
                        )
                    )
                elif source_type == "url":
                    blocks.append(ImageBlock(source="url", uri=str(source.get("url") or "")))
        elif block.get("text"):
            blocks.append(TextBlock(str(block["text"])))
    return blocks


def _parse_chat_reasoning(message: dict[str, Any]) -> ReasoningContent | None:
    text = message.get("reasoning")
    metadata: dict[str, Any] = {}
    if text is None and message.get("reasoning_content") is not None:
        text = message.get("reasoning_content")
        metadata = _chat_reasoning_metadata("reasoning_content")
    elif text is not None:
        metadata = _chat_reasoning_metadata("reasoning")

    details = message.get("reasoning_details")
    if text is None and not details:
        return None
    return ReasoningContent(
        text=str(text or ""),
        details=list(details) if isinstance(details, list) else None,
        metadata=metadata,
    )


def _parse_chat_tool_calls(raw_tool_calls: Any) -> list[LLMToolCall]:
    if not isinstance(raw_tool_calls, list):
        return []
    calls: list[LLMToolCall] = []
    for raw in raw_tool_calls:
        if not isinstance(raw, dict):
            continue
        function = raw.get("function") if isinstance(raw.get("function"), dict) else {}
        raw_arguments = str(function.get("arguments") or "")
        try:
            arguments = json.loads(raw_arguments or "{}")
        except json.JSONDecodeError:
            arguments = {"_raw": raw_arguments}
        if not isinstance(arguments, dict):
            arguments = {"value": arguments}
        calls.append(
            LLMToolCall(
                id=str(raw.get("id") or ""),
                name=str(function.get("name") or raw.get("name") or ""),
                arguments=arguments,
                wire_arguments=raw_arguments,
                raw=dict(raw),
            )
        )
    return calls


def _provider_metadata(message: dict[str, Any], *, exclude: set[str]) -> dict[str, Any]:
    return {key: value for key, value in message.items() if key not in exclude}


def _chat_reasoning_metadata(wire_reasoning_field: str) -> dict[str, Any]:
    return {
        "wire_format": "chat_completions",
        "wire_reasoning_field": wire_reasoning_field,
    }


def parse_chat_completion_stream_chunk(
    raw: dict[str, Any],
    state: StreamParseState,
) -> list[StreamChunk]:
    chunks: list[StreamChunk] = []
    if raw.get("usage"):
        state.usage = dict(raw["usage"])

    choices = raw.get("choices") or []
    if not choices:
        return chunks

    choice = choices[0]
    delta = choice.get("delta") or {}
    finish_reason = choice.get("finish_reason")

    reasoning_content = delta.get("reasoning_content")
    reasoning = delta.get("reasoning")
    if reasoning_content:
        chunks.append(
            StreamChunk(
                delta_type="reasoning",
                text=reasoning_content,
                reasoning_metadata=_chat_reasoning_metadata("reasoning_content"),
            )
        )
    elif reasoning:
        chunks.append(
            StreamChunk(
                delta_type="reasoning",
                text=reasoning,
                reasoning_metadata=_chat_reasoning_metadata("reasoning"),
            )
        )

    reasoning_details = delta.get("reasoning_details")
    if isinstance(reasoning_details, list):
        state.reasoning_details.extend(reasoning_details)

    content = delta.get("content")
    if content:
        chunks.append(StreamChunk(delta_type="text", text=content))

    for tool_call in delta.get("tool_calls") or []:
        function = tool_call.get("function") or {}
        chunks.append(
            StreamChunk(
                delta_type="tool_call",
                tool_index=int(tool_call.get("index") or 0),
                tool_id=str(tool_call.get("id") or ""),
                tool_name=str(function.get("name") or ""),
                tool_args=str(function.get("arguments") or ""),
            )
        )

    if finish_reason is not None:
        state.finish_reason = str(finish_reason)
    return chunks


def finish_chat_completion_stream(state: StreamParseState) -> StreamChunk:
    reasoning_details = normalize_chat_reasoning_details(state.reasoning_details) or None
    return StreamChunk(
        delta_type="done",
        finish_reason=state.finish_reason,
        reasoning_details=reasoning_details,
        reasoning_metadata={"wire_format": "chat_completions"} if reasoning_details else {},
        usage=state.usage,
    )


_DEFAULT_CAPABILITIES = ModelCapabilities(
    tool_calling=True,
    json_mode=True,
    stream_usage=True,
    parallel_tool_calls=True,
)


class ChatCompletionsCompatibleLLM(BaseLLM):
    _output_budget_keys = _OUTPUT_BUDGET_KEYS

    def __init__(
        self,
        model_name: str,
        api_key: str,
        base_url: str,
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
        openai_messages = _openai_messages(
            messages,
            include_reasoning=should_pass_reasoning_option(self.capabilities),
        )
        openai_tools = _openai_tools(tools)
        require_tool_capability(tools, self.capabilities, messages)
        require_vision_capability(messages, self.capabilities)
        client_kwargs = build_chat_completion_kwargs(
            model_name=self.model_name,
            default_kwargs=self.kwargs,
            messages=openai_messages,
            tools=openai_tools,
            call_kwargs=kwargs,
            capabilities=self.capabilities,
        )
        response = await self.client.chat.completions.create(**client_kwargs)
        return parse_chat_completion_response(response.model_dump())

    async def generate_stream(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        openai_messages = _openai_messages(
            messages,
            include_reasoning=should_pass_reasoning_option(self.capabilities),
        )
        openai_tools = _openai_tools(tools)
        require_tool_capability(tools, self.capabilities, messages)
        require_vision_capability(messages, self.capabilities)
        client_kwargs = build_chat_completion_kwargs(
            model_name=self.model_name,
            default_kwargs=self.kwargs,
            messages=openai_messages,
            tools=openai_tools,
            stream=True,
            call_kwargs=kwargs,
            capabilities=self.capabilities,
        )
        stream = await self.client.chat.completions.create(**client_kwargs)
        state = StreamParseState(reasoning_details=[])
        try:
            async for chunk in stream:
                for parsed in parse_chat_completion_stream_chunk(chunk.model_dump(), state):
                    yield parsed
        except openai.APIError as exc:
            # Exact-type check on purpose: the SDK raises the bare class only
            # for an in-band error payload on an established (HTTP 200)
            # stream. Subclasses (APIStatusError/APIConnectionError) keep
            # their status/transport classification in the retry layer, which
            # owns all retry/restart/pause decisions.
            if type(exc) is openai.APIError:
                raise LLMProviderStreamError(
                    str(exc),
                    error_type=str(exc.type or ""),
                    error_code=str(exc.code or ""),
                ) from exc
            raise

        yield finish_chat_completion_stream(state)


def _openai_messages(
    messages: list[LLMMessage],
    *,
    include_reasoning: bool = True,
) -> list[dict[str, Any]]:
    serialized = serialize_llm_messages_to_openai_chat(messages, include_reasoning=include_reasoning)
    if not include_reasoning:
        return [_strip_openai_reasoning_fields(message) for message in serialized]
    return serialized


def _strip_openai_reasoning_fields(message: dict[str, Any]) -> dict[str, Any]:
    stripped = dict(message)
    stripped.pop("reasoning", None)
    stripped.pop("reasoning_content", None)
    stripped.pop("reasoning_details", None)
    return stripped


def _openai_tools(tools: list[LLMToolSchema] | None) -> list[dict[str, Any]] | None:
    if tools is None:
        return None
    return serialize_llm_tools_to_openai_chat(tools)


def _filter_chat_completion_options(
    default_kwargs: dict[str, Any],
    call_kwargs: dict[str, Any],
    capabilities: ModelCapabilities | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if capabilities is None:
        return default_kwargs, call_kwargs
    merged = {**default_kwargs, **call_kwargs}
    filtered: dict[str, Any] = {}
    for key, value in merged.items():
        if key == "reasoning_effort" and not should_pass_reasoning_option(capabilities):
            continue
        if key == "extra_body":
            value = _filter_extra_body_options(value, capabilities)
            if value is None:
                continue
        if key == "parallel_tool_calls" and not should_pass_parallel_tool_calls(capabilities):
            continue
        if key in {"max_tokens", "max_completion_tokens"}:
            value = cap_max_output_tokens(value, capabilities)
        filtered[key] = value
    return filtered, {}


def _filter_extra_body_options(value: Any, capabilities: ModelCapabilities) -> Any:
    if should_pass_reasoning_option(capabilities) or not isinstance(value, dict):
        return value
    filtered = dict(value)
    filtered.pop("reasoning", None)
    filtered.pop("thinking", None)
    return filtered or None
