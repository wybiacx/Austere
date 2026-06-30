from __future__ import annotations

import hashlib
import json
import os
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from austere.core.llm.base import BaseLLM, LLMCallResult, StreamChunk
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.capability_policy import (
    require_tool_capability,
    require_vision_capability,
    should_pass_reasoning_option,
)
from austere.core.llm.chat_completions_compatible import (
    ChatCompletionsCompatibleLLM,
    StreamParseState,
    _openai_messages,
    _openai_tools,
    build_chat_completion_kwargs,
    finish_chat_completion_stream,
    is_model_stream_delta,
    is_stream_transport_error,
    parse_chat_completion_response,
    parse_chat_completion_stream_chunk,
    stream_interrupted_error,
)
from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolSchema

SCHEMA_VERSION = 1
_CONTROL_KEYS = frozenset(
    {"provider", "model_name", "api_key", "base_url", "openrouter_session", "current_run_id"}
)


@dataclass(frozen=True)
class LLMRecordingConfig:
    mode: str = "off"
    fixture_name: str = ""
    fixture_dir: str | Path = Path("tests/fixtures/llm")
    overwrite: bool = False
    strict: bool = True

    @property
    def enabled(self) -> bool:
        return self.mode in {"record", "replay"}

    @property
    def path(self) -> Path:
        return Path(self.fixture_dir) / f"{self.fixture_name}.json"


@dataclass(frozen=True)
class _PreparedChatCompletionRecordingRequest:
    client_kwargs: dict[str, Any]
    request: dict[str, Any]


