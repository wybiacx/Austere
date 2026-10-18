from __future__ import annotations

import importlib
import json

import httpx
import pytest

from austere.core.tools.implementations.web.deepseek_search import DeepSeekSearchBackend
from austere.core.tools.implementations.web.search import (
    DeepSeekSearchConfig,
    SearchResponse,
    SearchResult,
    TavilySearchConfig,
    format_search_response,
    redact_secrets,
    safe_request_error,
)
from austere.core.tools.implementations.web.web_search import TavilySearchBackend

web_search_module = importlib.import_module("austere.core.tools.implementations.web.web_search")


class _FakeTavilyClient:
    def __init__(self, payload=None, error: Exception | None = None):
        self.payload = payload if payload is not None else {"results": []}
        self.error = error
        self.calls: list[dict] = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.payload


def _deepseek_backend(handler, *, config: DeepSeekSearchConfig | None = None):
    requests: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    cfg = config if config is not None else DeepSeekSearchConfig(api_key="test-key", retry_delays=())
    backend = DeepSeekSearchBackend(
        cfg,
        transport=httpx.MockTransport(wrapped),
        sleep=lambda _: None,
    )
    return backend, requests


@pytest.fixture(autouse=True)
def _isolate_search_api_keys(monkeypatch):
    # resolve_search_api_key reads env first; without this a developer's real
    # key would override the inline test key and could appear in assertion output.
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)


def test_tavily_backend_uses_config_and_maps_results():
    client = _FakeTavilyClient(
        payload={
            "answer": "A",
            "results": [{"title": "T", "url": "https://example.com/", "content": "C"}],
        }
    )
    seen: dict = {}

    def factory(api_key, *, base_url, timeout):
        seen.update(api_key=api_key, base_url=base_url, timeout=timeout)
        return client

    backend = TavilySearchBackend(
        TavilySearchConfig(
            api_key="test-key",
            base_url="https://tavily.example.com",
            timeout_seconds=12,
            include_answer="advanced",
            search_depth="basic",
        ),
        client_factory=factory,
    )
    result = backend.search("q")

    assert result.status == "ok"
    assert "[Answer]\nA" in result.text
    assert "1. T\n   URL: https://example.com/\n   C" in result.text
    assert seen == {"api_key": "test-key", "base_url": "https://tavily.example.com", "timeout": 12}
    assert client.calls == [
        {"query": "q", "max_results": 5, "include_answer": "advanced", "search_depth": "basic"}
    ]


@pytest.mark.parametrize("value", [0, 0.5, 12.9, 121, 180, True, "60", None])
def test_tavily_config_rejects_unsupported_timeout(value):
    with pytest.raises(ValueError, match="integer between 1 and 120"):
        TavilySearchConfig(timeout_seconds=value)


def test_tavily_config_accepts_supported_timeout_values():
    assert TavilySearchConfig(timeout_seconds=1).timeout_seconds == 1
    assert TavilySearchConfig(timeout_seconds=60).timeout_seconds == 60
    assert TavilySearchConfig(timeout_seconds=120).timeout_seconds == 120
    assert TavilySearchConfig(timeout_seconds=60.0).timeout_seconds == 60


def test_tavily_backend_defaults_and_tool_overrides():
    client = _FakeTavilyClient(payload={"results": [{"title": "T", "url": "u", "content": "C"}]})
    backend = TavilySearchBackend(
        TavilySearchConfig(api_key="test-key", include_answer=False, search_depth="basic"),
        default_max_results=3,
        client_factory=lambda *args, **kwargs: client,
    )

    backend.search("q")
    assert client.calls[-1]["max_results"] == 3
    assert client.calls[-1]["include_answer"] is False
    assert client.calls[-1]["search_depth"] == "basic"

    backend.search("q", max_results=50, include_answer="advanced", search_depth="advanced")
    assert client.calls[-1]["max_results"] == 10
    assert client.calls[-1]["include_answer"] == "advanced"
    assert client.calls[-1]["search_depth"] == "advanced"


def test_tavily_backend_missing_key_names_env_var(monkeypatch):
    monkeypatch.delenv("AUSTERE_MISSING_TAVILY_KEY", raising=False)

    def fail_factory(*args, **kwargs):
        raise AssertionError("client must not be created without a key")

    backend = TavilySearchBackend(
        TavilySearchConfig(api_key_env="AUSTERE_MISSING_TAVILY_KEY"),
        client_factory=fail_factory,
    )
    result = backend.search("q")

    assert result.status == "error"
    assert "AUSTERE_MISSING_TAVILY_KEY" in result.text
    assert "not found in environment" in result.text


def test_tavily_backend_client_error_is_returned():
    backend = TavilySearchBackend(
        TavilySearchConfig(api_key="test-key"),
        client_factory=lambda *args, **kwargs: _FakeTavilyClient(error=RuntimeError("boom")),
    )
    result = backend.search("q")

    assert result.status == "error"
    assert "web search failed" in result.text
    assert "RuntimeError" in result.text
    assert "boom" not in result.text


