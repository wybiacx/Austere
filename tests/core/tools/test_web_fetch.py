from __future__ import annotations

import importlib

import httpx
import pytest

from austere.core.tools.contracts.result import (
    ToolResult,
)
from tests.helpers.web_fetch import _install_fake_web_fetch_client, _web_response

web_fetch_module = importlib.import_module("austere.core.tools.implementations.web.web_fetch")


def _web_fetch_text(*args, **kwargs) -> str:
    result = web_fetch_module.fetch_text(*args, **kwargs)
    assert isinstance(result, ToolResult)
    return result.text


class _SteppingClock:
    """Fake time.monotonic advancing by a fixed step on every call."""

    def __init__(self, step: float):
        self.step = step
        self.now = -step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


class _DrippingResponse:
    """Response whose body arrives in many chunks, each under the read timeout."""

    status_code = 200
    reason_phrase = "OK"

    def __init__(self, url: str, chunks: list[bytes]):
        self.url = url
        self.headers = {"content-type": "text/plain"}
        self._chunks = chunks

    def iter_bytes(self):
        yield from self._chunks


@pytest.mark.parametrize(
    ("url", "error"),
    [
        (None, "url must be a string"),
        ("", "url is required"),
        ("   ", "url is required"),
        ("file:///tmp/x", "url must use http or https"),
        ("ftp://localhost/x", "url must use http or https"),
        ("https:///docs", "url must include a host"),
        ("https://./docs", "url must include a host"),
        ("http://u:p@localhost/docs", "url must not include credentials"),
        ("https://u:p@example.com/docs", "url must not include credentials"),
        ("https://example.com/" + "x" * 2000, "url exceeds 2000 characters"),
    ],
)
def test_web_fetch_rejects_invalid_urls_before_request(monkeypatch, url, error):
    _install_fake_web_fetch_client(monkeypatch, lambda *args: pytest.fail("invalid URL reached HTTP client"))

    assert _web_fetch_text(url) == f"Error: {error}"


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1:3000",
        "[::1]:3000",
        "[::ffff:127.0.0.1]",
        "localhost",
        "app.localhost",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.1.1",
        "[fc00::1]",
        "[fe80::1]",
        "0.0.0.0",
        "[::]",
        "100.64.0.1",
        "100.127.255.254",
        "192.0.2.1",
        "198.51.100.1",
        "203.0.113.1",
        "224.0.0.1",
        "[ff02::1]",
        "127.1",
        "192.168.1",
        "0x7f.1",
        "2130706433",
        "printer",
        "service.local",
        "service.home.arpa",
        "v1.2.example.com",
        "100.128.0.1",
    ],
)
def test_web_fetch_delegates_hosts_to_http_client_without_scheme_rewrite(monkeypatch, scheme, host):
    calls = []

    def handler(method, url, follow_redirects):
        calls.append(url)
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"ok")

    _install_fake_web_fetch_client(monkeypatch, handler)
    url = f"{scheme}://{host}/docs"

    assert "[Content]\nok" in _web_fetch_text(url)
    assert calls == [url]


def test_web_fetch_delegates_nonstandard_ipv4_rejection_to_http_client(monkeypatch):
    calls = []

    def handler(method, url, follow_redirects):
        calls.append(url)
        # httpx rejects this spelling while constructing the request URL.
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"ok")

    _install_fake_web_fetch_client(monkeypatch, handler)
    url = "http://0300.0250.0001.0001/docs"
    result = web_fetch_module.fetch_text(url)

    assert calls == [url]
    assert result.status == "error"
    assert result.text.startswith("Error: web fetch failed: Invalid IPv4 address:")


def test_web_fetch_filters_html_noise(monkeypatch):
    html = b"""
    <html>
      <head><style>.x { display: none; }</style><script>secret()</script></head>
      <body>
        <header>Global nav</header>
        <main>
          <h1>Title</h1>
          <p>Useful paragraph.</p>
          <p><a href="https://example.com/more">More info</a></p>
          <nav>Skip this nav</nav>
          <ul><li>First item</li><li hidden>Hidden item</li></ul>
          <table><tr><th>Name</th><th>Value</th></tr><tr><td>alpha</td><td>1</td></tr></table>
          <pre><code>print("ok")</code></pre>
          <p aria-hidden="true">Hidden paragraph</p>
        </main>
        <footer>Footer links</footer>
      </body>
    </html>
    """
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/html; charset=utf-8"},
            content=html,
        ),
    )

    result = _web_fetch_text("https://example.com/article")

    assert "Status: 200" in result
    assert "Extractor: html_markdown" in result
    assert "# Title" in result
    assert "Useful paragraph." in result
    assert "[More info](https://example.com/more)" in result
    assert "First item" in result
    assert "alpha" in result
    assert 'print("ok")' in result
    assert "secret" not in result
    assert "Global nav" not in result
    assert "Skip this nav" not in result
    assert "Footer links" not in result
    assert "Hidden paragraph" not in result
    assert "Hidden item" not in result


