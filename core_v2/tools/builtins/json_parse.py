import json

_MAX_JSON_CHARS = 100_000


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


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
    return _json_result({
        "valid": True,
        "type": type(parsed).__name__,
        "path": path,
        "value": selected,
        "pretty": json.dumps(parsed, ensure_ascii=False, indent=2, sort_keys=True),
    })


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
