import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from core.agent.austere_react import AustereReAct
from core.llm.base import LLMCallResult
from core.tools.approval import ToolApprovalResult
from core.tools.base import ToolRegistry


def _make_llm_result(*, content="", tool_calls=None, usage=None):
    if usage is None:
        usage = {"total_tokens": 100}
    msg = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return LLMCallResult(usage=usage, message_raw=msg)


def _make_tool_call(id_, name, arguments):
    return {
        "id": id_,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _make_registry(tool_name: str, func, *, requires_approval: bool = False) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        name=tool_name,
        description="test tool",
        parameters={
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        func=func,
        requires_approval=requires_approval,
    )
    return registry


def _register_test_tool(
    registry: ToolRegistry,
    tool_name: str,
    func,
    *,
    requires_approval: bool = False,
) -> None:
    registry.register(
        name=tool_name,
        description="test tool",
        parameters={
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        func=func,
        requires_approval=requires_approval,
    )


def _make_agent(registry: ToolRegistry, llm_config: dict) -> AustereReAct:
    return AustereReAct(
        name="test-react",
        role_prompt="You are a tester.",
        tools=registry,
        llm_config=llm_config,
        max_iterations=3,
    )


class TestAustereReActToolApproval:

    @pytest.mark.asyncio
    async def test_approval_required_tool_is_denied_without_callback(self, llm_config):
        tool_func = MagicMock(return_value="executed")
        registry = _make_registry("run_bash", tool_func, requires_approval=True)
        agent = _make_agent(registry, llm_config)

        tc = _make_tool_call("call_1", "run_bash", '{"command": "echo hello"}')
        tool_response = _make_llm_result(content=None, tool_calls=[tc])

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = tool_response
            result = await agent.run("run a command")

        assert result == ""
        assert mock_gen.call_count == 1
        tool_func.assert_not_called()
        assert agent.memory.messages[3] == {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "User denied execution of tool 'run_bash'.",
        }

    @pytest.mark.asyncio
    async def test_approval_required_tool_is_denied_when_callback_returns_false(self, llm_config):
        tool_func = MagicMock(return_value="executed")
        registry = _make_registry("write_file", tool_func, requires_approval=True)
        agent = _make_agent(registry, llm_config)
        events = []

        tc = _make_tool_call("call_1", "write_file", '{"path": "note.txt", "content": "hi"}')
        tool_response = _make_llm_result(content=None, tool_calls=[tc])

        async def deny(_name: str, _args: str) -> bool:
            return False

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = tool_response
            result = await agent.run(
                "write a file",
                on_event=lambda *event: events.append(event),
                on_tool_approval=deny,
            )

        assert result == ""
        assert mock_gen.call_count == 1
        tool_func.assert_not_called()
        assert ("React", "Tool Denied", 'write_file({"path": "note.txt", "content": "hi"})') in events

    @pytest.mark.asyncio
    async def test_approval_required_tool_executes_when_callback_returns_true(self, llm_config):
        tool_func = MagicMock(return_value="executed")
        registry = _make_registry("run_bash", tool_func, requires_approval=True)
        agent = _make_agent(registry, llm_config)

        tc = _make_tool_call("call_1", "run_bash", '{"command": "echo hello"}')
        tool_response = _make_llm_result(content=None, tool_calls=[tc])
        final_response = _make_llm_result(content="done")

        async def approve(_name: str, _args: str) -> bool:
            return True

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.side_effect = [tool_response, final_response]
            result = await agent.run("run a command", on_tool_approval=approve)

        assert result == "done"
        tool_func.assert_called_once_with(command="echo hello")
        assert agent.memory.messages[3]["content"] == "executed"

    @pytest.mark.asyncio
    async def test_denied_tool_can_include_user_feedback(self, llm_config):
        tool_func = MagicMock(return_value="executed")
        registry = _make_registry("run_bash", tool_func, requires_approval=True)
        agent = _make_agent(registry, llm_config)

        tc = _make_tool_call("call_1", "run_bash", '{"command": "rm output.txt"}')
        tool_response = _make_llm_result(content=None, tool_calls=[tc])
        final_response = _make_llm_result(content="done")

        async def deny_with_feedback(_name: str, _args: str) -> ToolApprovalResult:
            return ToolApprovalResult(
                approved=False,
                feedback="Do not delete files; inspect the directory first.",
            )

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.side_effect = [tool_response, final_response]
            await agent.run("clean files", on_tool_approval=deny_with_feedback)

        assert mock_gen.call_count == 2
        tool_func.assert_not_called()
        assert agent.memory.messages[3]["content"] == (
            "User denied execution of tool 'run_bash'. "
            "Feedback from user: Do not delete files; inspect the directory first."
        )

    @pytest.mark.asyncio
    async def test_denied_tool_without_feedback_cancels_remaining_tool_calls(self, llm_config):
        denied_tool = MagicMock(return_value="executed")
        skipped_tool = MagicMock(return_value="also executed")
        registry = ToolRegistry()
        _register_test_tool(registry, "run_bash", denied_tool, requires_approval=True)
        _register_test_tool(registry, "echo", skipped_tool)
        agent = _make_agent(registry, llm_config)

        tc1 = _make_tool_call("call_1", "run_bash", '{"command": "ls"}')
        tc2 = _make_tool_call("call_2", "echo", '{"command": "hello"}')
        tool_response = _make_llm_result(content=None, tool_calls=[tc1, tc2])

        async def deny(_name: str, _args: str) -> bool:
            return False

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = tool_response
            result = await agent.run("run tools", on_tool_approval=deny)

        assert result == ""
        assert mock_gen.call_count == 1
        denied_tool.assert_not_called()
        skipped_tool.assert_not_called()
        assert agent.memory.messages[3] == {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "User denied execution of tool 'run_bash'.",
        }
        assert agent.memory.messages[4] == {
            "role": "tool",
            "tool_call_id": "call_2",
            "content": "Tool execution skipped because the current ReAct turn was stopped after user denial.",
        }

    @pytest.mark.asyncio
    async def test_denied_tool_with_feedback_cancels_remaining_tool_calls_then_continues(self, llm_config):
        first_tool = MagicMock(return_value="first executed")
        denied_tool = MagicMock(return_value="denied executed")
        skipped_tool = MagicMock(return_value="skipped executed")
        registry = ToolRegistry()
        _register_test_tool(registry, "echo", first_tool)
        _register_test_tool(registry, "run_bash", denied_tool, requires_approval=True)
        _register_test_tool(registry, "later", skipped_tool)
        agent = _make_agent(registry, llm_config)

        tc1 = _make_tool_call("call_1", "echo", '{"command": "before"}')
        tc2 = _make_tool_call("call_2", "run_bash", '{"command": "rm output.txt"}')
        tc3 = _make_tool_call("call_3", "later", '{"command": "after"}')
        tool_response = _make_llm_result(content=None, tool_calls=[tc1, tc2, tc3])
        final_response = _make_llm_result(content="replanned")

        async def deny_with_feedback(_name: str, _args: str) -> ToolApprovalResult:
            return ToolApprovalResult(
                approved=False,
                feedback="Do not delete files; list candidates instead.",
            )

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.side_effect = [tool_response, final_response]
            result = await agent.run("run tools", on_tool_approval=deny_with_feedback)

        assert result == "replanned"
        assert mock_gen.call_count == 2
        first_tool.assert_called_once_with(command="before")
        denied_tool.assert_not_called()
        skipped_tool.assert_not_called()
        assert agent.memory.messages[3] == {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "first executed",
        }
        assert agent.memory.messages[4] == {
            "role": "tool",
            "tool_call_id": "call_2",
            "content": (
                "User denied execution of tool 'run_bash'. "
                "Feedback from user: Do not delete files; list candidates instead."
            ),
        }
        assert agent.memory.messages[5] == {
            "role": "tool",
            "tool_call_id": "call_3",
            "content": "Tool execution skipped because the current ReAct turn was stopped after user denial.",
        }

    @pytest.mark.asyncio
    async def test_safe_tool_does_not_request_approval(self, llm_config):
        tool_func = MagicMock(return_value="hello")
        registry = _make_registry("echo", tool_func)
        agent = _make_agent(registry, llm_config)
        approval = AsyncMock(return_value=False)

        tc = _make_tool_call("call_1", "echo", '{"command": "hello"}')
        tool_response = _make_llm_result(content=None, tool_calls=[tc])
        final_response = _make_llm_result(content="done")

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.side_effect = [tool_response, final_response]
            result = await agent.run("echo", on_tool_approval=approval)

        assert result == "done"
        approval.assert_not_called()
        tool_func.assert_called_once_with(command="hello")
