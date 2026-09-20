from __future__ import annotations

import importlib

import httpx

from austere.core.llm.base import StreamChunk
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.messages import llm_message_text

web_fetch_module = importlib.import_module("austere.core.tools.implementations.web.web_fetch")


class _FakeHTTPXStream:
    def __init__(self, response: httpx.Response):
        self.response = response

    def __enter__(self):
        return self.response

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeHTTPXClient:
    def __init__(self, handler):
        self.handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def stream(self, method, url, follow_redirects=False):
        return _FakeHTTPXStream(self.handler(method, url, follow_redirects))


def _install_fake_web_fetch_client(monkeypatch, handler):
    monkeypatch.setattr(web_fetch_module.httpx, "Client", lambda headers, timeout: _FakeHTTPXClient(handler))


def _web_response(method: str, url: str, status: int = 200, headers=None, content: bytes = b"") -> httpx.Response:
    return httpx.Response(status, headers=headers or {}, content=content, request=httpx.Request(method, url))


class FakeWebReader:
    """Deterministic isolated reader used by tool and runtime integration tests."""

    def __init__(self, answer="The page reports a fact.", *, window=32_000, model="reader"):
        self.model_name = model
        self.capabilities = ModelCapabilities(context_window=window, max_output_tokens=4000)
        self.answer = answer
        self.requests = []
        self.closed = False
        self.kwargs = {}

    async def generate_stream(self, messages, tools=None, **kwargs):
        assert tools is None
        self.requests.append((messages, kwargs))
        text = self.answer(llm_message_text(messages[-1]), len(self.requests)) if callable(self.answer) else self.answer
        yield StreamChunk(delta_type="text", text=text)
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 20, "completion_tokens": 5}, finish_reason="stop")

    async def close(self):
        self.closed = True
