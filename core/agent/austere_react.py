
# AustereReAct — 最简 ReAct 编排，用于理解 agent 的核心控制流。
#
# ReAct 范式：Thought → Action → Observation → Thought → ...，直到模型
# 认为任务完成（不再调用工具，直接输出文本回复）。
#
# 本文件只演示编排逻辑，不涉及以下内容：
#   - 文本版 ReAct（run_text_react）：用正则从纯文本中解析工具调用，属于
#     字符串处理体力活，不增加对编排的理解，不实现。
#   - LLM 交互细节：generate / 消息管理 / token 计数由 MemoryBuffer 和
#     BaseLLM 封装，这里只关注循环结构。
#   - 流式输出、错误处理等工程化问题。

from typing import Callable

from core.tools.base import ToolRegistry
from core.memory.buffer import MemoryBuffer
from core.llm.factory import LLMFactory


class AustereReAct:

    def __init__(
            self,
            name: str,
            role_prompt: str,
            tools: ToolRegistry,
            llm_config: dict,
            max_iterations: int = 10,
            max_context_tokens: int = 1_000_000,
    ):
        self.name = name
        self.role_prompt = role_prompt
        self.tools = tools
        self.llm_config = llm_config

        self.max_iterations = max_iterations
        self.memory = MemoryBuffer(role_prompt, max_context_tokens)
        self.llm = LLMFactory.create_llm(**llm_config)

    async def run(
        self,
        task_prompt: str,
        on_event: Callable[[str, str, str], None] | None = None,
    ) -> str:
        self.memory.add_user_message(task_prompt)

        for _ in range(self.max_iterations):
            response = await self.llm.generate(
                self.memory.get_context(),
                self.tools.get_schemas() if self.tools.get_schemas() else None,
            )

            self.memory.add_assistant_message(response.message_raw)
            self.memory.update_usage(response.usage)

            msg = response.message_raw

            reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
            if reasoning and on_event:
                on_event("React", "Thinking", reasoning)

            for tc in msg.get("tool_calls") or []:
                name = tc["function"]["name"]
                args = tc["function"]["arguments"]
                if on_event:
                    on_event("React", "Tool Call", f"{name}({args})")

            tool_calls = msg.get("tool_calls", [])

            if not tool_calls:
                content = msg.get("content", "")
                if content and on_event:
                    on_event("React", "Content", content)
                return content

            for tc in tool_calls:
                result = self.tools.execute(tc["function"]["name"], tc["function"]["arguments"])
                self.memory.add_tool_result(tc["id"], result)
                if on_event:
                    on_event("React", "Tool Result", result)

        return msg.get("content", "")
