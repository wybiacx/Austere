from collections.abc import AsyncIterator

import openai

from austere.core.llm.base import BaseLLM, LLMCallResult, StreamChunk


class OpenAICompatibleLLM(BaseLLM):
    def __init__(self, model_name: str, api_key: str, base_url: str, **kwargs):
        super().__init__(model_name, api_key, base_url, **kwargs)
        self.client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url)

    async def generate(self, messages: list[dict], tools: list[dict] | None = None, **kwargs) -> LLMCallResult:
        client_kwargs = {
            "model": self.model_name,
            "messages": messages,
            **self.kwargs,
            **kwargs,
        }

        if tools is not None:
            client_kwargs["tools"] = tools

        response = await self.client.chat.completions.create(**client_kwargs)

        msg = response.choices[0].message
        usage = response.usage.model_dump() if response.usage else {}

        return LLMCallResult(
            usage=usage,
            message_raw=msg.model_dump(),
        )

    async def generate_stream(
        self, messages: list[dict], tools: list[dict] | None = None, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        client_kwargs = {
            "model": self.model_name,
            "messages": messages,
            "stream": True,
            **self.kwargs,
            **kwargs,
        }
        client_kwargs.setdefault("stream_options", {"include_usage": True})

        if tools is not None:
            client_kwargs["tools"] = tools

        stream = await self.client.chat.completions.create(**client_kwargs)
        reasoning_details_acc = []
        final_finish_reason = ""
        final_usage = None
        async for chunk in stream:
            if chunk.usage:
                final_usage = chunk.usage.model_dump()
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            finish_reason = chunk.choices[0].finish_reason

            reasoning_content = getattr(delta, "reasoning_content", None)
            reasoning = getattr(delta, "reasoning", None)
            if reasoning_content:
                yield StreamChunk(delta_type="reasoning", text=reasoning_content, reasoning_field="reasoning_content")
            elif reasoning:
                yield StreamChunk(delta_type="reasoning", text=reasoning, reasoning_field="reasoning")

            rd = getattr(delta, "reasoning_details", None)
            if rd:
                reasoning_details_acc.extend(rd)

            if delta.content:
                yield StreamChunk(delta_type="text", text=delta.content)
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    yield StreamChunk(
                        delta_type="tool_call",
                        tool_index=tc.index,
                        tool_id=tc.id or "",
                        tool_name=tc.function.name or "" if tc.function else "",
                        tool_args=tc.function.arguments or "" if tc.function else "",
                    )
            if finish_reason is not None:
                final_finish_reason = finish_reason

        yield StreamChunk(
            delta_type="done",
            finish_reason=final_finish_reason,
            reasoning_details=reasoning_details_acc if reasoning_details_acc else None,
            usage=final_usage,
        )
