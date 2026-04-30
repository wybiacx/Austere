"""
PYTHONPATH=. uv run pytest tests/llm/test_deepseek.py -v
"""

import os
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from core.llm.deepseek import DeepSeekLLM
from core.llm.base import LLMCallResult


@pytest.fixture
def llm_config():
    return {
        "model_name": "deepseek-chat",
        "api_key": "sk-test-key",
        "base_url": "https://api.deepseek.com/v1",
    }


@pytest.fixture
def sample_messages():
    return [{"role": "user", "content": "Hello"}]


@pytest.fixture
def sample_tools():
    return [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get current weather",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
            },
        }
    ]


class TestDeepSeekLLMInit:
    def test_init_stores_attributes(self, llm_config):
        llm = DeepSeekLLM(**llm_config)
        assert llm.model_name == llm_config["model_name"]
        assert llm.api_key == llm_config["api_key"]
        assert llm.base_url == llm_config["base_url"]

    def test_init_creates_async_openai_client(self, llm_config):
        llm = DeepSeekLLM(**llm_config)
        assert llm.client is not None

    def test_init_with_extra_kwargs(self, llm_config):
        llm = DeepSeekLLM(**llm_config, temperature=0.7, max_tokens=100)
        assert llm.kwargs == {"temperature": 0.7, "max_tokens": 100}


def _make_mock_response(content, tool_calls=None, usage=None, reasoning_content=""):
    mock_choice = MagicMock()
    mock_msg = MagicMock()
    
    msg_dict = {
        "role": "assistant",
        "content": content or "",
        "tool_calls": tool_calls or [],
    }
    if reasoning_content:
        msg_dict["reasoning_content"] = reasoning_content
    
    mock_msg.model_dump.return_value = msg_dict
    mock_choice.message = mock_msg
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    if usage:
        mock_usage = MagicMock()
        mock_usage.model_dump.return_value = usage
        mock_response.usage = mock_usage
    else:
        mock_response.usage = None
    return mock_response


class TestDeepSeekLLMGenerate:
    @pytest.mark.asyncio
    async def test_generate_returns_llmcallresult(self, llm_config, sample_messages):
        llm = DeepSeekLLM(**llm_config)
        mock_resp = _make_mock_response(
            "Hello, how can I help?",
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )

        with patch.object(llm.client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
            mock_create.return_value = mock_resp
            result = await llm.generate(sample_messages)

        assert isinstance(result, LLMCallResult)
        assert result.message_raw["content"] == "Hello, how can I help?"
        assert result.message_raw["tool_calls"] == []
        assert result.usage == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    @pytest.mark.asyncio
    async def test_generate_with_reasoning_content(self, llm_config, sample_messages):
        llm = DeepSeekLLM(**llm_config)
        mock_resp = _make_mock_response("42", reasoning_content="Let me think...")

        with patch.object(llm.client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
            mock_create.return_value = mock_resp
            result = await llm.generate(sample_messages)

        assert result.message_raw["content"] == "42"
        assert result.message_raw["reasoning_content"] == "Let me think..."

    @pytest.mark.asyncio
    async def test_generate_with_tools(self, llm_config, sample_messages, sample_tools):
        llm = DeepSeekLLM(**llm_config)

        mock_tc = {
            "id": "call_123",
            "type": "function",
            "function": {
                "name": "get_weather",
                "arguments": '{"city": "Beijing"}',
            },
        }

        mock_resp = _make_mock_response(None, tool_calls=[mock_tc])

        with patch.object(llm.client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
            mock_create.return_value = mock_resp
            result = await llm.generate(sample_messages, tools=sample_tools)

        assert mock_create.call_args.kwargs["tools"] == sample_tools
        assert result.message_raw["tool_calls"] == [
            {
                "id": "call_123",
                "type": "function",
                "function": {"name": "get_weather", "arguments": '{"city": "Beijing"}'},
            }
        ]
        assert result.message_raw["content"] == ""

    @pytest.mark.asyncio
    async def test_generate_passes_response_format(self, llm_config, sample_messages):
        llm = DeepSeekLLM(**llm_config)
        mock_resp = _make_mock_response("done")

        with patch.object(llm.client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
            mock_create.return_value = mock_resp
            await llm.generate(sample_messages, response_format={"type": "json_object"})

        assert mock_create.call_args.kwargs["response_format"] == {"type": "json_object"}

    @pytest.mark.asyncio
    async def test_generate_without_tools_omits_tools_keyword(self, llm_config, sample_messages):
        llm = DeepSeekLLM(**llm_config)
        mock_resp = _make_mock_response("ok")

        with patch.object(llm.client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
            mock_create.return_value = mock_resp
            await llm.generate(sample_messages)

        assert "tools" not in mock_create.call_args.kwargs

    @pytest.mark.asyncio
    async def test_generate_with_none_tools_omits_tools_keyword(self, llm_config, sample_messages):
        llm = DeepSeekLLM(**llm_config)
        mock_resp = _make_mock_response("ok")

        with patch.object(llm.client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
            mock_create.return_value = mock_resp
            await llm.generate(sample_messages, tools=None)

        assert "tools" not in mock_create.call_args.kwargs


# ── integration tests (require real API key) ──────────────────────────────

def _env_llm(model_name=None):
    api_key = os.getenv("DEEPSEEK_API_KEY")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    if not api_key:
        pytest.skip("DEEPSEEK_API_KEY not found in environment")
    return DeepSeekLLM(
        model_name=model_name or "deepseek-chat",
        api_key=api_key,
        base_url=base_url,
    )


@pytest.mark.integration
class TestDeepSeekIntegration:

    @pytest.mark.asyncio
    async def test_simple_chat(self):
        llm = _env_llm()
        messages = [{"role": "user", "content": "Say just the word 'hello'."}]
        result = await llm.generate(messages)
        assert isinstance(result, LLMCallResult)
        assert result.message_raw.get("content") and len(result.message_raw["content"]) > 0
        assert result.usage

    @pytest.mark.asyncio
    async def test_reasoning_model(self):
        llm = _env_llm(model_name="deepseek-reasoner")
        messages = [{"role": "user", "content": "1+1=?"}]
        result = await llm.generate(messages)
        assert isinstance(result, LLMCallResult)
        assert result.message_raw.get("content") and len(result.message_raw["content"]) > 0
        assert result.message_raw.get("reasoning_content") and len(result.message_raw["reasoning_content"]) > 0

    @pytest.mark.asyncio
    async def test_tool_call_triggered(self):
        llm = _env_llm()
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "description": "Get the current weather for a city",
                    "parameters": {
                        "type": "object",
                        "properties": {"city": {"type": "string"}},
                        "required": ["city"],
                    },
                },
            }
        ]
        messages = [{"role": "user", "content": "What is the weather in Beijing?"}]
        result = await llm.generate(messages, tools=tools)
        assert isinstance(result, LLMCallResult)
        assert len(result.message_raw.get("tool_calls", [])) > 0
        tc = result.message_raw["tool_calls"][0]
        assert tc["function"]["name"] == "get_weather"

    @pytest.mark.asyncio
    async def test_system_prompt(self):
        llm = _env_llm()
        messages = [
            {"role": "system", "content": "你只能说中文，禁止输出英文。"},
            {"role": "user", "content": "say hello"},
        ]
        result = await llm.generate(messages)
        assert isinstance(result, LLMCallResult)
        assert result.message_raw.get("content") and len(result.message_raw["content"]) > 0
