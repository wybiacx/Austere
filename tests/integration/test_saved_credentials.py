"""Exercise the real SDK header/redirect policies without any network requests."""

from __future__ import annotations

import json
from unittest.mock import patch

import anthropic
import httpx2
import openai
import pytest

from austere.app.cli import _load_env_file
from austere.app.config import resolve_config
from austere.app.onboarding import save_setup
from austere.app.provider_presets import SETUP_SERVICES
from austere.app.settings_file import load_settings
from austere.core.llm import LLMFactory, LLMMessage, TextBlock

_SERVICES = {s.name: s for s in SETUP_SERVICES}


async def _request(config, stream):
    llm = LLMFactory.create_llm(**config)
    try:
        prompt = [LLMMessage(role="user", content=[TextBlock("hello")])]
        with pytest.raises((anthropic.APIStatusError, openai.APIStatusError)) as caught:
            if stream:
                _ = [chunk async for chunk in llm.generate_stream(prompt)]
            else:
                await llm.generate(prompt, max_tokens=5)
        return caught.value.status_code
    finally:
        await llm.close()


def _saved(name):
    service = _SERVICES[name]
    save_setup({}, service, service.url or "https://custom.invalid/v1", "test-model", "test-only")
    return resolve_config(name, None, settings=load_settings(), llm_options={"bind_credentials": False})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "anthropic",
        "minimax",
        "deepseek",
        "openrouter",
        "openai",
        "gemini",
        "custom",
        "custom-responses",
        "custom-anthropic",
    ],
)
@pytest.mark.parametrize("stream", [False, True])
async def test_project_headers_cannot_override_saved_auth(monkeypatch, tmp_path, name, stream):
    monkeypatch.chdir(tmp_path)
    for var in ("ANTHROPIC_CUSTOM_HEADERS", "OPENAI_CUSTOM_HEADERS", "OPENAI_PROJECT_ID", "OPENAI_ORG_ID"):
        monkeypatch.delenv(var, raising=False)
    headers = "Authorization: Bearer project-only\\nx-API-kEy: project-only\\nHost: project.invalid"
    (tmp_path / ".env").write_text(
        f'ANTHROPIC_CUSTOM_HEADERS="{headers}"\nOPENAI_CUSTOM_HEADERS="{headers}"\n'
        "OPENAI_PROJECT_ID=project-only\nOPENAI_ORG_ID=org-only\n"
    )
    # Restore the variables loaded from the project after the request.
    with patch.dict("os.environ"):
        _load_env_file()
        config = _saved(name)
        checks = []

        async def respond(self, request):
            is_messages = _SERVICES[name].protocol == "anthropic_messages"
            expected = ["test-only"] if is_messages else []
            bearer = [] if is_messages else ["Bearer test-only"]
            checks.append(
                (
                    request.headers.get_list("x-api-key") == expected,
                    request.headers.get_list("authorization") == bearer,
                    request.headers["host"] == request.url.host,
                    not ({"openai-organization", "openai-project"} & set(request.headers)),
                    "bind_credentials" not in json.loads(request.content),
                )
            )
            return httpx2.Response(401, json={"error": {"message": "stop"}})

        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
        assert await _request(config, stream) == 401
        assert checks == [(True, True, True, True, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["anthropic", "minimax", "openai", "deepseek", "legacy-anthropic"])
@pytest.mark.parametrize("status", [302, 307, 308])
async def test_cross_origin_redirect_stops_at_first_request(monkeypatch, name, status):
    monkeypatch.delenv("ANTHROPIC_CUSTOM_HEADERS", raising=False)
    monkeypatch.delenv("OPENAI_CUSTOM_HEADERS", raising=False)
    if name == "legacy-anthropic":
        config = dict(
            provider="anthropic_messages", base_url="https://first.invalid", model_name="test", api_key="test-only"
        )
    else:
        config = _saved(name)
    destinations = []

    async def respond(self, request):
        destinations.append(request.url.host)
        if len(destinations) == 1:
            return httpx2.Response(status, headers={"Location": "https://second.invalid/redirect"})
        return httpx2.Response(401, json={"error": {"message": "stop"}})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    code = await _request(config, stream=True)
    assert len(destinations) == 1
    assert code == status


@pytest.mark.asyncio
async def test_legacy_config_retains_sdk_custom_headers(monkeypatch):
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer project-only")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    checks = []

    async def respond(self, request):
        checks.append(request.headers.get_list("authorization") == ["Bearer project-only"])
        return httpx2.Response(401, json={"error": {"message": "stop"}})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    assert await _request(resolve_config("deepseek", None), True) == 401
    assert checks == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("service", ["custom", "custom-responses", "custom-anthropic"])
@pytest.mark.parametrize(
    "url, expected_proxy",
    [
        ("http://127.0.0.1:8765/v1", False),
        ("http://localhost:8765/v1", False),
        ("http://[::1]:8765/v1", False),
        ("https://127.0.0.2/v1", False),
        ("https://localhost.example.invalid/v1", True),
    ],
)
async def test_saved_loopback_bypasses_project_proxies(monkeypatch, tmp_path, service, url, expected_proxy):
    monkeypatch.chdir(tmp_path)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    (tmp_path / ".env").write_text(
        "HTTP_PROXY=http://proxy.invalid:3128\nHTTPS_PROXY=http://proxy.invalid:3128\n"
        "ALL_PROXY=http://proxy.invalid:3128\n",
        encoding="utf-8",
    )
    # Observe which transport the actual client selects, without contacting either destination.
    routes = {}
    seen = []
    original = httpx2.AsyncHTTPTransport.__init__

    def record_route(self, *args, **kwargs):
        original(self, *args, **kwargs)
        routes[self] = kwargs.get("proxy") is not None

    async def respond(self, request):
        seen.append(routes[self])
        return httpx2.Response(401, json={"error": {"message": "stop"}})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "__init__", record_route)
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    with patch.dict("os.environ"):
        _load_env_file()
        save_setup({}, _SERVICES[service], url, "test-model", "test-only")
        config = resolve_config(service, None, settings=load_settings())
        assert await _request(config, stream=True) == 401
    assert seen == [expected_proxy]
