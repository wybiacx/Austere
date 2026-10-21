from __future__ import annotations

import json

from austere.core.tools.contracts.result import ToolResult


def search_error(message: str) -> ToolResult:
    return ToolResult(status="error", text=message, error=message)


def search_result(data: dict) -> ToolResult:
    return ToolResult(status="ok", text=_format_search(data), data=data)


def _escape_controls(text: str) -> str:
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def _value(value: object) -> str:
    return _escape_controls(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _format_search(data: dict) -> str:
    groups: dict[str, list[dict]] = {}
    for match in data["matches"]:
        groups.setdefault(match["file"], []).append(match)

    count = data["match_count_returned"]
    match_label = "match" if count == 1 else "matches"
    file_label = "file" if len(groups) == 1 else "files"
    summary = f"Search: {count} {match_label} in {len(groups)} {file_label}" if count else "Search: no matches returned"
    scope = [f"Scope: {_value(data['path'])}"]
    for key in ("glob", "file_type", "include", "exclude"):
        if data.get(key):
            scope.append(f"{key}={_value(data[key])}")
    for key in ("max_depth", "context_lines", "hidden", "no_ignore", "no_default_exclude"):
        if key in data:
            scope.append(f"{key}={_value(data[key])}")
    lines = [summary, "; ".join(scope)]
    if data["truncated"]:
        lines.append("Warning: result limit reached; coverage may be incomplete, returned count is not a total.")
    skipped_binary = data.get("skipped_binary", 0)
    if skipped_binary:
        lines.append(f"Warning: skipped {skipped_binary} binary files; they were not searched.")
    skipped_large = data.get("skipped_too_large", 0)
    if skipped_large:
        skipped_files = data["skipped_too_large_files"]
        lines.append(f"Warning: skipped {skipped_large} files exceeding the size cap; not evidence of no match.")
        lines.append(f"Skipped paths (relative to search root): {_value(skipped_files)}")
        if len(skipped_files) < skipped_large:
            lines.append(f"Only the first {len(skipped_files)} skipped paths are listed; others remain unsearched.")

    for path, matches in groups.items():
        lines.extend(("", f"File: {_value(path)}"))
        rows: dict[int, dict] = {}
        matched_lines = {match["line"] for match in matches}
        for match in matches:
            for context in match.get("context", []):
                rows.setdefault(context["line"], context)
        # Matching rows take precedence even when a later window overlaps them.
        rows.update((match["line"], match) for match in matches)
        previous = None
        for lineno, row in sorted(rows.items()):
            if previous is not None and lineno > previous + 1:
                lines.append("--")
            marker = ":" if lineno in matched_lines else "-"
            suffix = " [text truncated]" if row.get("text_truncated") else ""
            lines.append(f"{lineno}{marker} {_escape_controls(row['text'])}{suffix}")
            previous = lineno
    return "\n".join(lines)
