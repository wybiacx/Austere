from __future__ import annotations

import ipaddress
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, Comment
from markdownify import markdownify

from austere.core.tools.contracts.result import ToolResult, ToolResultOutput

_DEFAULT_MAX_CHARS = 20_000
_MAX_FETCH_CHARS = 100_000
_MAX_RESPONSE_BYTES = 10_000_000
_MAX_URL_CHARS = 2_000
_DEFAULT_TIMEOUT_SECONDS = 10.0
_MAX_TIMEOUT_SECONDS = 30.0
# The httpx timeout bounds each socket operation, not the whole call: a server
# that drips a chunk every few seconds never trips the read timeout, and each
# redirect hop gets the full budget again. The total deadline (derived from the
# per-operation timeout) is the wall-clock ceiling across all redirects, the
# body download, and extraction start.
_TOTAL_TIMEOUT_MULTIPLIER = 3.0
_MIN_TOTAL_TIMEOUT_SECONDS = 30.0
_MAX_TOTAL_TIMEOUT_SECONDS = 90.0
# BeautifulSoup (html.parser) + markdownify are pure Python; pathological
# multi-megabyte HTML can burn CPU for minutes with no way to interrupt it.
_MAX_HTML_PARSE_CHARS = 2_000_000
_MAX_REDIRECTS = 5
_USER_AGENT = "Austere web_fetch/2.0"
_NOISE_TAGS = frozenset(
    {
        "script",
        "style",
        "noscript",
        "svg",
        "canvas",
        "iframe",
        "nav",
        "footer",
        "header",
        "aside",
        "form",
    }
)
_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_JSON_TYPES = frozenset({"application/json"})
_TEXT_TYPES = frozenset(
    {
        "application/javascript",
        "application/xml",
        "application/rss+xml",
        "application/atom+xml",
        "application/x-javascript",
        "text/javascript",
        "text/xml",
    }
)
_SHORT_HTML_NOTICE_THRESHOLD = 500

WEB_FETCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Self-contained question to answer from this web page."},
        "url": {
            "type": "string",
            "description": "HTTP(S) page or text URL (max 2000 characters). Cached within the current run.",
        },
    },
    "required": ["query", "url"],
    "additionalProperties": False,
}


class _TotalDeadlineExceeded(Exception):
    pass


@dataclass(frozen=True)
class _FetchData:
    original_url: str
    request_url: str
    final_url: str
    status_code: int
    reason_phrase: str
    content_type: str
    content_length: str
    content: bytes


@dataclass(frozen=True)
class _ExtractedContent:
    text: str
    full_text: str
    extractor: str
    extracted_characters: int
    content_truncated: bool
    notice: str = ""


def fetch_text(
    url: str,
    max_chars: int = _DEFAULT_MAX_CHARS,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    follow_redirects: bool = True,
) -> ToolResult:
    try:
        original_url, request_url = _validate_url_input(url)
        max_chars = _clamp_int(max_chars, minimum=1, maximum=_MAX_FETCH_CHARS, name="max_chars")
        timeout = _clamp_float(timeout, minimum=1.0, maximum=_MAX_TIMEOUT_SECONDS, name="timeout")
        total_timeout = _total_timeout(timeout)
        deadline = time.monotonic() + total_timeout
        fetched = _fetch(
            original_url=original_url,
            request_url=request_url,
            timeout=timeout,
            follow_redirects=follow_redirects,
            deadline=deadline,
        )
        if not 200 <= fetched.status_code < 300:
            text = _format_http_error(fetched)
            return ToolResult(status="error", text=text, error=text)
        # Extraction cannot be interrupted once started; refuse to enter it
        # when the fetch already consumed the budget.
        _check_deadline(deadline)
        extracted = _extract_content(fetched, max_chars=max_chars)
    except ValueError as exc:
        text = f"Error: {exc}"
        return ToolResult(status="error", text=text, error=str(exc))
    except _TotalDeadlineExceeded:
        error = f"web fetch exceeded total time limit (~{total_timeout:.0f}s)"
        return ToolResult(status="timeout", text=f"Error: {error}", error=error)
    except httpx.TimeoutException:
        text = "Error: web fetch timed out"
        return ToolResult(status="timeout", text=text, error="web fetch timed out")
    except httpx.HTTPError as exc:
        text = f"Error: web fetch failed: {exc}"
        return ToolResult(status="error", text=text, error=str(exc))
    except Exception as exc:
        text = f"Error: web fetch failed: {exc}"
        return ToolResult(status="error", text=text, error=str(exc))

    return ToolResult(
        status="ok",
        text=_format_fetch_result(fetched, extracted),
        output=ToolResultOutput(
            full_text=extracted.full_text,
            source_truncated=extracted.content_truncated,
        ),
    )


