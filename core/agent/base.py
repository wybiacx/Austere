from typing import Dict, Any, Callable

from core.llm.factory import LLMFactory
from core.tools.base import ToolRegistry
from core.memory.buffer import MemoryBuffer


class BaseAgent:

    def __init__(
        self,
        name: str,
        role_prompt: str,
        tool_registry: ToolRegistry,
        llm_config: dict,
        max_iterations: int = 10,
        max_context_tokens: int = 100_000,
    ):
        self.name = name
        self.role_prompt = role_prompt
        self.llm = LLMFactory.create_llm(**llm_config)
        self.tools = tool_registry
        self.max_iterations = max_iterations
        self.memory = MemoryBuffer(role_prompt, max_tokens=max_context_tokens)

    async def run(self, task_prompt: str) -> str:
        self.memory.add_user_message(task_prompt)

        for _ in range(self.max_iterations):
            response = await self.llm.generate(
                self.memory.get_context(),
                self.tools.get_schemas() if self.tools.get_schemas() else None,
            )

            msg = response.message_raw
            self.memory.add_assistant_message(msg)
            self.memory.update_usage(response.usage)

            tool_calls = msg.get("tool_calls", [])

            if not tool_calls:
                return msg.get("content") or ""

            for tc in tool_calls:
                tool_name = tc["function"]["name"]
                tool_args = tc["function"]["arguments"]
                result = self.tools.execute(tool_name, tool_args)
                self.memory.add_tool_result(tc["id"], result)

        return msg.get("content") or ""

    async def run_with_stream(
        self,
        task_prompt: str,
        on_text: Callable[[str], None] | None = None,
        on_reasoning: Callable[[str], None] | None = None,
    ) -> str:
        if on_text is None:
            on_text = lambda s: print(s, end="", flush=True)
        if on_reasoning is None:
            on_reasoning = lambda s: print(f"\033[2m{s}\033[0m", end="", flush=True)

        self.memory.add_user_message(task_prompt)

        has_reasoning = False

        for _ in range(self.max_iterations):
            full_content = ""
            reasoning_text = ""
            reasoning_field = ""
            tool_calls: dict[int, dict] = {}
            stream_usage = None

            async for chunk in self.llm.generate_stream(
                self.memory.get_context(),
                self.tools.get_schemas() if self.tools.get_schemas() else None,
            ):
                if chunk.delta_type == "text":
                    if has_reasoning:
                        print()
                        has_reasoning = False
                    on_text(chunk.text)
                    full_content += chunk.text
                elif chunk.delta_type == "reasoning":
                    if not reasoning_field:
                        reasoning_field = chunk.reasoning_field
                    on_reasoning(chunk.text)
                    reasoning_text += chunk.text
                    has_reasoning = True
                elif chunk.delta_type == "tool_call":
                    if has_reasoning:
                        print()
                        has_reasoning = False
                    tc = tool_calls.setdefault(chunk.tool_index, {
                        "id": "", "function": {"name": "", "arguments": ""}
                    })
                    tc["id"] += chunk.tool_id
                    tc["function"]["name"] += chunk.tool_name
                    tc["function"]["arguments"] += chunk.tool_args
                elif chunk.delta_type == "done":
                    stream_usage = chunk.usage

            msg: dict = {"role": "assistant", "content": full_content or None}
            if reasoning_field and reasoning_text:
                msg[reasoning_field] = reasoning_text
            if tool_calls:
                msg["tool_calls"] = [
                    {"id": tc["id"], "type": "function", "function": tc["function"]}
                    for tc in tool_calls.values()
                ]
            self.memory.add_assistant_message(msg)
            if stream_usage:
                self.memory.update_usage(stream_usage)

            if not tool_calls:
                return full_content

            for tc in tool_calls.values():
                result = self.tools.execute(tc["function"]["name"], tc["function"]["arguments"])
                self.memory.add_tool_result(tc["id"], result)

        return full_content
