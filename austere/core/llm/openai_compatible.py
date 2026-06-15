from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import openai

from austere.core.llm.base import BaseLLM, LLMCallResult, StreamChunk
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.errors import LLMStreamInterrupted
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolSchema,
    serialize_llm_messages_to_openai_chat,
    serialize_llm_tools_to_openai_chat,
)

_TRANSPORT_ERROR_NAMES = frozenset(
    (
        "RemoteProtocolError",
        "ReadError",
        "ReadTimeout",
        "ConnectError",
        "ConnectTimeout",
        "PoolTimeout",
        "WriteError",
        "WriteTimeout",
        "APIConnectionError",
        "APITimeoutError",
    )
)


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
) -> dict[str, Any]:
    client_kwargs = {
        "model": model_name,
        "messages": messages,
        **default_kwargs,
        **(call_kwargs or {}),
    }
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
    )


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
        chunks.append(StreamChunk(delta_type="reasoning", text=reasoning_content, reasoning_field="reasoning_content"))
    elif reasoning:
        chunks.append(StreamChunk(delta_type="reasoning", text=reasoning, reasoning_field="reasoning"))

    reasoning_details = delta.get("reasoning_details")
    if reasoning_details:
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
    return StreamChunk(
        delta_type="done",
        finish_reason=state.finish_reason,
        reasoning_details=state.reasoning_details if state.reasoning_details else None,
        usage=state.usage,
    )


def is_stream_transport_error(exc: Exception) -> bool:
    cls = type(exc)
    root_module = cls.__module__.split(".", 1)[0]
    return cls.__name__ in _TRANSPORT_ERROR_NAMES and root_module in {"httpx", "httpcore", "openai"}


def stream_interrupted_error(exc: Exception) -> LLMStreamInterrupted:
    message = str(exc) or type(exc).__name__
    return LLMStreamInterrupted(message)


def is_model_stream_delta(chunk: StreamChunk) -> bool:
    return chunk.delta_type in {"text", "reasoning", "tool_call"}


class OpenAICompatibleLLM(BaseLLM):
    def __init__(
        self,
        model_name: str,
        api_key: str,
        base_url: str,
        *,
        capabilities: ModelCapabilities | None = None,
        **kwargs,
    ):
        super().__init__(model_name, api_key, base_url, capabilities=capabilities, **kwargs)
        self.client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url)

    async def generate(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> LLMCallResult:
        openai_messages = _openai_messages(messages)
        openai_tools = _openai_tools(tools)
        client_kwargs = build_chat_completion_kwargs(
            model_name=self.model_name,
            default_kwargs=self.kwargs,
            messages=openai_messages,
            tools=openai_tools,
            call_kwargs=kwargs,
        )
        response = await self.client.chat.completions.create(**client_kwargs)
        return parse_chat_completion_response(response.model_dump())

    async def generate_stream(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        openai_messages = _openai_messages(messages)
        openai_tools = _openai_tools(tools)
        client_kwargs = build_chat_completion_kwargs(
            model_name=self.model_name,
            default_kwargs=self.kwargs,
            messages=openai_messages,
            tools=openai_tools,
            stream=True,
            call_kwargs=kwargs,
        )
        stream = await self.client.chat.completions.create(**client_kwargs)
        state = StreamParseState(reasoning_details=[])
        yielded_model_delta = False
        try:
            async for chunk in stream:
                for parsed in parse_chat_completion_stream_chunk(chunk.model_dump(), state):
                    yielded_model_delta = yielded_model_delta or is_model_stream_delta(parsed)
                    yield parsed
        except Exception as exc:
            if yielded_model_delta and is_stream_transport_error(exc):
                raise stream_interrupted_error(exc) from exc
            raise

        yield finish_chat_completion_stream(state)


def _openai_messages(messages: list[LLMMessage] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if messages and isinstance(messages[0], dict):
        return list(messages)  # type: ignore[list-item]
    return serialize_llm_messages_to_openai_chat(messages)  # type: ignore[arg-type]


def _openai_tools(tools: list[LLMToolSchema] | list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    if tools is None:
        return None
    if tools and isinstance(tools[0], dict):
        return list(tools)  # type: ignore[list-item]
    return serialize_llm_tools_to_openai_chat(tools)  # type: ignore[arg-type]
