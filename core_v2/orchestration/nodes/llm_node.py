from __future__ import annotations

from typing import Any

from core_v2.llm import BaseLLM
from core_v2.orchestration.node import NodeContext, NodeResult
from core_v2.runtime.event import EventKind
from core_v2.runtime.step import Usage
from core_v2.tools.call import ToolCall
from core_v2.tools.executor import ToolExecutor


class LLMNode:
    def __init__(self, id: str, llm: BaseLLM, tool_executor: ToolExecutor | None = None):
        self.id = id
        self.llm = llm
        self.tool_executor = tool_executor

    async def run(self, ctx: NodeContext) -> NodeResult:
        content = ""
        reasoning = ""
        reasoning_field = ""
        reasoning_details: list[dict[str, Any]] | None = None
        tool_calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] | None = None
        tools = self.tool_executor.schemas() if self.tool_executor else ctx.window.tools

        async for chunk in self.llm.generate_stream(ctx.window.messages, tools or None):
            if chunk.delta_type == "text":
                content += chunk.text
                ctx.emit(EventKind.TEXT_DELTA, {"text": chunk.text})
            elif chunk.delta_type == "reasoning":
                reasoning += chunk.text
                reasoning_field = reasoning_field or chunk.reasoning_field or "reasoning"
                ctx.emit(EventKind.THINKING_DELTA, {"text": chunk.text, "field": chunk.reasoning_field})
            elif chunk.delta_type == "tool_call":
                tc = tool_calls.setdefault(
                    chunk.tool_index,
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                tc["id"] += chunk.tool_id
                tc["function"]["name"] += chunk.tool_name
                tc["function"]["arguments"] += chunk.tool_args
            elif chunk.delta_type == "done":
                usage = chunk.usage
                reasoning_details = chunk.reasoning_details

        message: dict[str, Any] = {"role": "assistant", "content": content or None}
        if reasoning:
            message[reasoning_field or "reasoning"] = reasoning
        if reasoning_details:
            message["reasoning_details"] = reasoning_details
        raw_tool_calls = list(tool_calls.values())
        pending_tool_calls = [
            ToolCall(
                id=tc["id"],
                name=tc["function"]["name"],
                arguments=tc["function"]["arguments"],
                raw=tc,
            )
            for tc in raw_tool_calls
        ]
        if pending_tool_calls:
            message["tool_calls"] = [tc.to_openai_tool_call() for tc in pending_tool_calls]
        else:
            ctx.emit(EventKind.CONTENT, {"text": content})

        return NodeResult(
            messages=[message],
            usage=Usage.from_dict(usage or {}),
            output_text=content,
            reasoning=reasoning,
            reasoning_details=reasoning_details,
            tool_calls=pending_tool_calls,
        )
