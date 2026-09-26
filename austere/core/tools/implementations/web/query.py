from __future__ import annotations

import asyncio
import inspect
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from austere.core.llm.base import BaseLLM
from austere.core.persistence.web_pages import WebPage, WebPageStore, digest
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.execution_context import get_tool_execution_context
from austere.core.tools.implementations.web import web_fetch as fetch
from austere.core.tools.implementations.web.reader import WebReader

DEFAULT_WEB_FETCH_TIMEOUT = 180.0


def normalize_url(url: str) -> str:
    _, request = fetch._validate_url_input(url)
    parsed = urlparse(request)
    host = (parsed.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    default_port = 80 if parsed.scheme == "http" else 443
    if port is not None and port != default_port:
        host += f":{port}"
    return parsed._replace(netloc=host, path=parsed.path or "/", fragment="").geturl()


class _CachedPage(Exception):
    def __init__(self, page: WebPage):
        self.page = page


class WebFetchService:
    def __init__(
        self,
        *,
        store: WebPageStore | None = None,
        llm_factory: Callable[[], BaseLLM] | None = None,
        current_run_id: Callable[[], str] | None = None,
        timeout_seconds: float = DEFAULT_WEB_FETCH_TIMEOUT,
        retry_delays: tuple[float, ...] | Callable[[], tuple[float, ...] | None] | None = None,
    ):
        self.store = store if store is not None else WebPageStore(None)
        self.llm_factory = llm_factory
        self.current_run_id = current_run_id or (lambda: "standalone")
        self.timeout_seconds = timeout_seconds
        self.retry_delays = retry_delays

    async def web_fetch(self, query: str, url: str) -> ToolResult:
        started = time.monotonic()
        deadline = started + self.timeout_seconds
        canceled = threading.Event()
        llm = None
        page = None
        hit = False
        try:
            if not isinstance(query, str) or not query.strip():
                raise ValueError("query must be a non-empty self-contained question")
            canonical = normalize_url(url)
            context = get_tool_execution_context()
            run_id = context.run_id if context is not None else self.current_run_id()
            if self.llm_factory is None:
                raise ValueError("web_fetch requires an injected reading model factory")
            # Capture the client/config before the first await; no runtime state
            # is consulted again by this invocation, even during run/model changes.
            retry_delays = self.retry_delays() if callable(self.retry_delays) else self.retry_delays
            llm = self.llm_factory()
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                page, hit = await asyncio.to_thread(self._acquire, run_id, url.strip(), canonical, deadline, canceled)
            reading = await WebReader(llm, retry_delays=retry_delays).read(query.strip(), page, deadline=deadline)
            answer = reading.answer
            limitation = " ".join(part for part in (page.notice, reading.limitation) if part)
            if answer and not reading.complete:
                limitation = f"Only part of the source was read. {limitation}".strip()
            metadata = {
                "query": query,
                "url": url,
                "final_url": page.final_url,
                "fetched_at": page.fetched_at,
                "cache_hit": hit,
                "source_uri": page.uri,
                "partial": not reading.complete or bool(reading.limitation) or page.source_truncated,
                "limitation": limitation,
                "model": llm.model_name,
                "calls": reading.calls,
                "usage": asdict(reading.usage),
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
            status = "ok" if answer else ("timeout" if reading.timed_out else "error")
            text = f"{answer or 'No answer was produced.'}\n\nSource: {page.final_url}"
            if limitation:
                text = f"Note: {limitation}\n\n{text}"
            return ToolResult(
                status=status,
                text=text,
                error=limitation if status != "ok" else None,
                display_metadata={"web_fetch": metadata},
            )
        except asyncio.CancelledError:
            canceled.set()
            raise
        except (TimeoutError, httpx.TimeoutException, fetch._TotalDeadlineExceeded):
            canceled.set()
            return ToolResult(
                status="timeout",
                text="Error: web_fetch reached its time limit.",
                error="web_fetch timeout",
                display_metadata={
                    "web_fetch_error": {
                        "url": url,
                        "duration_ms": int((time.monotonic() - started) * 1000),
                        "reason": "web_fetch timeout",
                    }
                },
            )
        except Exception as exc:
            # Keep acquisition failures separate: web_fetch metadata triggers
            # answer persistence, which does not apply to these errors.
            return ToolResult(
                status="error",
                text=f"Error: web_fetch failed: {exc}",
                error=str(exc),
                display_metadata={
                    "web_fetch_error": {
                        "url": url,
                        "duration_ms": int((time.monotonic() - started) * 1000),
                        "reason": str(exc),
                    }
                },
            )
        finally:
            if llm is not None:
                close = getattr(llm, "close", None)
                if close is not None:
                    with suppress(Exception):
                        result = close()
                        if inspect.isawaitable(result):
                            await asyncio.wait_for(result, timeout=5)

    def _acquire(
        self,
        run_id: str,
        original: str,
        canonical: str,
        deadline: float,
        canceled: threading.Event,
    ) -> tuple[WebPage, bool]:
        lock = self.store.fetch_lock(run_id)
        while not lock.acquire(timeout=0.05):
            self._check_active(deadline, canceled)
        try:
            self._check_active(deadline, canceled)
            cached = self.store.lookup(run_id, canonical)
            if cached is not None:
                return cached, True
            visited: list[str] = []

            def before_request(url: str) -> None:
                self._check_active(deadline, canceled)
                key = normalize_url(url)
                visited.append(key)
                cached = self.store.lookup(run_id, key)
                if cached is not None:
                    raise _CachedPage(cached)

            try:
                fetched = fetch._fetch(
                    original_url=original,
                    request_url=canonical,
                    timeout=fetch._DEFAULT_TIMEOUT_SECONDS,
                    follow_redirects=True,
                    deadline=min(deadline, time.monotonic() + fetch._total_timeout(fetch._DEFAULT_TIMEOUT_SECONDS)),
                    before_request=before_request,
                )
            except _CachedPage as found:
                self._check_active(deadline, canceled)
                self.store.add_aliases(run_id, found.page, visited)
                return found.page, True
            if not 200 <= fetched.status_code < 300:
                raise ValueError(fetch._format_http_error(fetched))
            self._check_active(deadline, canceled)
            extracted = fetch._extract_content(fetched, max_chars=fetch._MAX_RESPONSE_BYTES)
            text = extracted.full_text
            page = WebPage(
                page_id=digest(canonical.encode() + b"\0" + fetched.content + b"\0" + text.encode()),
                original_url=original,
                final_url=fetched.final_url,
                fetched_at=datetime.now(UTC).isoformat(),
                content_type=fetched.content_type,
                text=text,
                notice=extracted.notice,
                source_truncated="Source HTML truncated" in extracted.notice,
            )
            self._check_active(deadline, canceled)
            self.store.save(run_id, page, fetched.content, visited + [normalize_url(fetched.final_url)])
            return page, False
        finally:
            lock.release()

    @staticmethod
    def _check_active(deadline: float, canceled: threading.Event) -> None:
        if canceled.is_set() or time.monotonic() >= deadline:
            raise TimeoutError
