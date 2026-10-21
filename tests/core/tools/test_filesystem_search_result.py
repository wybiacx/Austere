from __future__ import annotations

import copy
import json

import pytest
import tiktoken

from austere.core.tools.implementations.filesystem.search_result import search_error, search_result


def _match(path: str, line: int, text: str, *, context: list[dict] | None = None) -> dict:
    match = {"file": path, "relative_path": path.rsplit("/", 1)[-1], "line": line, "text": text}
    if context is not None:
        match["context"] = context
    return match


def _payload(matches: list[dict], **overrides) -> dict:
    return {
        "pattern": "needle",
        "path": "/workspace/src",
        "glob": [],
        "file_type": [],
        "hidden": True,
        "no_ignore": False,
        "max_depth": 5,
        "context_lines": 0,
        "matched": bool(matches),
        "match_count_returned": len(matches),
        "truncated": False,
        "matches": matches,
        **overrides,
    }


def test_grouping_preserves_order_merges_context_and_marks_matches():
    path = "/workspace/src/b.py"
    context = [{"line": n, "text": f"source {n}"} for n in range(1, 5)]
    matches = [
        _match(path, 3, "source 3", context=context[1:]),
        _match("/workspace/src/a.py", 9, "other"),
        _match(path, 2, "source 2", context=context[:3]),
        _match(path, 10, "distant"),
    ]
    payload = _payload(matches, context_lines=1)
    original = copy.deepcopy(payload)

    result = search_result(payload)

    assert result.status == "ok"
    assert result.data == original
    assert payload == original
    assert result.text.index('File: "/workspace/src/b.py"') < result.text.index('File: "/workspace/src/a.py"')
    assert result.text.count(path) == 1
    assert "1- source 1\n2: source 2\n3: source 3\n4- source 4\n--\n10: distant" in result.text
    for n in range(1, 5):
        assert result.text.count(f"source {n}") == 1
    assert "3- source 3" not in result.text
    assert "relative_path" not in result.text


def test_no_matches_keeps_effective_scope_without_claiming_complete_coverage():
    result = search_result(_payload([], glob=["*.py", "!vendor/**"], file_type=["py"], max_depth=2))

    assert result.status == "ok"
    assert result.data["matched"] is False
    assert "no matches returned" in result.text
    assert 'Scope: "/workspace/src"' in result.text
    assert 'glob=["*.py","!vendor/**"]' in result.text
    assert 'file_type=["py"]' in result.text
    assert "max_depth=2" in result.text
    assert "hidden=true" in result.text
    assert "no_ignore=false" in result.text
    assert "File:" not in result.text
    assert "complete" not in result.text


def test_result_cap_is_visible_before_evidence():
    result = search_result(_payload([_match("/workspace/src/a.py", 1, "needle")], truncated=True))

    assert result.data["truncated"] is True
    assert "returned count is not a total" in result.text
    assert result.text.index("coverage may be incomplete") < result.text.index("File:")


def test_grep_skips_and_incomplete_skip_list_remain_visible():
    result = search_result(
        _payload(
            [],
            include=["*.txt"],
            exclude=["vendor/**"],
            no_default_exclude=False,
            skipped_binary=2,
            skipped_too_large=12,
            skipped_too_large_files=[f"big{i}.txt" for i in range(10)],
        )
    )

    assert "skipped 2 binary files" in result.text
    assert "skipped 12 files exceeding the size cap" in result.text
    assert "not evidence of no match" in result.text
    assert "first 10 skipped paths" in result.text
    assert "others remain unsearched" in result.text
    assert "big9.txt" in result.text
    assert 'include=["*.txt"]' in result.text
    assert 'exclude=["vendor/**"]' in result.text
    assert "no_default_exclude=false" in result.text


def test_full_skip_list_does_not_claim_unlisted_paths():
    result = search_result(_payload([], skipped_too_large=1, skipped_too_large_files=["large.txt"]))

    assert "large.txt" in result.text
    assert "first" not in result.text
    assert "others" not in result.text


def test_line_truncation_is_visible_for_matches_and_context():
    match = _match(
        "/workspace/src/a.py",
        2,
        "n" * 500,
        context=[{"line": 1, "text": "c" * 500, "text_truncated": True}],
    )
    match["text_truncated"] = True

    result = search_result(_payload([match]))

    assert "1- " + "c" * 500 + " [text truncated]" in result.text
    assert "2: " + "n" * 500 + " [text truncated]" in result.text
    assert result.text.count("[text truncated]") == 2


def test_resource_uri_and_unicode_are_not_replaced_with_filesystem_paths():
    path = "austere://memory/global/preferences.md"
    result = search_result(_payload([_match(path, 1, "中文 café")], path="austere://memory/global/"))

    assert f'File: "{path}"' in result.text
    assert "1: 中文 café" in result.text
    assert result.data["matches"][0]["file"] == path


def test_control_characters_cannot_forge_headers_or_rows():
    path = "/workspace/src/odd\nFile: injected\x1b\u2028.py"
    result = search_result(
        _payload(
            [_match(path, 1, 'code\\n "quoted"\r\x1b\u2028\u202eend')],
            path=path,
            glob=["*.py\nWarning: forged"],
        )
    )

    assert len(result.text.splitlines()) == 5
    assert "\\nFile: injected" in result.text
    assert "\x1b" not in result.text
    assert "\u2028" not in result.text
    assert "\u202e" not in result.text
    assert '1: code\\n "quoted"\\r\\x1b\\u2028\\u202eend' in result.text


def test_search_error_is_not_a_no_match_result():
    result = search_error("Error: invalid regex: [")

    assert result.status == "error"
    assert result.error == result.text == "Error: invalid regex: ["
    assert result.data is None


@pytest.mark.parametrize("context_lines", [0, 2])
@pytest.mark.parametrize("file_count", [1, 4])
def test_grouped_result_cost_is_lower_than_json_for_repeated_matches(context_lines, file_count):
    matches = []
    for index in range(20):
        line = index + 3
        path = f"/workspace/project/src/module_{index % file_count}.py"
        context = [
            {"line": n, "text": f"def needle_{n}(): return '中文 café'"}
            for n in range(line - context_lines, line + context_lines + 1)
        ]
        matches.append(
            _match(path, line, f"def needle_{line}(): return '中文 café'", context=context if context_lines else None)
        )
    payload = _payload(matches, context_lines=context_lines)
    result = search_result(payload)
    encoder = tiktoken.get_encoding("cl100k_base")

    def count(text):
        return len(encoder.encode_ordinary(text))

    assert count(result.text) < count(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    assert count(result.text) < count(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    for match in matches:
        assert f"{match['line']}: {match['text']}" in result.text
