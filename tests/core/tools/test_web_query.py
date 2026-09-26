from __future__ import annotations

import asyncio
import threading

import pytest

from austere.core.persistence.web_pages import WebPage, WebPageStore, digest
from austere.core.tools.implementations.web.provider import build_web_provider
from austere.core.tools.implementations.web.query import WebFetchService, normalize_url
from tests.helpers.web_fetch import FakeWebReader, _install_fake_web_fetch_client, _web_response


def _service(tmp_path, *, factory=None, store=None, run="run_a", timeout=180):
    return WebFetchService(
        store=store or WebPageStore(tmp_path),
        llm_factory=factory or FakeWebReader,
        current_run_id=lambda: run,
        timeout_seconds=timeout,
        retry_delays=(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure, status, text, reason",
    [
        (
            RuntimeError("connection refused"),
            "error",
            "Error: web_fetch failed: connection refused",
            "connection refused",
        ),
        (TimeoutError(), "timeout", "Error: web_fetch reached its time limit.", "web_fetch timeout"),
    ],
)
async def test_acquisition_failure_preserves_text_and_adds_display_metadata(
    tmp_path, monkeypatch, failure, status, text, reason
):
    def fail(*args):
        raise failure

    monkeypatch.setattr(WebFetchService, "_acquire", fail)
    result = await _service(tmp_path).web_fetch("Read", "https://example.com/")
    assert result.status == status
    assert result.text == text
    assert result.error == reason
    assert "web_fetch" not in result.display_metadata
    meta = result.display_metadata["web_fetch_error"]
    assert meta["url"] == "https://example.com/"
    assert meta["reason"] == reason
    assert meta["duration_ms"] >= 0


@pytest.mark.asyncio
async def test_cached_questions_resume_isolation_and_materials(tmp_path, monkeypatch):
    requests = []
    readers = []

    def http(method, url, follow_redirects):
        requests.append(url)
        return _web_response(
            method,
            url,
            headers={"content-type": "text/html"},
            content=b'<h1>Policy</h1><p>Allowed only on Tuesday.</p><a href="/terms">Terms</a>',
        )

    def factory():
        reader = FakeWebReader()
        readers.append(reader)
        return reader

    _install_fake_web_fetch_client(monkeypatch, http)
    service = _service(tmp_path, factory=factory)
    first = await service.web_fetch("What is allowed?", "https://EXAMPLE.com/policy#first")
    second = await service.web_fetch("What are the conditions?", "https://example.com:443/policy#second")
    resumed = _service(tmp_path, factory=factory)
    third = await resumed.web_fetch("Summarize.", "https://example.com/policy")
    assert all(result.status == "ok" for result in (first, second, third))
    assert len(requests) == 1
    assert first.display_metadata["web_fetch"]["cache_hit"] is False
    assert second.display_metadata["web_fetch"]["cache_hit"] is True
    page = service.store.lookup("run_a", "https://example.com/policy")
    assert "https://example.com/terms" in page.text
    assert service.store.resolve_path("run_a", page.page_id + ".raw").read_bytes().startswith(b"<h1>")
    assert all(reader.closed for reader in readers)
    assert all(len(reader.requests) == 1 for reader in readers)
    for reader in readers:
        messages, kwargs = reader.requests[0]
        assert [message.role for message in messages] == ["system", "user"]
        assert kwargs == {}
    await _service(tmp_path, run="run_b").web_fetch("Summarize.", "https://example.com/policy")
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_concurrent_same_page_has_one_download(tmp_path, monkeypatch):
    calls = []
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: (
            calls.append(url) or _web_response(method, url, headers={"content-type": "text/plain"}, content=b"Fact.")
        ),
    )
    service = _service(tmp_path)
    results = await asyncio.gather(*(service.web_fetch(f"Question {i}", "https://example.com/page") for i in range(8)))
    assert all(result.status == "ok" for result in results)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cached_target", [False, True])
@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("https://example.com/start", "https://example.com/target"),
        ("http://localhost:3000/start", "https://localhost:8443/target"),
        ("https://localhost:8443/start", "http://localhost:3000/target"),
    ],
)
async def test_observed_redirect_creates_alias_with_or_without_cached_target(
    tmp_path, monkeypatch, source, target, cached_target
):
    requests = []

    def http(method, url, follow_redirects):
        requests.append(url)
        if url == source:
            return _web_response(method, url, 302, {"location": target})
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"Final fact")

    _install_fake_web_fetch_client(monkeypatch, http)
    service = _service(tmp_path)
    if cached_target:
        assert (await service.web_fetch("Read", target)).status == "ok"
    redirected = await service.web_fetch("Read", source)
    assert redirected.status == "ok"
    assert redirected.display_metadata["web_fetch"]["cache_hit"] is cached_target
    assert redirected.display_metadata["web_fetch"]["final_url"] == target
    for url in (source, target):
        cached = await service.web_fetch("Read again", url)
        assert cached.status == "ok"
        assert cached.display_metadata["web_fetch"]["cache_hit"]
    assert requests == ([target, source] if cached_target else [source, target])
    assert service.store.lookup("run_a", source) == service.store.lookup("run_a", target)


