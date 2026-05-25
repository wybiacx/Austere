import hashlib
import json

_MAX_TEXT_CHARS = 100_000


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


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
    return _json_result({
        "algorithm": algorithm,
        "bytes": len(text.encode("utf-8")),
        "hex": digest,
    })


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
