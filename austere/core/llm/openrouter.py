from collections.abc import AsyncIterator, Callable
from typing import Any

from austere.core.llm.base import LLMCallResult, StreamChunk
from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
from austere.core.llm.messages import LLMMessage, LLMToolSchema


class OpenRouterLLM(ChatCompletionsCompatibleLLM):
    def __init__(
        self,
        model_name,
        api_key,
        base_url="https://openrouter.ai/api/v1",
        *,
        openrouter_session: bool = False,
        current_run_id: Callable[[], str] | None = None,
        **kwargs,
    ) -> None:
        self.openrouter_session = openrouter_session
        self.current_run_id = current_run_id
        super().__init__(model_name=model_name, api_key=api_key, base_url=base_url, **kwargs)

    async def generate(
        self,
        messages: list[LLMMessage],
        tools: list[LLMToolSchema] | None = None,
        **kwargs,
    ) -> LLMCallResult:
        return await super().generate(messages, tools, **self._prepare_call_kwargs(kwargs))

    async def generate_stream(
        self,
        messages: list[LLMMessage],
        tools: list[LLMToolSchema] | None = None,
        **kwargs,
    ) -> AsyncIterator[StreamChunk]:
        async for chunk in super().generate_stream(messages, tools, **self._prepare_call_kwargs(kwargs)):
            yield chunk

    def _prepare_call_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        session_id = self._session_id()
        default_extra_body = self.kwargs.get("extra_body")
        call_extra_body = kwargs.get("extra_body")

        if not (
            session_id
            or isinstance(default_extra_body, dict)
            or isinstance(call_extra_body, dict)
        ):
            return kwargs
        if call_extra_body is not None and not isinstance(call_extra_body, dict):
            return kwargs

        updated = dict(kwargs)
        extra_body: dict[str, Any] = {}
        if isinstance(default_extra_body, dict):
            extra_body = _deep_merge_dicts(extra_body, default_extra_body)
        if isinstance(call_extra_body, dict):
            extra_body = _deep_merge_dicts(extra_body, call_extra_body)
        if session_id and not _has_session_id(extra_body):
            extra_body["session_id"] = session_id
        updated["extra_body"] = extra_body
        return updated

    def _session_id(self) -> str | None:
        if not self.openrouter_session or self.current_run_id is None:
            return None
        session_id = self.current_run_id()
        if not session_id:
            return None
        return session_id[:256]


def _has_session_id(value: Any) -> bool:
    return isinstance(value, dict) and "session_id" in value


def _deep_merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        existing = result.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            result[key] = _deep_merge_dicts(existing, value)
        else:
            result[key] = value
    return result
