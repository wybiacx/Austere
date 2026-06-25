import json
import multiprocessing
import re

_MAX_REGEX_PATTERN_CHARS = 500
_MAX_REGEX_TEXT_CHARS = 20_000
_MAX_REGEX_MATCHES = 50
_REGEX_TIMEOUT_SEC = 2
_RISKY_REGEX_RE = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)\s*(?:[+*]|\{\d*,?\d*\})")


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def _regex_worker(pattern: str, text: str, flags: int, max_matches: int, result_queue) -> None:
    try:
        compiled = re.compile(pattern, flags)
        matches = []
        for match in compiled.finditer(text):
            matches.append(
                {
                    "span": [match.start(), match.end()],
                    "match": match.group(0),
                    "groups": list(match.groups()),
                    "groupdict": match.groupdict(),
                }
            )
            if len(matches) >= max_matches:
                break
        result_queue.put(
            (
                "ok",
                {
                    "matched": bool(matches),
                    "match_count_returned": len(matches),
                    "truncated": len(matches) >= max_matches,
                    "matches": matches,
                },
            )
        )
    except Exception as exc:
        result_queue.put(("error", str(exc)))


def regex_match(pattern: str, text: str, ignore_case: bool = False, max_matches: int = 20) -> str:
    """Run a bounded regular-expression search and return matches."""
    if len(pattern) > _MAX_REGEX_PATTERN_CHARS:
        return f"Error: pattern exceeds {_MAX_REGEX_PATTERN_CHARS} characters"
    if len(text) > _MAX_REGEX_TEXT_CHARS:
        return f"Error: text exceeds {_MAX_REGEX_TEXT_CHARS} characters"
    if _RISKY_REGEX_RE.search(pattern):
        return "Error: pattern rejected because it contains nested quantifiers"

    max_matches = max(1, min(max_matches, _MAX_REGEX_MATCHES))
    flags = re.IGNORECASE if ignore_case else 0
    ctx = multiprocessing.get_context("spawn")
    result_queue = ctx.Queue()
    process = ctx.Process(
        target=_regex_worker,
        args=(pattern, text, flags, max_matches, result_queue),
        daemon=True,
    )
    process.start()
    process.join(timeout=_REGEX_TIMEOUT_SEC)

    if process.is_alive():
        process.terminate()
        process.join(timeout=1)
        return f"Error: regex timed out ({_REGEX_TIMEOUT_SEC}s limit)"

    if not result_queue.empty():
        status, payload = result_queue.get()
        if status == "error":
            return f"Error: {payload}"
        return _json_result(payload)

    return "Error: regex subprocess failed unexpectedly"


REGEX_MATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "pattern": {
            "type": "string",
            "description": "Python regular expression. Limited to 500 characters.",
        },
        "text": {
            "type": "string",
            "description": "Text to search. Limited to 20,000 characters.",
        },
        "ignore_case": {
            "type": "boolean",
            "description": "Whether to use case-insensitive matching.",
        },
        "max_matches": {
            "type": "integer",
            "description": "Maximum matches to return. Capped at 50, defaults to 20.",
        },
    },
    "required": ["pattern", "text"],
}
