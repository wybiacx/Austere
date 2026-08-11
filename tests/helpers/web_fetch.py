from __future__ import annotations

import importlib

import httpx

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
