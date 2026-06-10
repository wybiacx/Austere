from __future__ import annotations

from austere.core.llm import ModelRouter
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.event import EventKind
from austere.core.runtime.step import Usage


class SummarizeNode:
    def __init__(self, id: str, model_router: ModelRouter, *, purpose: str = "compact"):
        self.id = id
        self.model_router = model_router
        self.purpose = purpose

    async def run(self, ctx: NodeContext) -> NodeResult:
        content = ""
        usage: dict | None = None
        llm = await self.model_router.acquire(self.id, self.purpose)

        async for chunk in llm.generate_stream(ctx.window.messages, None):
            if chunk.delta_type == "text":
                content += chunk.text
                ctx.emit(EventKind.TEXT_DELTA, {"text": chunk.text})
            elif chunk.delta_type == "reasoning":
                ctx.emit(EventKind.THINKING_DELTA, {"text": chunk.text, "field": chunk.reasoning_field})
            elif chunk.delta_type == "done":
                usage = chunk.usage

        ctx.emit(EventKind.CONTENT, {"text": content})
        return NodeResult(
            messages=[{"role": "assistant", "content": content}],
            usage=Usage.from_dict(usage or {}),
            output_text=content,
            summary=content,
        )
