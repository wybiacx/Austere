# PYTHONPATH=. uv run pytest tests/agent/test_base_agent.py -v

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from core.agent.base import BaseAgent
from core.llm.base import LLMCallResult


# ── mock helpers ────────────────────────────────────────────────────────────


def _make_llm_result(*, content="", tool_calls=None, usage=None):
    """Build an LLMCallResult with the given content and optional tool_calls."""
    if usage is None:
        usage = {"total_tokens": 100}
    msg = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return LLMCallResult(
        usage=usage,
        message_raw=msg,
    )


def _make_tool_call(id_, name, arguments):
    return {
        "id": id_,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


# ── init ────────────────────────────────────────────────────────────────────


class TestBaseAgentInit:

    def test_stores_basic_attributes(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test",
            role_prompt="You are a tester.",
            tool_registry=tool_registry,
            llm_config=llm_config,
        )
        assert agent.name == "test"
        assert agent.role_prompt == "You are a tester."
        assert agent.tools is tool_registry
        assert agent.max_iterations == 10

    def test_creates_llm_from_config(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test",
            role_prompt="...",
            tool_registry=tool_registry,
            llm_config=llm_config,
        )
        assert agent.llm is not None
        assert agent.llm.model_name == "deepseek-chat"

    def test_custom_max_iterations(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test",
            role_prompt="...",
            tool_registry=tool_registry,
            llm_config=llm_config,
            max_iterations=3,
        )
        assert agent.max_iterations == 3

    def test_system_message_inserted(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test",
            role_prompt="Be concise.",
            tool_registry=tool_registry,
            llm_config=llm_config,
        )
        assert len(agent.memory.messages) == 1
        assert agent.memory.messages[0] == {"role": "system", "content": "Be concise."}

    def test_llm_config_passes_kwargs_to_llm(self, tool_registry):
        agent = BaseAgent(
            name="test",
            role_prompt="...",
            tool_registry=tool_registry,
            llm_config={
                "provider": "deepseek",
                "model_name": "deepseek-chat",
                "api_key": "sk-test",
                "temperature": 0.3,
                "max_tokens": 500,
            },
        )
        assert agent.llm.kwargs == {"temperature": 0.3, "max_tokens": 500}


# ── message helpers ─────────────────────────────────────────────────────────


class TestBaseAgentMessages:

    def test_add_user_message(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test", role_prompt="...", tool_registry=tool_registry, llm_config=llm_config
        )
        agent.memory.add_user_message("hello")
        assert agent.memory.messages[-1] == {"role": "user", "content": "hello"}

    def test_add_assistant_message(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test", role_prompt="...", tool_registry=tool_registry, llm_config=llm_config
        )
        msg = {"role": "assistant", "content": "hi", "tool_calls": []}
        agent.memory.add_assistant_message(msg)
        assert agent.memory.messages[-1] is msg

    def test_add_tool_result(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test", role_prompt="...", tool_registry=tool_registry, llm_config=llm_config
        )
        agent.memory.add_tool_result("call_1", "42")
        assert agent.memory.messages[-1] == {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "42",
        }


# ── run ─────────────────────────────────────────────────────────────────────


class TestBaseAgentRun:

    @pytest.mark.asyncio
    async def test_simple_response_returns_content(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test", role_prompt="...", tool_registry=tool_registry, llm_config=llm_config
        )
        mock_result = _make_llm_result(content="I can help with that.")

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = mock_result
            result = await agent.run("help me")

        assert result == "I can help with that."
        assert len(agent.memory.messages) == 3  # system + user + assistant

    @pytest.mark.asyncio
    async def test_tool_call_loop(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test", role_prompt="...", tool_registry=tool_registry, llm_config=llm_config
        )

        tc = _make_tool_call("call_1", "add", '{"a": 1, "b": 2}')
        tool_response = _make_llm_result(content=None, tool_calls=[tc])
        final_response = _make_llm_result(content="The sum is 3.")

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.side_effect = [tool_response, final_response]
            result = await agent.run("add 1 and 2")

        assert result == "The sum is 3."
        # messages: system + user + assistant(tool_call) + tool_result + assistant(final)
        assert len(agent.memory.messages) == 5
        assert agent.memory.messages[3]["role"] == "tool"
        assert agent.memory.messages[3]["tool_call_id"] == "call_1"

    @pytest.mark.asyncio
    async def test_tool_call_loop_multiple_tools(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test", role_prompt="...", tool_registry=tool_registry, llm_config=llm_config
        )

        tc1 = _make_tool_call("c1", "echo", '{"text": "hello"}')
        tc2 = _make_tool_call("c2", "add", '{"a": 1, "b": 2}')
        tool_response = _make_llm_result(content=None, tool_calls=[tc1, tc2])
        final_response = _make_llm_result(content="done")

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.side_effect = [tool_response, final_response]
            result = await agent.run("do stuff")

        assert result == "done"
        # messages: system + user + assistant + tool(c1) + tool(c2) + assistant(final)
        assert len(agent.memory.messages) == 6
        assert agent.memory.messages[3]["role"] == "tool"
        assert agent.memory.messages[3]["tool_call_id"] == "c1"
        assert agent.memory.messages[4]["role"] == "tool"
        assert agent.memory.messages[4]["tool_call_id"] == "c2"

    @pytest.mark.asyncio
    async def test_max_iterations_exceeded(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test",
            role_prompt="...",
            tool_registry=tool_registry,
            llm_config=llm_config,
            max_iterations=2,
        )

        tc = _make_tool_call("c1", "echo", '{"text": "x"}')
        # every response is a tool call — agent never gets a text answer
        tool_response = _make_llm_result(content=None, tool_calls=[tc])

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = tool_response
            result = await agent.run("loop forever")

        # after max_iterations, returns content from the last message (empty string)
        assert mock_gen.call_count == 2
        assert result == ""

    @pytest.mark.asyncio
    async def test_passes_tool_schemas_to_llm(self, tool_registry, llm_config):
        agent = BaseAgent(
            name="test", role_prompt="...", tool_registry=tool_registry, llm_config=llm_config
        )
        mock_result = _make_llm_result(content="ok")

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = mock_result
            await agent.run("task")

        tools_arg = mock_gen.call_args[0][1]
        assert tools_arg is not None
        assert len(tools_arg) == 2  # echo + add

    @pytest.mark.asyncio
    async def test_empty_tool_registry_passes_none(self, llm_config):
        empty = __import__("core.tools.base", fromlist=["ToolRegistry"]).ToolRegistry()
        agent = BaseAgent(
            name="test",
            role_prompt="...",
            tool_registry=empty,
            llm_config=llm_config,
        )
        mock_result = _make_llm_result(content="ok")

        with patch.object(agent.llm, "generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = mock_result
            await agent.run("task")

        tools_arg = mock_gen.call_args[0][1]
        assert tools_arg is None
