from __future__ import annotations

_DELIMITER = "---"


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split a ``SKILL.md`` document into its YAML-style frontmatter and body.

    Only the minimal ``key: value`` subset is supported (skills declare just
    ``name`` and ``description``), so no YAML dependency is required. A document
    without a leading ``---`` fence is treated as all body with empty metadata.
    """

    lines = text.splitlines()
    if not lines or lines[0].strip() != _DELIMITER:
        return {}, text

    meta: dict[str, str] = {}
    body_start: int | None = None
    for index in range(1, len(lines)):
        if lines[index].strip() == _DELIMITER:
            body_start = index + 1
            break
        key, sep, value = lines[index].partition(":")
        if sep:
            meta[key.strip().lower()] = value.strip().strip("'\"")

    if body_start is None:
        # No closing fence: malformed frontmatter, treat the whole thing as body.
        return {}, text

    body = "\n".join(lines[body_start:]).strip()
    return meta, body