@pytest.mark.asyncio
async def test_cross_host_redirect_cannot_alias_cached_target(tmp_path, monkeypatch):
    source = "http://localhost:3000/start"
    target = "http://127.0.0.1:3000/target"
    calls = []

    def http(method, url, follow_redirects):
        calls.append(url)
        if url == source:
            return _web_response(method, url, 302, {"location": target})
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"Fact")

    _install_fake_web_fetch_client(monkeypatch, http)
    service = _service(tmp_path)
    assert (await service.web_fetch("Read", target)).status == "ok"
    result = await service.web_fetch("Read", source)

    assert result.status == "error"
    assert "cross-host redirect requires explicit fetch" in result.text
    assert f"Redirect-To: {target}" in result.text
    assert calls == [target, source]
    assert service.store.lookup("run_a", source) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "urls",
    [
        ("http://127.0.0.1:3000/docs", "https://127.0.0.1:3000/docs"),
        ("http://localhost/docs", "http://localhost:443/docs"),
        ("https://localhost/docs", "https://localhost:80/docs"),
    ],
)
async def test_protocols_and_nondefault_ports_have_distinct_cached_materials(tmp_path, monkeypatch, urls):
    calls = []

    def http(method, url, follow_redirects):
        calls.append(url)
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=url.encode())

    _install_fake_web_fetch_client(monkeypatch, http)
    service = _service(tmp_path)
    for url in urls:
        result = await service.web_fetch("Read", url)
        assert result.status == "ok"
        assert result.display_metadata["web_fetch"]["cache_hit"] is False
        assert service.store.lookup("run_a", url).text == url

    resumed = _service(tmp_path)
    for url in urls:
        result = await resumed.web_fetch("Read again", url)
        assert result.status == "ok"
        assert result.display_metadata["web_fetch"]["cache_hit"] is True
        assert result.display_metadata["web_fetch"]["final_url"] == url
    assert calls == list(urls)


@pytest.mark.asyncio
async def test_legacy_https_material_survives_resume_without_becoming_http_cache_hit(tmp_path, monkeypatch):
    http_url = "http://example.com/docs"
    https_url = "https://example.com/docs"
    store = WebPageStore(tmp_path)
    legacy = WebPage(digest(b"legacy"), http_url, https_url, "now", "text/plain", "Legacy HTTPS content")
    store.save("run_a", legacy, b"Legacy HTTPS content", [https_url])
    calls = []

    def http(method, url, follow_redirects):
        calls.append(url)
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"New HTTP content")

    _install_fake_web_fetch_client(monkeypatch, http)
    resumed = _service(tmp_path)
    cached = await resumed.web_fetch("Read", https_url)
    fetched = await resumed.web_fetch("Read", http_url)

    assert cached.status == fetched.status == "ok"
    assert cached.display_metadata["web_fetch"]["cache_hit"] is True
    assert cached.display_metadata["web_fetch"]["source_uri"] == legacy.uri
    assert fetched.display_metadata["web_fetch"]["cache_hit"] is False
    assert calls == [http_url]
    assert resumed.store.lookup("run_a", https_url) == legacy
    assert resumed.store.lookup("run_a", http_url).text == "New HTTP content"
    assert resumed.store.resolve_path("run_a", legacy.page_id + ".md").read_text() == legacy.text
    assert resumed.store.resolve_path("run_a", legacy.page_id + ".raw").read_bytes() == b"Legacy HTTPS content"