def test_tavily_backend_hides_transport_exception_text():
    class LocalProtocolError(Exception):
        pass

    fake_key = "sk-fake-tavily-key\n"

    def factory(*args, **kwargs):
        raise LocalProtocolError(f"Illegal header value b'Bearer {fake_key}'")

    backend = TavilySearchBackend(
        TavilySearchConfig(api_key=fake_key),
        client_factory=factory,
    )
    result = backend.search("q")

    assert result.status == "error"
    assert fake_key not in result.text
    assert fake_key not in (result.error or "")
    assert "LocalProtocolError" in result.text


def test_safe_request_error_never_includes_exception_text():
    class LocalProtocolError(Exception):
        pass

    message = safe_request_error("web search failed", LocalProtocolError("Bearer sk-fake-secret"))

    assert "sk-fake-secret" not in message
    assert "LocalProtocolError" in message
    assert "request headers were rejected" in message


def test_tavily_backend_empty_and_invalid_payload():
    empty = TavilySearchBackend(
        TavilySearchConfig(api_key="test-key"),
        client_factory=lambda *args, **kwargs: _FakeTavilyClient(payload={"results": []}),
    )
    result = empty.search("q")
    assert result.status == "ok"
    assert result.text == "No results found."

    invalid = TavilySearchBackend(
        TavilySearchConfig(api_key="test-key"),
        client_factory=lambda *args, **kwargs: _FakeTavilyClient(payload={"results": "bad"}),
    )
    result = invalid.search("q")
    assert result.status == "error"
    assert "non-list 'results' field" in result.text


@pytest.mark.parametrize("query", ["", "   "])
def test_tavily_backend_requires_query(query):
    backend = TavilySearchBackend(
        TavilySearchConfig(api_key="test-key"),
        client_factory=lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("client must not be created for an invalid query")
        ),
    )
    result = backend.search(query)
    assert result.status == "error"
    assert result.text == "Error: query is required"


def test_tavily_backend_rejects_long_query():
    backend = TavilySearchBackend(
        TavilySearchConfig(api_key="test-key"),
        client_factory=lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("client must not be created for an invalid query")
        ),
    )
    result = backend.search("x" * 501)
    assert result.status == "error"
    assert "500" in result.text


def test_web_search_wrapper_preserves_string_return(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")
    payload = {"answer": "A", "results": [{"title": "T", "url": "https://example.com/", "content": "C"}]}
    monkeypatch.setattr(web_search_module, "_get_tavily_client", lambda *args, **kwargs: _FakeTavilyClient(payload))

    text = web_search_module.web_search("q")

    assert isinstance(text, str)
    assert "[Answer]\nA" in text
    assert "[Results]" in text


def test_deepseek_backend_request_and_mapping():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Title\nwith newline",
                        "url": "https://example.com/a",
                        "summary": "Summary line one\n1. not a result",
                        "snippet": "short",
                        "date": "2026-06-01T00:00:00+00:00",
                        "authority": 3,
                    }
                ]
            },
        )

    backend, requests = _deepseek_backend(handler)
    result = backend.search("hello", max_results=5)

    assert result.status == "ok"
    assert "[Answer]" not in result.text
    assert "[Results]" in result.text
    assert "1. Title with newline" in result.text
    assert "URL: https://example.com/a" in result.text
    assert "Summary line one 1. not a result" in result.text
    assert "Date: 2026-06-01T00:00:00+00:00" in result.text
    assert "Authority: 3" in result.text

    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.deepseek.com/v1/tools/search"
    assert request.headers["authorization"] == "Bearer test-key"
    assert json.loads(request.content) == {"query": "hello", "count": 5}


def test_deepseek_backend_empty_results():
    backend, _ = _deepseek_backend(lambda request: httpx.Response(200, json={"results": []}))
    result = backend.search("q")
    assert result.status == "ok"
    assert result.text == "No results found."


def test_deepseek_backend_retries_429_then_succeeds():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(
            200,
            json={"results": [{"title": "ok", "url": "https://example.com/", "summary": "s"}]},
        )

    backend, requests = _deepseek_backend(
        handler,
        config=DeepSeekSearchConfig(api_key="test-key", retry_delays=(0.0,)),
    )
    result = backend.search("q")

    assert result.status == "ok"
    assert len(requests) == 2


def test_deepseek_backend_does_not_retry_402():
    backend, requests = _deepseek_backend(
        lambda request: httpx.Response(402, json={"error": {"message": "insufficient balance"}}),
        config=DeepSeekSearchConfig(api_key="test-key", retry_delays=(0.0, 0.0)),
    )
    result = backend.search("q")

    assert result.status == "error"
    assert len(requests) == 1
    assert "402" in result.text
    assert "insufficient balance" in result.text
    assert "test-key" not in result.text


