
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

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from core.tools.base import ToolRegistry
from core.mcp.client import MCPToolManager
from core.memory.buffer import MemoryBuffer
from core.llm.factory import LLMFactory
from core.tools.approval import ToolApprovalResult

ToolApprovalResponse = bool | ToolApprovalResult
ToolApprovalCallback = Callable[[str, str], ToolApprovalResponse | Awaitable[ToolApprovalResponse]]


@dataclass(frozen=True)
class ToolExecutionResult:
    continue_react: bool
    continue_tool_batch: bool


class AustereReAct:

    def __init__(
            self,
            name: str,
            role_prompt: str,
            tools: ToolRegistry | MCPToolManager,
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
        on_tool_approval: ToolApprovalCallback | None = None,
    ) -> str:
        self.memory.add_user_message(task_prompt)

        for _ in range(self.max_iterations):
            schemas = self.tools.get_schemas() or None
            response = await self.llm.generate(
                self.memory.get_context(), schemas,
            )

            self.memory.add_assistant_message(response.message_raw)
            self.memory.update_usage(response.usage)

            msg = response.message_raw

            reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
            if reasoning and on_event:
                on_event("React", "Thinking", reasoning)

            tool_calls = msg.get("tool_calls", [])
            for tc in tool_calls:
                name = tc["function"]["name"]
                args = tc["function"]["arguments"]
                if on_event:
                    on_event("React", "Tool Call", f"{name}({args})")

            if not tool_calls:
                content = msg.get("content", "")
                if content and on_event:
                    on_event("React", "Content", content)
                return content

            if not await self._execute_tool_calls(tool_calls, on_event, on_tool_approval):
                return msg.get("content") or ""

        return msg.get("content", "")

    async def run_stream(
        self,
        task_prompt: str,
        on_event: Callable[[str, str, str], None] | None = None,
        on_tool_approval: ToolApprovalCallback | None = None,
    ) -> str:
        self.memory.add_user_message(task_prompt)

        for _ in range(self.max_iterations):
            full_content = ""
            reasoning_text = ""
            reasoning_field = ""
            reasoning_details = None
            tool_calls: dict[int, dict] = {}
            stream_usage = None

            schemas = self.tools.get_schemas() or None
            async for chunk in self.llm.generate_stream(
                self.memory.get_context(), schemas,
            ):
                if chunk.delta_type == "text":
                    if on_event:
                        on_event("React", "TextDelta", chunk.text)
                    full_content += chunk.text
                elif chunk.delta_type == "reasoning":
                    if not reasoning_field:
                        reasoning_field = chunk.reasoning_field
                    if on_event:
                        on_event("React", "ReasoningDelta", chunk.text)
                    reasoning_text += chunk.text
                elif chunk.delta_type == "tool_call":
                    tc = tool_calls.setdefault(chunk.tool_index, {
                        "id": "", "function": {"name": "", "arguments": ""}
                    })
                    tc["id"] += chunk.tool_id
                    tc["function"]["name"] += chunk.tool_name
                    tc["function"]["arguments"] += chunk.tool_args
                elif chunk.delta_type == "done":
                    stream_usage = chunk.usage
                    reasoning_details = chunk.reasoning_details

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

            if not tool_calls:
                # TextDelta already streamed the content — no Content event needed
                return full_content

            ordered_tool_calls = list(tool_calls.values())
            for tc in ordered_tool_calls:
                name = tc["function"]["name"]
                args = tc["function"]["arguments"]
                if on_event:
                    on_event("React", "Tool Call", f"{name}({args})")
            if not await self._execute_tool_calls(ordered_tool_calls, on_event, on_tool_approval):
                return full_content

        return full_content

    async def _execute_tool_calls(
        self,
        tool_calls: list[dict],
        on_event: Callable[[str, str, str], None] | None,
        on_tool_approval: ToolApprovalCallback | None,
    ) -> bool:
        for i, tc in enumerate(tool_calls):
            execution = await self._execute_tool_call(tc, on_event, on_tool_approval)
            if not execution.continue_tool_batch:
                self._cancel_pending_tool_calls(tool_calls[i + 1:])
                return execution.continue_react
        return True

    async def _execute_tool_call(
        self,
        tc: dict,
        on_event: Callable[[str, str, str], None] | None,
        on_tool_approval: ToolApprovalCallback | None,
    ) -> ToolExecutionResult:
        name = tc["function"]["name"]
        args = tc["function"]["arguments"]

        approval = await self._approve_tool(name, args, on_tool_approval)
        if not approval.approved:
            result = f"User denied execution of tool '{name}'."
            if approval.feedback:
                result += f" Feedback from user: {approval.feedback}"
            self.memory.add_tool_result(tc["id"], result)
            if on_event:
                on_event("React", "Tool Denied", f"{name}({args})")
            return ToolExecutionResult(
                continue_react=bool(approval.feedback),
                continue_tool_batch=False,
            )

        result = await self.tools.execute(name, args)
        self.memory.add_tool_result(tc["id"], result)
        if on_event:
            on_event("React", "Tool Result", result)
        return ToolExecutionResult(continue_react=True, continue_tool_batch=True)

    def _cancel_pending_tool_calls(self, tool_calls: list[dict]) -> None:
        for tc in tool_calls:
            self.memory.add_tool_result(
                tc["id"],
                "Tool execution skipped because the current ReAct turn was stopped after user denial.",
            )

    async def _approve_tool(
        self,
        name: str,
        args: str,
        on_tool_approval: ToolApprovalCallback | None,
    ) -> ToolApprovalResult:
        if not self.tools.requires_approval(name):
            return ToolApprovalResult(approved=True)
        if on_tool_approval is None:
            return ToolApprovalResult(approved=False)

        approved = on_tool_approval(name, args)
        if inspect.isawaitable(approved):
            approved = await approved
        if isinstance(approved, ToolApprovalResult):
            return approved
        return ToolApprovalResult(approved=bool(approved))