class ChatCompletionsRecordingLLM(BaseLLM):
    def __init__(
        self,
        *,
        provider: str,
        model_name: str,
        config: LLMRecordingConfig,
        wrapped: ChatCompletionsCompatibleLLM | None = None,
        capabilities: ModelCapabilities | None = None,
        default_kwargs: dict[str, Any] | None = None,
    ):
        super().__init__(
            model_name=model_name,
            api_key="replay-not-needed",
            base_url="",
            capabilities=capabilities or (wrapped.capabilities if wrapped is not None else None),
            **(default_kwargs or {}),
        )
        if config.mode not in {"record", "replay"}:
            raise ValueError(f"unsupported LLM recording mode: {config.mode}")
        if config.mode == "record" and wrapped is None:
            raise ValueError("record mode requires a wrapped Chat Completions LLM")
        if not config.fixture_name:
            raise ValueError("LLM recording fixture name is required")

        self.provider = provider.lower()
        self.config = config
        self.wrapped = wrapped
        self._entries: list[dict[str, Any]] = []
        self._cursor = 0
        self._load_or_prepare_fixture()

    async def generate(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> LLMCallResult:
        prepared = _prepare_chat_completion_recording_request(
            provider=self.provider,
            model=self.model_name,
            method="generate",
            model_name=self.wrapped.model_name if self.wrapped is not None else self.model_name,
            messages=messages,
            tools=tools,
            default_kwargs=self.wrapped.kwargs if self.wrapped is not None else self.kwargs,
            call_kwargs=_prepare_wrapped_call_kwargs(self.wrapped, kwargs),
            capabilities=self.capabilities,
        )
        if self.config.mode == "replay":
            entry = self._next_replay_entry(prepared.request)
            return parse_chat_completion_response(dict(entry.get("raw_response") or {}))

        assert self.wrapped is not None
        response = await self.wrapped.client.chat.completions.create(**prepared.client_kwargs)
        raw = response.model_dump()
        self._append_record_entry({**prepared.request, "raw_response": raw})
        return parse_chat_completion_response(raw)

    async def generate_stream(
        self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        prepared = _prepare_chat_completion_recording_request(
            provider=self.provider,
            model=self.model_name,
            method="generate_stream",
            model_name=self.wrapped.model_name if self.wrapped is not None else self.model_name,
            messages=messages,
            tools=tools,
            default_kwargs=self.wrapped.kwargs if self.wrapped is not None else self.kwargs,
            call_kwargs=_prepare_wrapped_call_kwargs(self.wrapped, kwargs),
            capabilities=self.capabilities,
            stream=True,
        )
        if self.config.mode == "replay":
            entry = self._next_replay_entry(prepared.request)
            state = StreamParseState(reasoning_details=[])
            for raw in entry.get("raw_stream_chunks") or []:
                for chunk in parse_chat_completion_stream_chunk(dict(raw), state):
                    yield chunk
            yield finish_chat_completion_stream(state)
            return

        assert self.wrapped is not None
        stream = await self.wrapped.client.chat.completions.create(**prepared.client_kwargs)
        raw_chunks: list[dict[str, Any]] = []
        parsed_chunks: list[dict[str, Any]] = []
        state = StreamParseState(reasoning_details=[])
        yielded_model_delta = False
        try:
            async for sdk_chunk in stream:
                raw = sdk_chunk.model_dump()
                raw_chunks.append(raw)
                for chunk in parse_chat_completion_stream_chunk(raw, state):
                    parsed_chunks.append(stream_chunk_fixture_dict(chunk))
                    yielded_model_delta = yielded_model_delta or is_model_stream_delta(chunk)
                    yield chunk
        except Exception as exc:
            if yielded_model_delta and is_stream_transport_error(exc):
                raise stream_interrupted_error(exc) from exc
            raise
        done = finish_chat_completion_stream(state)
        parsed_chunks.append(stream_chunk_fixture_dict(done))
        self._append_record_entry(
            {
                **prepared.request,
                "raw_stream_chunks": raw_chunks,
                "expected_parsed_chunks": parsed_chunks,
            }
        )
        yield done

    def assert_replay_complete(self) -> None:
        if self.config.mode == "replay" and self.config.strict and self._cursor != len(self._entries):
            remaining = len(self._entries) - self._cursor
            raise RuntimeError(f"LLM replay fixture has {remaining} unused entr{'y' if remaining == 1 else 'ies'}")

    def _load_or_prepare_fixture(self) -> None:
        path = self.config.path
        if self.config.mode == "record":
            if path.exists() and not self.config.overwrite:
                raise RuntimeError(f"LLM recording fixture already exists: {path}")
            self._entries = []
            if self.config.overwrite:
                self._write_current_entries()
            return

        data = _read_fixture(path)
        self._entries = list(data.get("entries") or [])

    def _next_replay_entry(self, request: dict[str, Any]) -> dict[str, Any]:
        if self._cursor >= len(self._entries):
            raise RuntimeError(_mismatch_message("LLM replay fixture is exhausted", request))
        entry = self._entries[self._cursor]
        self._cursor += 1
        if not self.config.strict:
            return entry

        mismatches = [
            key
            for key in ("provider", "model", "method", "request_hash")
            if str(entry.get(key) or "") != str(request.get(key) or "")
        ]
        if mismatches:
            raise RuntimeError(_mismatch_message(f"LLM replay entry mismatch: {', '.join(mismatches)}", request, entry))
        return entry

    def _append_record_entry(self, entry: dict[str, Any]) -> None:
        self._entries.append(entry)
        self._write_current_entries()

    def _write_current_entries(self) -> None:
        _write_fixture(
            self.config.path,
            {
                "schema_version": SCHEMA_VERSION,
                "fixture": self.config.fixture_name,
                "entries": self._entries,
            },
        )


def stream_chunk_fixture_dict(chunk: StreamChunk) -> dict[str, Any]:
    data = asdict(chunk)
    if data.get("message") is None:
        data.pop("message", None)
    return data


def default_llm_kwargs(llm_config: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in llm_config.items() if key not in _CONTROL_KEYS}


def _prepare_wrapped_call_kwargs(wrapped: BaseLLM | None, kwargs: dict[str, Any]) -> dict[str, Any]:
    prepare = getattr(wrapped, "_prepare_call_kwargs", None)
    if prepare is None:
        return kwargs
    return prepare(kwargs)


def _prepare_chat_completion_recording_request(
    *,
    provider: str,
    model: str,
    method: str,
    model_name: str,
    messages: list[LLMMessage],
    tools: list[LLMToolSchema] | None,
    default_kwargs: dict[str, Any],
    call_kwargs: dict[str, Any],
    capabilities: ModelCapabilities,
    stream: bool = False,
) -> _PreparedChatCompletionRecordingRequest:
    require_tool_capability(tools, capabilities, messages)
    require_vision_capability(messages, capabilities)
    if _messages_contain_images(messages):
        raise RuntimeError("LLM record/replay does not support image attachments")
    openai_messages = _openai_messages(
        messages,
        include_reasoning=should_pass_reasoning_option(capabilities),
    )
    openai_tools = _openai_tools(tools)
    client_kwargs = build_chat_completion_kwargs(
        model_name=model_name,
        default_kwargs=default_kwargs,
        messages=openai_messages,
        tools=openai_tools,
        stream=stream,
        call_kwargs=call_kwargs,
        capabilities=capabilities,
    )
    request = _request_metadata(
        provider=provider,
        model=model,
        method=method,
        messages=client_kwargs["messages"],
        tools=client_kwargs.get("tools"),
        kwargs=_request_kwargs_from_client_kwargs(client_kwargs),
    )
    return _PreparedChatCompletionRecordingRequest(client_kwargs=client_kwargs, request=request)


def _request_kwargs_from_client_kwargs(client_kwargs: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in client_kwargs.items() if key not in {"model", "messages", "tools", "stream"}}


def _request_metadata(
    *,
    provider: str,
    model: str,
    method: str,
    messages: list[dict],
    tools: list[dict] | None,
    kwargs: dict[str, Any] | None = None,
    default_kwargs: dict[str, Any] | None = None,
    call_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    request_kwargs = kwargs if kwargs is not None else {**(default_kwargs or {}), **(call_kwargs or {})}
    stable_kwargs = _stable_request_kwargs(provider, request_kwargs)
    request = {
        "method": method,
        "provider": provider,
        "model": model,
        "messages": messages,
        "tools": tools,
        "kwargs": stable_kwargs,
    }
    return {
        "provider": provider,
        "model": model,
        "method": method,
        "request_hash": _hash_json(request),
        "request_summary": _request_summary(messages, tools, stable_kwargs),
    }


def _stable_request_kwargs(provider: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    if provider.lower() != "openrouter":
        return kwargs
    stable = dict(kwargs)
    extra_body = stable.get("extra_body")
    if isinstance(extra_body, dict) and "session_id" in extra_body:
        stable_extra_body = dict(extra_body)
        stable_extra_body.pop("session_id", None)
        if stable_extra_body:
            stable["extra_body"] = stable_extra_body
        else:
            stable.pop("extra_body", None)
    return stable


def _request_summary(messages: list[dict], tools: list[dict] | None, kwargs: dict[str, Any]) -> dict[str, Any]:
    response_format = kwargs.get("response_format")
    response_format_type = response_format.get("type") if isinstance(response_format, dict) else None
    return {
        "message_count": len(messages),
        "message_roles": [str(message.get("role") or "") for message in messages],
        "tool_names": _tool_names(tools or []),
        "kwargs_keys": sorted(str(key) for key in kwargs),
        "json_mode": response_format_type == "json_object",
    }


def _messages_contain_images(messages: list[LLMMessage]) -> bool:
    for message in messages:
        if isinstance(message, LLMMessage):
            blocks = (
                message.tool_result.content
                if message.role == "tool" and message.tool_result is not None
                else message.content
            )
            if any(isinstance(block, ImageBlock) for block in blocks):
                return True
            continue
    return False


def _tool_names(tools: list[dict]) -> list[str]:
    names: list[str] = []
    for tool in tools:
        function = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(function, dict):
            name = function.get("name")
            if name:
                names.append(str(name))
    return names


def _hash_json(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _read_fixture(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise RuntimeError(f"LLM replay fixture not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    version = int(data.get("schema_version") or 0)
    if version != SCHEMA_VERSION:
        raise RuntimeError(f"unsupported LLM replay fixture schema version: {version}")
    return data


def _write_fixture(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _mismatch_message(reason: str, request: dict[str, Any], entry: dict[str, Any] | None = None) -> str:
    details = [
        reason,
        f"provider={request.get('provider')}",
        f"model={request.get('model')}",
        f"method={request.get('method')}",
        f"request_hash={request.get('request_hash')}",
    ]
    if entry is not None:
        details.append(f"fixture_hash={entry.get('request_hash')}")
    return "; ".join(details)