def test_deepseek_backend_exhausts_retries_on_500():
    backend, requests = _deepseek_backend(
        lambda request: httpx.Response(500, json={"error": {"message": "internal"}}),
        config=DeepSeekSearchConfig(api_key="test-key", retry_delays=(0.0, 0.0)),
    )
    result = backend.search("q")

    assert result.status == "error"
    assert len(requests) == 3
    assert "500" in result.text


def test_deepseek_backend_transport_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    backend, requests = _deepseek_backend(handler)
    result = backend.search("q")

    assert result.status == "error"
    assert len(requests) == 1
    assert "ConnectError" in result.text
    assert "boom" not in result.text


def test_deepseek_backend_hides_transport_exception_text():
    class LocalProtocolError(Exception):
        pass

    fake_key = "sk-fake-deepseek-key\n"

    def handler(request: httpx.Request) -> httpx.Response:
        raise LocalProtocolError(f"Illegal header value b'Bearer {fake_key}'")

    backend, _ = _deepseek_backend(
        handler,
        config=DeepSeekSearchConfig(api_key=fake_key, retry_delays=()),
    )
    result = backend.search("q")

    assert result.status == "error"
    assert fake_key not in result.text
    assert fake_key not in (result.error or "")
    assert "LocalProtocolError" in result.text


def test_deepseek_backend_redacts_server_error_body():
    fake_key = "sk-fake-server-body-key"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            402,
            json={"error": {"message": f"bad Authorization: Bearer {fake_key}"}},
        )

    backend, _ = _deepseek_backend(
        handler,
        config=DeepSeekSearchConfig(api_key=fake_key, retry_delays=()),
    )
    result = backend.search("q")

    assert result.status == "error"
    assert fake_key not in result.text
    assert fake_key not in (result.error or "")
    assert "[redacted]" in result.text
    assert "402" in result.text


def test_deepseek_backend_query_limit():
    backend, requests = _deepseek_backend(lambda request: httpx.Response(200, json={"results": []}))

    too_long = backend.search("x" * 129)
    assert too_long.status == "error"
    assert "128" in too_long.text
    assert requests == []

    exact = backend.search("x" * 128)
    assert exact.status == "ok"
    assert len(requests) == 1


def test_deepseek_backend_missing_key_names_env_var(monkeypatch):
    monkeypatch.delenv("AUSTERE_MISSING_DEEPSEEK_KEY", raising=False)
    backend = DeepSeekSearchBackend(
        DeepSeekSearchConfig(api_key_env="AUSTERE_MISSING_DEEPSEEK_KEY", retry_delays=()),
        transport=httpx.MockTransport(lambda request: (_ for _ in ()).throw(AssertionError("no request"))),
    )
    result = backend.search("q")

    assert result.status == "error"
    assert "AUSTERE_MISSING_DEEPSEEK_KEY" in result.text
    assert "not found in environment" in result.text


def test_deepseek_backend_unexpected_response():
    backend, _ = _deepseek_backend(
        lambda request: httpx.Response(200, content=b"not json", headers={"content-type": "application/json"})
    )
    result = backend.search("q")

    assert result.status == "error"
    assert "unexpected response" in result.text


def test_deepseek_backend_joins_base_url():
    backend, requests = _deepseek_backend(
        lambda request: httpx.Response(200, json={"results": []}),
        config=DeepSeekSearchConfig(api_key="test-key", base_url="https://example.com/v1/", retry_delays=()),
    )
    backend.search("q")

    assert str(requests[0].url) == "https://example.com/v1/tools/search"


def test_redact_secrets_removes_bearer_and_key_fields():
    key = "sk-fake-redaction-key"
    text = f"Illegal header value b'Bearer {key}\\n' and api_key={key}"

    redacted = redact_secrets(text, (key,))

    assert key not in redacted
    assert "[redacted]" in redacted


def test_format_search_response_sections():
    text = format_search_response(
        SearchResponse(
            answer="A",
            results=[SearchResult(title="T", url="https://example.com/", text="C")],
        )
    )

    assert text == "[Answer]\nA\n\n[Results]\n1. T\n   URL: https://example.com/\n   C"


def test_format_search_response_without_answer():
    text = format_search_response(
        SearchResponse(results=[SearchResult(title="T", url="https://example.com/", text="C")])
    )
    assert "[Answer]" not in text
    assert text.startswith("[Results]\n1. T")


def test_format_search_response_empty():
    assert format_search_response(SearchResponse()) == "No results found."


def test_format_search_response_unknown_authority():
    text = format_search_response(
        SearchResponse(
            results=[
                SearchResult(
                    title="T",
                    url="https://example.com/",
                    text="C",
                    date="2026-06-01T00:00:00+00:00",
                    authority=-1,
                )
            ]
        )
    )
    assert "Date: 2026-06-01T00:00:00+00:00" in text
    assert "Authority: unknown" in text