@pytest.mark.asyncio
async def test_model_failure_keeps_material_and_invalid_query_never_fetches(tmp_path, monkeypatch):
    calls = []
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: (
            calls.append(url) or _web_response(method, url, headers={"content-type": "text/plain"}, content=b"Fact.")
        ),
    )
    service = _service(tmp_path, factory=lambda: FakeWebReader(answer=""))
    assert (await service.web_fetch(" ", "https://example.com")).status == "error"
    assert not calls
    failed = await service.web_fetch("Read", "https://example.com")
    assert failed.status == "error"
    assert "Source: https://example.com/" in failed.text
    service.llm_factory = FakeWebReader
    assert (await service.web_fetch("Read", "https://example.com")).status == "ok"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_http_failure_and_corrupt_cache_are_not_hits(tmp_path, monkeypatch):
    calls = []

    def http(method, url, follow_redirects):
        calls.append(url)
        return _web_response(
            method, url, status=503 if len(calls) == 1 else 200, headers={"content-type": "text/plain"}, content=b"Fact"
        )

    _install_fake_web_fetch_client(monkeypatch, http)
    service = _service(tmp_path)
    assert (await service.web_fetch("Read", "https://example.com/")).status == "error"
    assert service.store.lookup("run_a", "https://example.com/") is None
    assert (await service.web_fetch("Read", "https://example.com/")).status == "ok"
    page = service.store.lookup("run_a", "https://example.com/")
    service.store.resolve_path("run_a", page.page_id + ".md").write_text("corrupt")
    assert (await service.web_fetch("Read", "https://example.com/")).status == "ok"
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_user_cancel_during_read_keeps_cache_and_closes_client(tmp_path, monkeypatch):
    entered = asyncio.Event()

    class WaitingReader(FakeWebReader):
        async def generate_stream(self, *args, **kwargs):
            entered.set()
            await asyncio.Event().wait()
            yield  # pragma: no cover

    llm = WaitingReader()
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method, url, headers={"content-type": "text/plain"}, content=b"Fact"
        ),
    )
    service = _service(tmp_path, factory=lambda: llm)
    task = asyncio.create_task(service.web_fetch("Read", "https://example.com/"))
    await asyncio.wait_for(entered.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert llm.closed
    assert service.store.lookup("run_a", "https://example.com/") is not None


@pytest.mark.asyncio
async def test_cancel_download_does_not_publish_late_cache(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def http(method, url, follow_redirects):
        entered.set()
        release.wait(3)
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"Fact")

    _install_fake_web_fetch_client(monkeypatch, http)
    service = _service(tmp_path)
    task = asyncio.create_task(service.web_fetch("Read", "https://example.com/"))
    await asyncio.to_thread(entered.wait, 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    # Joining the acquisition lock guarantees the abandoned worker has settled.
    lock = service.store.fetch_lock("run_a")
    await asyncio.to_thread(lock.acquire)
    lock.release()
    assert service.store.lookup("run_a", "https://example.com/") is None


def test_query_schema_and_url_identity():
    definition = next(tool for tool in build_web_provider().list() if tool.name == "web_fetch")
    assert set(definition.schema["properties"]) == {"query", "url"}
    assert definition.schema["required"] == ["query", "url"]
    assert normalize_url("http://EXAMPLE.com/a?q=1#x") == "http://example.com/a?q=1"
    assert normalize_url("https://example.com/a?q=1&q=2") != normalize_url("https://example.com/a?q=2&q=1")
    assert normalize_url("https://example.com/a/") != normalize_url("https://example.com/a")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (" HTTP://EXAMPLE.com:80#fragment ", "http://example.com/"),
        ("https://EXAMPLE.com:443", "https://example.com/"),
        ("http://example.com:443", "http://example.com:443/"),
        ("https://example.com:80", "https://example.com:80/"),
        ("http://127.0.0.1:3000/docs", "http://127.0.0.1:3000/docs"),
        ("http://localhost:8080", "http://localhost:8080/"),
        ("http://[::1]:80#fragment", "http://[::1]/"),
        ("https://[::1]:443", "https://[::1]/"),
        ("http://[::1]:443", "http://[::1]:443/"),
        ("https://[::1]:80", "https://[::1]:80/"),
        ("http://[FC00::1]:3000/a?q=1&q=2#x", "http://[fc00::1]:3000/a?q=1&q=2"),
        ("http://printer", "http://printer/"),
    ],
)
def test_url_identity_preserves_protocol_and_normalizes_only_its_default_port(url, expected):
    assert normalize_url(url) == expected


@pytest.mark.asyncio
async def test_success_returns_answer_and_url_without_a_reading_report(tmp_path, monkeypatch):
    content = "A long paragraph. " * 120
    answer = "## Result\n\n| Item | Value |\n| --- | --- |\n| Price | 10 |"
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method, url, headers={"content-type": "text/plain"}, content=content.encode()
        ),
    )
    service = _service(tmp_path, factory=lambda: FakeWebReader(answer))
    first = await service.web_fetch("What is the price?", "https://example.com/")
    cached = await service.web_fetch("What is the price?", "https://example.com/")
    assert first.text == cached.text == answer + "\n\nSource: https://example.com/"
    page = service.store.lookup("run_a", "https://example.com/")
    assert page.text == content.strip()
    assert "\n" not in page.text  # No wrapping added to the persisted source.
    assert "answer" not in first.display_metadata["web_fetch"]
    assert "coverage" not in first.display_metadata["web_fetch"]


@pytest.mark.asyncio
async def test_partial_result_keeps_meaningful_limitations_without_line_ranges(tmp_path, monkeypatch):
    from austere.core.tools.implementations.web import reader

    monkeypatch.setattr(reader, "MAX_INPUT_TOKENS", 600)
    monkeypatch.setattr(reader, "MAX_SEGMENTS", 1)
    content = "\n".join("Relevant source facts. " * 10 for _ in range(200))
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method, url, headers={"content-type": "text/plain"}, content=content.encode()
        ),
    )
    result = await _service(tmp_path).web_fetch("Read", "https://example.com/")
    assert result.status == "ok"
    assert result.display_metadata["web_fetch"]["partial"]
    assert "Only part of the source was read." in result.text
    assert "The page reports a fact." in result.text
    assert "Source: https://example.com/" in result.text
    assert "[Evidence]" not in result.text
    assert "Coverage:" not in result.text
