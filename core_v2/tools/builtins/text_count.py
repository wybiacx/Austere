import json
import re

_MAX_TEXT_CHARS = 100_000


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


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
