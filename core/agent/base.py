import time
from typing import Callable

from core.llm.factory import LLMFactory
from core.tools.base import ToolRegistry
from core.memory.buffer import MemoryBuffer
from core.logger import get_logger, AgentLoggerAdapter


def _default_on_text(s: str) -> None:
    print(s, end="", flush=True)


def _default_on_reasoning(s: str) -> None:
    # print(f"\033[2m{s}\033[0m", end="", flush=True)
    print(f"\033[2m\033[48;5;235m{s}\033[0m", end="", flush=True)


class BaseAgent:

    def __init__(
        self,
        name: str,
        role_prompt: str,
        tool_registry: ToolRegistry,
        llm_config: dict,
        max_iterations: int = 10,
        max_context_tokens: int = 1_000_000,
    ):
        self.name = name
        self.role_prompt = role_prompt
        self.llm = LLMFactory.create_llm(**llm_config)
        self.tools = tool_registry
        self.max_iterations = max_iterations
        self.memory = MemoryBuffer(role_prompt, max_tokens=max_context_tokens)

        self._logger = AgentLoggerAdapter(
            get_logger("agent"),
            {"agent_name": name, "model": self.llm.model_name},
        )

    async def run(self, task_prompt: str) -> str:
        self._logger.info("agent started, max_iterations=%d", self.max_iterations)

        self.memory.add_user_message(task_prompt)

        for i in range(self.max_iterations):
            self._logger.debug("iteration %d", i + 1, extra={"iteration": i + 1})

            t0 = time.perf_counter()
            response = await self.llm.generate(
                self.memory.get_context(),
                self.tools.get_schemas() if self.tools.get_schemas() else None,
            )
            elapsed = (time.perf_counter() - t0) * 1000

            msg = response.message_raw
            self.memory.add_assistant_message(msg)
            self.memory.update_usage(response.usage)

            usage = response.usage
            self._logger.info(
                "llm call %d tokens (prompt=%d, completion=%d, %.0fms)",
                usage.get("total_tokens", 0),
                usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0),
                elapsed,
                extra={
                    "iteration": i + 1,
                    "duration_ms": round(elapsed),
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"),
                },
            )

            tool_calls = msg.get("tool_calls", [])

            if not tool_calls:
                self._logger.info("agent finished (no tool calls)")
                return msg.get("content") or ""

            self._logger.debug("%d tool call(s)", len(tool_calls))
            for tc in tool_calls:
                tool_name = tc["function"]["name"]
                tool_args = tc["function"]["arguments"]
                result = self.tools.execute(tool_name, tool_args)
                self.memory.add_tool_result(tc["id"], result)

        self._logger.warning("agent stopped: max_iterations (%d) reached", self.max_iterations)
        return msg.get("content") or ""

    async def run_with_stream(
        self,
        task_prompt: str,
        on_text: Callable[[str], None] | None = None,
        on_reasoning: Callable[[str], None] | None = None,
    ) -> str:
        if on_text is None:
            on_text = _default_on_text
        if on_reasoning is None:
            on_reasoning = _default_on_reasoning

        self._logger.info("agent started (stream), max_iterations=%d", self.max_iterations)

        self.memory.add_user_message(task_prompt)

        has_reasoning = False

        for i in range(self.max_iterations):
            self._logger.debug("iteration %d", i + 1, extra={"iteration": i + 1})

            full_content = ""
            reasoning_text = ""
            reasoning_field = ""
            reasoning_details = None
            tool_calls: dict[int, dict] = {}
            stream_usage = None

            t0 = time.perf_counter()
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
                    reasoning_details = chunk.reasoning_details
            print()
            elapsed = (time.perf_counter() - t0) * 1000

            msg: dict = {"role": "assistant", "content": full_content or None}
            if reasoning_field and reasoning_text:
                msg[reasoning_field] = reasoning_text
            if reasoning_details:
                msg["reasoning_details"] = reasoning_details
            if tool_calls:
                msg["tool_calls"] = [
                    {"id": tc["id"], "type": "function", "function": tc["function"]}
                    for tc in tool_calls.values()
                ]
            self.memory.add_assistant_message(msg)
            if stream_usage:
                self.memory.update_usage(stream_usage)
                self._logger.info(
                    "llm call %d tokens (prompt=%d, completion=%d, %.0fms)",
                    stream_usage.get("total_tokens", 0),
                    stream_usage.get("prompt_tokens", 0),
                    stream_usage.get("completion_tokens", 0),
                    elapsed,
                    extra={
                        "iteration": i + 1,
                        "duration_ms": round(elapsed),
                        "prompt_tokens": stream_usage.get("prompt_tokens"),
                        "completion_tokens": stream_usage.get("completion_tokens"),
                    },
                )

            if not tool_calls:
                self._logger.info("agent finished (no tool calls)")
                return full_content

            self._logger.debug("%d tool call(s)", len(tool_calls))
            for tc in tool_calls.values():
                result = self.tools.execute(tc["function"]["name"], tc["function"]["arguments"])
                self.memory.add_tool_result(tc["id"], result)

        self._logger.warning("agent stopped: max_iterations (%d) reached", self.max_iterations)
        return full_content
