from typing import Dict, Any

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