def test_web_fetch_handles_hidden_parent_subtree(monkeypatch):
    html = b"""
    <html>
      <body>
        <div hidden>
          <button><span>Hidden menu item</span></button>
        </div>
        <section aria-hidden="true">
          <p>Hidden panel text</p>
        </section>
        <main><p>Visible repository text.</p></main>
      </body>
    </html>
    """
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/html; charset=utf-8"},
            content=html,
        ),
    )

    result = _web_fetch_text("https://example.com/hidden")

    assert "Visible repository text." in result
    assert "Hidden menu item" not in result
    assert "Hidden panel text" not in result
    assert "web fetch failed" not in result


def test_web_fetch_formats_json_and_plain_text(monkeypatch):
    def handler(method, url, follow_redirects):
        if url.endswith("/json"):
            return _web_response(
                method,
                url,
                headers={"content-type": "application/json"},
                content=b'{"b": 2, "a": 1}',
            )
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"hello\n\nworld")

    _install_fake_web_fetch_client(monkeypatch, handler)

    json_result = _web_fetch_text("https://example.com/json")
    text_result = _web_fetch_text("https://example.com/text")

    assert "Extractor: json" in json_result
    assert "[Content]\n```json" in json_result
    assert '"a": 1' in json_result
    assert '"b": 2' in json_result
    assert "Extractor: text" in text_result
    assert "[Content]\nhello\n\nworld" in text_result


def test_web_fetch_truncates_only_extracted_content(monkeypatch):
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/plain"},
            content=b"abcdefghijklmnopqrstuvwxyz",
        ),
    )

    result = _web_fetch_text("https://example.com/long", max_chars=5)

    assert "Raw-Truncated:" not in result
    assert "Raw-Bytes-Read:" not in result
    assert "Content-Truncated: true" in result
    assert result.endswith("abcde")

    untruncated = _web_fetch_text("https://example.com/long", max_chars=100)
    assert "Content-Truncated: false" in untruncated


def test_web_fetch_rejects_responses_over_internal_size_limit(monkeypatch):
    chunk = b"x" * (web_fetch_module._MAX_RESPONSE_BYTES + 1)
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/plain"},
            content=chunk,
        ),
    )

    result = _web_fetch_text("https://example.com/raw", max_chars=20_000)

    assert result == (
        f"Error: response exceeds web_fetch maximum response size ({web_fetch_module._MAX_RESPONSE_BYTES} bytes)"
    )
    assert "[Content]" not in result


def test_web_fetch_short_html_notice(monkeypatch):
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/html; charset=utf-8"},
            content=b"<html><head><title>Only title</title></head><body></body></html>",
        ),
    )

    result = _web_fetch_text("https://example.com/app")

    assert "Notice: Only a small amount of Markdown was extracted" in result


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ("file:///tmp/x", "url must use http or https"),
        ("http://u:p@example.com/internal", "url must not include credentials"),
    ],
)
def test_web_fetch_revalidates_redirect_targets(monkeypatch, target, error):
    calls = []

    def handler(method, url, follow_redirects):
        calls.append(url)
        return _web_response(method, url, status=302, headers={"location": target})

    _install_fake_web_fetch_client(monkeypatch, handler)

    result = _web_fetch_text("https://example.com/redirect")

    assert result == f"Error: {error}"
    assert calls == ["https://example.com/redirect"]


@pytest.mark.parametrize(
    ("source", "location", "target"),
    [
        ("http://127.0.0.1:3000/start", "/final", "http://127.0.0.1:3000/final"),
        ("https://example.com/start", "/final", "https://example.com/final"),
        ("http://localhost/start", "https://localhost/final", "https://localhost/final"),
        ("https://localhost/start", "http://localhost/final", "http://localhost/final"),
        ("http://localhost:3000/start", "http://localhost:8080/final", "http://localhost:8080/final"),
        ("http://example.com/start", "http://EXAMPLE.com./final", "http://EXAMPLE.com./final"),
    ],
)
def test_web_fetch_follows_same_host_redirects_without_scheme_rewrite(monkeypatch, source, location, target):
    calls: list[str] = []

    def handler(method, url, follow_redirects):
        calls.append(url)
        if url == source:
            return _web_response(method, url, status=302, headers={"location": location})
        if url == target:
            return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"done")
        return _web_response(method, url, status=500)

    _install_fake_web_fetch_client(monkeypatch, handler)

    result = _web_fetch_text(source)

    assert calls == [source, target]
    assert f"URL: {source}" in result
    assert f"Final URL: {httpx.URL(target)}" in result
    assert "[Content]\ndone" in result


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("https://example.com/start", "https://other.example/final"),
        ("https://example.com/start", "http://127.0.0.1/internal"),
        ("http://localhost:3000/start", "http://127.0.0.1:3000/final"),
    ],
)
def test_web_fetch_cross_host_redirect_requires_explicit_fetch(monkeypatch, source, target):
    calls: list[str] = []

    def handler(method, url, follow_redirects):
        calls.append(url)
        return _web_response(method, url, status=302, headers={"location": target})

    _install_fake_web_fetch_client(monkeypatch, handler)

    result = _web_fetch_text(source)

    assert calls == [source]
    assert result.startswith("Error: cross-host redirect requires explicit fetch")
    assert f"Redirect-To: {target}" in result


