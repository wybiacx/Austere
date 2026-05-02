from typing import List, Dict, Any

from core.llm.factory import LLMFactory
from core.tools.base import ToolRegistry


class BaseAgent:

    def __init__(
        self,
        name: str,
        role_prompt: str,
        tool_registry: ToolRegistry,
        llm_config: dict,
        max_iterations: int = 10,
    ):
        self.name = name
        self.role_prompt = role_prompt
        self.llm = LLMFactory.create_llm(**llm_config)
        self.tools = tool_registry
        self.max_iterations = max_iterations
        self.messages: List[Dict[str, Any]] = [{"role": "system", "content": role_prompt}]

    def _add_assistant_message(self, message: Dict[str, Any]) -> None:
        # assistant message may contain reasoning/reasoning_content/reasoning_detail need feed back to api
        # when LLM call tools in reasoning stage
        self.messages.append(message)

    def _add_user_message(self, content: str) -> None:
        self.messages.append({"role": "user", "content": content})

    def _add_tool_result(self, tool_call_id: str, content: str) -> None:
        self.messages.append(
            {"role": "tool", "tool_call_id": tool_call_id, "content": content}
        )

    async def run(self, task_prompt: str) -> str:
        self._add_user_message(task_prompt)

        for _ in range(self.max_iterations):
            response = await self.llm.generate(
                self.messages,
                self.tools.get_schemas() if self.tools.get_schemas() else None,
            )

            msg = response.message_raw
            self._add_assistant_message(msg)

            tool_calls = msg.get("tool_calls", [])

            if not tool_calls:
                return msg.get("content") or ""

            for tc in tool_calls:
                tool_name = tc["function"]["name"]
                tool_args = tc["function"]["arguments"]
                result = self.tools.execute(tool_name, tool_args)
                self._add_tool_result(tc["id"], result)

        return msg.get("content") or ""
