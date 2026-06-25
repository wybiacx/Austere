import hashlib
import json
import re
from datetime import date as date_cls
from datetime import datetime, timedelta

_MAX_TEXT_CHARS = 100_000
_MAX_JSON_CHARS = 100_000


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


# ── text_count ────────────────────────────────────────────────────────────────────


def text_count(text: str, substring: str = "") -> str:
    """Count text length, lines, words, characters, and optional substring occurrences."""
    if len(text) > _MAX_TEXT_CHARS:
        return f"Error: text exceeds {_MAX_TEXT_CHARS} characters"

    lines = text.splitlines()
    result = {
        "characters": len(text),
        "characters_no_whitespace": sum(1 for ch in text if not ch.isspace()),
        "lines": len(lines),
        "non_empty_lines": sum(1 for line in lines if line.strip()),
        "words": len(re.findall(r"\S+", text)),
    }
    if substring:
        result["substring"] = substring
        result["substring_occurrences"] = text.count(substring)
    return _json_result(result)


TEXT_COUNT_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {
            "type": "string",
            "description": "Input text to inspect. Limited to 100,000 characters.",
        },
        "substring": {
            "type": "string",
            "description": "Optional literal substring to count inside text.",
        },
    },
    "required": ["text"],
}


# ── json_parse ────────────────────────────────────────────────────────────────────


def _json_path_get(value, path: str):
    current = value
    if not path:
        return current
    for part in path.split("."):
        if isinstance(current, list):
            if not part.isdigit():
                raise KeyError(f"list index must be numeric: {part}")
            index = int(part)
            current = current[index]
        elif isinstance(current, dict):
            current = current[part]
        else:
            raise KeyError(f"cannot descend into {type(current).__name__}")
    return current


def json_parse(text: str, path: str = "") -> str:
    """Validate JSON, pretty-print it, and optionally extract a dotted path."""
    if len(text) > _MAX_JSON_CHARS:
        return f"Error: JSON text exceeds {_MAX_JSON_CHARS} characters"
    try:
        parsed = json.loads(text)
        selected = _json_path_get(parsed, path)
    except Exception as exc:
        return f"Error: {exc}"
    return _json_result(
        {
            "valid": True,
            "type": type(parsed).__name__,
            "path": path,
            "value": selected,
            "pretty": json.dumps(parsed, ensure_ascii=False, indent=2, sort_keys=True),
        }
    )


JSON_PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {
            "type": "string",
            "description": "JSON text. Limited to 100,000 characters.",
        },
        "path": {
            "type": "string",
            "description": 'Optional dotted path, e.g. "items.0.name".',
        },
    },
    "required": ["text"],
}


# ── date_math ─────────────────────────────────────────────────────────────────────


def _parse_iso_date(value: str) -> date_cls:
    try:
        return date_cls.fromisoformat(value)
    except ValueError:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()


def date_math(operation: str, date_value: str, days: int = 0, other_date: str = "") -> str:
    """Perform bounded ISO date calculations.

    Args:
        operation: One of add_days, diff_days, weekday.
        date_value: ISO date or datetime, e.g. 2026-05-16.
        days: Days to add for add_days; absolute value limited to 100,000.
        other_date: Second ISO date/datetime for diff_days.
    """
    if abs(days) > 100_000:
        return "Error: days exceeds 100000"
    try:
        first = _parse_iso_date(date_value)
        if operation == "add_days":
            result_date = first + timedelta(days=days)
            return _json_result(
                {
                    "operation": operation,
                    "input": first.isoformat(),
                    "days": days,
                    "result": result_date.isoformat(),
                    "weekday": result_date.strftime("%A"),
                }
            )
        if operation == "diff_days":
            if not other_date:
                return "Error: other_date is required for diff_days"
            second = _parse_iso_date(other_date)
            return _json_result(
                {
                    "operation": operation,
                    "date_value": first.isoformat(),
                    "other_date": second.isoformat(),
                    "days": (second - first).days,
                }
            )
        if operation == "weekday":
            return _json_result(
                {
                    "operation": operation,
                    "date": first.isoformat(),
                    "weekday": first.strftime("%A"),
                    "iso_weekday": first.isoweekday(),
                }
            )
        return "Error: operation must be one of add_days, diff_days, weekday"
    except Exception as exc:
        return f"Error: {exc}"


DATE_MATH_SCHEMA = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "description": "Operation: add_days, diff_days, or weekday.",
            "enum": ["add_days", "diff_days", "weekday"],
        },
        "date_value": {
            "type": "string",
            "description": "ISO date or datetime, e.g. 2026-05-16.",
        },
        "days": {
            "type": "integer",
            "description": "Days to add (for add_days). Absolute value capped at 100,000.",
        },
        "other_date": {
            "type": "string",
            "description": "Second ISO date for diff_days.",
        },
    },
    "required": ["operation", "date_value"],
}


# ── hash_text ─────────────────────────────────────────────────────────────────────


def hash_text(text: str, algorithm: str = "sha256") -> str:
    """Hash text with sha256, sha1, md5, or blake2b."""
    if len(text) > _MAX_TEXT_CHARS:
        return f"Error: text exceeds {_MAX_TEXT_CHARS} characters"
    algorithms = {
        "sha256": hashlib.sha256,
        "sha1": hashlib.sha1,
        "md5": hashlib.md5,
        "blake2b": hashlib.blake2b,
    }
    if algorithm not in algorithms:
        return "Error: algorithm must be one of sha256, sha1, md5, blake2b"
    digest = algorithms[algorithm](text.encode("utf-8")).hexdigest()
    return _json_result(
        {
            "algorithm": algorithm,
            "bytes": len(text.encode("utf-8")),
            "hex": digest,
        }
    )


HASH_TEXT_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {
            "type": "string",
            "description": "Input text. Limited to 100,000 characters.",
        },
        "algorithm": {
            "type": "string",
            "description": "Hash algorithm: sha256, sha1, md5, or blake2b.",
            "enum": ["sha256", "sha1", "md5", "blake2b"],
        },
    },
    "required": ["text"],
}
