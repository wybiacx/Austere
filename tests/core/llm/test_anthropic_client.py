from __future__ import annotations

import json

import anthropic
import httpx2
import pytest

from austere.app.config import resolve_config, resolve_model_name, resolve_token_budget
from austere.app.settings_file import load_settings
from austere.core.llm.anthropic_messages import (
    AnthropicMessagesLLM,
)
from tests.helpers.anthropic_fakes import _FakeAnthropicClient
from tests.helpers.llm_messages import llm_from_dict


@pytest.mark.asyncio
async def test_phase1_anthropic_generate_uses_sdk_messages_create_to_dict():
    llm = AnthropicMessagesLLM(model_name="claude-test", api_key="not-needed")
    fake_client = _FakeAnthropicClient(
        raw_response={
            "content": [{"type": "text", "text": "hello"}],
            "usage": {"input_tokens": 3, "output_tokens": 4},
        }
    )
    llm.client = fake_client

    try:
        result = await llm.generate([llm_from_dict({"role": "user", "content": "hello"})], max_tokens=1)
    finally:
        await llm.close()

    assert result.usage == {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
    assert result.message_raw == {"role": "assistant", "content": "hello"}
    assert fake_client.messages.requests[0]["model"] == "claude-test"
    assert fake_client.messages.requests[0]["messages"] == [
        {
            "role": "user",
            "content": [{"type": "text", "text": "hello", "cache_control": {"type": "ephemeral"}}],
        }
    ]
    assert "stream" not in fake_client.messages.requests[0]
    assert fake_client.closed is True


def test_phase1_anthropic_config_alias_is_registered(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    path = tmp_path / "setting.json"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "anthropic-main": {
                        "type": "anthropic_messages",
                        "api_key_env": "ANTHROPIC_API_KEY",
                        "models": {"sonnet": {"model_name": "claude-sonnet-4-5", "params": {"max_tokens": 64_000}}},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(path)

    config = resolve_config("anthropic-main", "sonnet", settings=settings)

    assert resolve_model_name("anthropic-main", "sonnet", settings=settings) == "claude-sonnet-4-5"
    assert resolve_token_budget("anthropic-main", None, settings, "sonnet") == 1_000_000
    assert config["provider"] == "anthropic_messages"
    assert config["api_key"] == "test-key"
    assert config["base_url"] == "https://api.anthropic.com"
    assert config["max_tokens"] == 64_000


@pytest.mark.asyncio
@pytest.mark.parametrize("base_url", ["https://example.com", "https://example.com/v1", "https://example.com/v1/"])
async def test_phase1_anthropic_sdk_base_url_accepts_optional_v1_suffix(base_url):
    seen_urls = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_urls.append(str(request.url))
        body = json.loads(request.content)
        assert body["temperature"] == 0.3
        assert body["top_p"] == 0.8
        assert body["top_k"] == 5
        return httpx2.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "claude-test",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
            request=request,
        )

    http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    llm = AnthropicMessagesLLM(
        model_name="claude-test", api_key="test-key", base_url=base_url, temperature=0.3, top_p=0.8, top_k=5
    )
    llm.client = anthropic.AsyncAnthropic(
        api_key="test-key",
        base_url=llm.client.base_url,
        http_client=http_client,
    )

    try:
        result = await llm.generate([llm_from_dict({"role": "user", "content": "hello"})], max_tokens=1)
    finally:
        await llm.close()

    assert result.message_raw == {"role": "assistant", "content": "ok"}
    assert seen_urls == ["https://example.com/v1/messages"]