def test_web_fetch_slow_drip_body_hits_total_deadline(monkeypatch):
    # timeout=10 -> total deadline 30s. Each monotonic() call advances 12s:
    # deadline base, redirect-loop check, then the per-chunk checks cross 30s
    # before the byte limit does — exactly the slow-drip scenario the per-read
    # httpx timeout never catches.
    monkeypatch.setattr(web_fetch_module.time, "monotonic", _SteppingClock(step=12.0))
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _DrippingResponse(url, [b"x"] * 10),
    )

    result = web_fetch_module.fetch_text("https://example.com/slow")

    assert result.status == "timeout"
    assert "total time limit" in result.text


def test_web_fetch_redirect_chain_hits_total_deadline(monkeypatch):
    monkeypatch.setattr(web_fetch_module.time, "monotonic", _SteppingClock(step=12.0))

    def handler(method, url, follow_redirects):
        return _web_response(method, url, status=302, headers={"location": "/again"})

    _install_fake_web_fetch_client(monkeypatch, handler)

    result = web_fetch_module.fetch_text("https://example.com/start")

    assert result.status == "timeout"
    assert "total time limit" in result.text


def test_web_fetch_caps_html_parse_input(monkeypatch):
    monkeypatch.setattr(web_fetch_module, "_MAX_HTML_PARSE_CHARS", 100)
    html = "<html><body><p>" + "keep " * 40 + "</p></body></html>"
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/html"},
            content=html.encode(),
        ),
    )

    result = web_fetch_module.fetch_text("https://example.com/huge")

    assert result.status == "ok"
    assert "Source HTML truncated to 100 characters before extraction." in result.text
    assert "keep" in result.text


def test_web_fetch_reports_http_network_and_binary_errors(monkeypatch):
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            status=404,
            headers={"content-type": "text/plain"},
            content=b"missing",
        ),
    )
    assert _web_fetch_text("https://example.com/missing").startswith("Error: web fetch returned HTTP 404")

    def binary_handler(method, url, follow_redirects):
        return _web_response(method, url, headers={"content-type": "application/octet-stream"}, content=b"\x00\x01")

    _install_fake_web_fetch_client(monkeypatch, binary_handler)
    assert "unsupported or binary content type" in _web_fetch_text("https://example.com/file")

    def failing_client(headers, timeout):
        request = httpx.Request("GET", "https://example.com/fail")
        raise httpx.ConnectError("boom", request=request)

    monkeypatch.setattr(web_fetch_module.httpx, "Client", failing_client)
    assert _web_fetch_text("https://example.com/fail").startswith("Error: web fetch failed: boom")


def test_web_fetch_large_error_response_preserves_http_status(monkeypatch):
    content = b"x" * (web_fetch_module._MAX_RESPONSE_BYTES + 1)
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            status=500,
            headers={"content-type": "text/plain", "content-length": str(len(content))},
            content=content,
        ),
    )

    result = _web_fetch_text("https://example.com/error")

    assert result.startswith("Error: web fetch returned HTTP 500")
    assert "response exceeds web_fetch maximum response size" not in result


def test_web_fetch_large_unfollowed_redirect_response_preserves_redirect_status(monkeypatch):
    content = b"x" * (web_fetch_module._MAX_RESPONSE_BYTES + 1)
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            status=302,
            headers={
                "content-type": "text/html",
                "content-length": str(len(content)),
                "location": "/next",
            },
            content=content,
        ),
    )

    result = _web_fetch_text("https://example.com/start", follow_redirects=False)

    assert result.startswith("Error: web fetch returned HTTP 302")
    assert "Redirect-To: see response Location header" in result
    assert "response exceeds web_fetch maximum response size" not in result