def _validate_url_input(url: str) -> tuple[str, str]:
    if not isinstance(url, str):
        raise ValueError("url must be a string")
    original_url = url.strip()
    if not original_url:
        raise ValueError("url is required")
    if len(original_url) > _MAX_URL_CHARS:
        raise ValueError(f"url exceeds {_MAX_URL_CHARS} characters")
    request_url = _upgrade_http_url(original_url)
    _validate_fetch_url(request_url)
    return original_url, request_url


def _upgrade_http_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme == "http":
        return parsed._replace(scheme="https").geturl()
    return url


def _validate_fetch_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("url must use http or https")
    if not parsed.hostname:
        raise ValueError("url must include a host")
    if parsed.username or parsed.password:
        raise ValueError("url must not include credentials")
    host = parsed.hostname.rstrip(".").lower()
    if not host:
        raise ValueError("url must include a host")
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("localhost URLs are not allowed")
    _validate_host_policy(host)


def _validate_host_policy(host: str) -> None:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        _validate_domain_host(host)
        return
    if _is_disallowed_address(address):
        raise ValueError("host IP address is not allowed by web_fetch policy")


def _validate_domain_host(host: str) -> None:
    # Proxy-compatible mode intentionally does not pre-resolve ordinary domains.
    # It applies URL-level safeguards but is not a strict SSRF boundary.
    if _looks_like_nonstandard_ipv4(host):
        raise ValueError("non-standard IPv4-like hosts are not allowed")
    if "." not in host:
        raise ValueError("single-label hosts are not allowed")
    if host.endswith(".local") or host.endswith(".home.arpa"):
        raise ValueError("local network hostnames are not allowed")


def _looks_like_nonstandard_ipv4(host: str) -> bool:
    parts = host.split(".")
    if not 1 <= len(parts) <= 4:
        return False
    return all(_is_legacy_ipv4_part(part) for part in parts)


def _is_legacy_ipv4_part(part: str) -> bool:
    if not part:
        return False
    if part.startswith(("0x", "0X")):
        return len(part) > 2 and all(char in "0123456789abcdefABCDEF" for char in part[2:])
    return part.isdigit()


def _is_disallowed_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return not address.is_global or address.is_multicast


def _total_timeout(timeout: float) -> float:
    return min(max(timeout * _TOTAL_TIMEOUT_MULTIPLIER, _MIN_TOTAL_TIMEOUT_SECONDS), _MAX_TOTAL_TIMEOUT_SECONDS)


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise _TotalDeadlineExceeded


def _fetch(
    *,
    original_url: str,
    request_url: str,
    timeout: float,
    follow_redirects: bool,
    deadline: float,
    before_request: Callable[[str], None] | None = None,
) -> _FetchData:
    current_url = request_url
    redirect_count = 0
    with httpx.Client(headers={"User-Agent": _USER_AGENT}, timeout=timeout) as client:
        while True:
            _check_deadline(deadline)
            _validate_fetch_url(current_url)
            if before_request is not None:
                before_request(current_url)
            with client.stream("GET", current_url, follow_redirects=False) as response:
                redirect_to = _redirect_target(response)
                if redirect_to and follow_redirects:
                    redirect_count += 1
                    if redirect_count > _MAX_REDIRECTS:
                        raise ValueError(f"too many redirects (>{_MAX_REDIRECTS})")
                    if _host_key(redirect_to) != _host_key(str(response.url)):
                        raise ValueError(
                            "cross-host redirect requires explicit fetch\n"
                            f"URL: {current_url}\n"
                            f"Redirect-To: {redirect_to}"
                        )
                    current_url = redirect_to
                    continue
                if not 200 <= response.status_code < 300:
                    return _FetchData(
                        original_url=original_url,
                        request_url=request_url,
                        final_url=str(response.url),
                        status_code=response.status_code,
                        reason_phrase=response.reason_phrase,
                        content_type=response.headers.get("content-type", ""),
                        content_length=response.headers.get("content-length", ""),
                        content=b"",
                    )
                content = _read_response(response, _MAX_RESPONSE_BYTES, deadline)
                return _FetchData(
                    original_url=original_url,
                    request_url=request_url,
                    final_url=str(response.url),
                    status_code=response.status_code,
                    reason_phrase=response.reason_phrase,
                    content_type=response.headers.get("content-type", ""),
                    content_length=response.headers.get("content-length", ""),
                    content=content,
                )


def _redirect_target(response: httpx.Response) -> str:
    if response.status_code not in {301, 302, 303, 307, 308}:
        return ""
    location = response.headers.get("location", "").strip()
    if not location:
        return ""
    target = urljoin(str(response.url), location)
    _validate_fetch_url(target)
    return _upgrade_http_url(target)


def _host_key(url: str) -> str:
    parsed = urlparse(url)
    return (parsed.hostname or "").rstrip(".").lower()


def _read_response(response: httpx.Response, byte_limit: int, deadline: float) -> bytes:
    content_length = _parse_content_length(response.headers.get("content-length", ""))
    if content_length is not None and content_length > byte_limit:
        raise ValueError(f"response exceeds web_fetch maximum response size ({byte_limit} bytes)")
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        # A server dripping a chunk every few seconds never trips the httpx
        # per-read timeout; the deadline is the only bound on a slow-drip body.
        _check_deadline(deadline)
        if not chunk:
            continue
        total += len(chunk)
        if total > byte_limit:
            raise ValueError(f"response exceeds web_fetch maximum response size ({byte_limit} bytes)")
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_content_length(value: str) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _extract_content(fetched: _FetchData, *, max_chars: int) -> _ExtractedContent:
    media_type = _media_type(fetched.content_type)
    if _is_html_type(media_type):
        html = _decode_bytes(fetched.content, fetched.content_type)
        source_capped = len(html) > _MAX_HTML_PARSE_CHARS
        if source_capped:
            html = html[:_MAX_HTML_PARSE_CHARS]
        markdown = _html_to_markdown(html, base_url=fetched.final_url)
        text, content_truncated = _truncate_text(markdown, max_chars)
        notices: list[str] = []
        if source_capped:
            notices.append(f"Source HTML truncated to {_MAX_HTML_PARSE_CHARS} characters before extraction.")
        if len(markdown) < _SHORT_HTML_NOTICE_THRESHOLD:
            notices.append(
                "Only a small amount of Markdown was extracted from this HTML page. "
                "The page may be an application shell or may expose better content through a raw/API endpoint."
            )
        notice = " ".join(notices)
        return _ExtractedContent(
            text=text,
            full_text=markdown,
            extractor="html_markdown",
            extracted_characters=len(markdown),
            content_truncated=content_truncated,
            notice=notice,
        )
    if _is_json_type(media_type):
        markdown = _json_markdown(_decode_bytes(fetched.content, fetched.content_type))
        text, content_truncated = _truncate_text(markdown, max_chars)
        return _ExtractedContent(
            text=text,
            full_text=markdown,
            extractor="json",
            extracted_characters=len(markdown),
            content_truncated=content_truncated,
        )
    if _is_text_type(media_type):
        markdown = _normalize_text(_decode_bytes(fetched.content, fetched.content_type))
        text, content_truncated = _truncate_text(markdown, max_chars)
        return _ExtractedContent(
            text=text,
            full_text=markdown,
            extractor="text",
            extracted_characters=len(markdown),
            content_truncated=content_truncated,
        )
    if not media_type and not _looks_binary(fetched.content):
        markdown = _normalize_text(_decode_bytes(fetched.content, fetched.content_type))
        text, content_truncated = _truncate_text(markdown, max_chars)
        return _ExtractedContent(
            text=text,
            full_text=markdown,
            extractor="text",
            extracted_characters=len(markdown),
            content_truncated=content_truncated,
        )
    raise ValueError(
        f"unsupported or binary content type: {fetched.content_type or 'unknown'} ({len(fetched.content)} bytes read)"
    )


def _html_to_markdown(html: str, *, base_url: str = "") -> str:
    soup = BeautifulSoup(html, "html.parser")
    for element in soup.find_all(_NOISE_TAGS):
        element.decompose()
    for comment in soup.find_all(string=lambda value: isinstance(value, Comment)):
        comment.extract()
    hidden_elements = []
    for element in soup.find_all(True):
        if element.attrs is None:
            continue
        attrs = {str(key).lower(): str(value) for key, value in element.attrs.items()}
        if _is_hidden(attrs):
            hidden_elements.append(element)
    for element in hidden_elements:
        if element.parent is not None:
            element.decompose()
    if base_url:
        for element in soup.find_all(["a", "img"]):
            attribute = "href" if element.name == "a" else "src"
            value = element.get(attribute)
            if isinstance(value, str):
                element[attribute] = urljoin(base_url, value)
    markdown = markdownify(
        str(soup),
        heading_style="ATX",
        bullets="-",
        strip_document="strip",
        strip_pre="strip",
        table_infer_header=True,
        escape_asterisks=False,
        escape_underscores=False,
    )
    return _normalize_markdown(markdown)


def _json_markdown(text: str) -> str:
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False, indent=2, sort_keys=True)
    except json.JSONDecodeError:
        text = _normalize_text(text)
    return f"```json\n{text}\n```"


def _media_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


def _is_html_type(media_type: str) -> bool:
    return media_type in _HTML_TYPES or media_type.endswith("+html")


def _is_json_type(media_type: str) -> bool:
    return media_type in _JSON_TYPES or media_type.endswith("+json")


def _is_text_type(media_type: str) -> bool:
    return media_type.startswith("text/") or media_type in _TEXT_TYPES or media_type.endswith("+xml")


def _decode_bytes(content: bytes, content_type: str) -> str:
    charset = _charset(content_type) or "utf-8"
    try:
        return content.decode(charset, errors="replace")
    except LookupError:
        return content.decode("utf-8", errors="replace")


def _charset(content_type: str) -> str:
    for part in content_type.split(";")[1:]:
        key, sep, value = part.strip().partition("=")
        if sep and key.lower() == "charset":
            return value.strip().strip('"')
    return ""


def _is_hidden(attrs: dict[str, str]) -> bool:
    style = attrs.get("style", "").replace(" ", "").lower()
    return (
        "hidden" in attrs
        or attrs.get("aria-hidden", "").lower() == "true"
        or "display:none" in style
        or "visibility:hidden" in style
    )


def _looks_binary(content: bytes) -> bool:
    if not content:
        return False
    sample = content[:1024]
    return b"\x00" in sample


def _normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.split("\n")]
    compact: list[str] = []
    blank = False
    for line in lines:
        if not line:
            if compact and not blank:
                compact.append("")
            blank = True
            continue
        compact.append(line)
        blank = False
    return "\n".join(compact).strip()


def _normalize_markdown(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def _truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


def _clamp_int(value: Any, *, minimum: int, maximum: int, name: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    return max(minimum, min(parsed, maximum))


def _clamp_float(value: Any, *, minimum: float, maximum: float, name: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    return max(minimum, min(parsed, maximum))


def _format_http_error(fetched: _FetchData) -> str:
    reason = f" {fetched.reason_phrase}" if fetched.reason_phrase else ""
    redirect = ""
    if fetched.status_code in {301, 302, 303, 307, 308}:
        redirect = "\nRedirect-To: see response Location header"
    return (
        f"Error: web fetch returned HTTP {fetched.status_code}{reason}\n"
        f"URL: {fetched.original_url}\n"
        f"Final URL: {fetched.final_url}\n"
        f"Content-Type: {fetched.content_type or 'unknown'}"
        f"{redirect}"
    )


def _format_fetch_result(fetched: _FetchData, extracted: _ExtractedContent) -> str:
    parts = [
        "[Fetch]",
        f"URL: {fetched.original_url}",
        f"Final URL: {fetched.final_url}",
        f"Status: {fetched.status_code}",
        f"Content-Type: {fetched.content_type or 'unknown'}",
        f"Content-Length: {fetched.content_length or 'unknown'}",
        f"Extractor: {extracted.extractor}",
        f"Extracted-Characters: {extracted.extracted_characters}",
        f"Content-Truncated: {str(extracted.content_truncated).lower()}",
    ]
    if extracted.notice:
        parts.append(f"Notice: {extracted.notice}")
    return "\n".join(parts) + "\n\n[Content]\n" + extracted.text
