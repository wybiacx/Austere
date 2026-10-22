from __future__ import annotations

import json
import os
import subprocess

import pytest

import austere.core.tools.implementations.filesystem.common as fs_common
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.filesystem.common import ripgrep_available
from austere.core.tools.implementations.filesystem.search import find_files, grep, ripgrep
from austere.core.tools.implementations.filesystem.state import configure


def _ripgrep_pcre2_available() -> bool:
    # rg supports lookaround only when built with PCRE2; some distro packages
    # (e.g. Ubuntu's) are not. Probe the real binary with the same `--engine
    # auto` the tool uses so the skip matches the tool's actual capability.
    rg_path = fs_common._RG_PATH
    if rg_path is None:
        return False
    try:
        completed = subprocess.run(
            [rg_path, "--engine", "auto", "--no-config", "-e", r"foo(?=bar)"],
            input="foobar\n",
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


requires_ripgrep = pytest.mark.skipif(not ripgrep_available(), reason="ripgrep (rg) not on PATH")
requires_ripgrep_pcre2 = pytest.mark.skipif(
    not _ripgrep_pcre2_available(), reason="ripgrep (rg) was built without PCRE2"
)
_is_root = os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0
requires_unprivileged_posix = pytest.mark.skipif(
    os.name == "nt" or _is_root, reason="needs POSIX file permissions that root bypasses"
)


def _use_host_workspace(tmp_path) -> None:
    configure(mode="host", workspace=[str(tmp_path)])


def _search_data(result: ToolResult) -> dict:
    assert result.status == "ok", result.text
    assert isinstance(result.data, dict)
    return result.data


def test_find_files_matches_include_and_honors_explicit_exclude(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('ok')", encoding="utf-8")
    (tmp_path / "src" / "app.pyc").write_text("compiled", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_app(): pass", encoding="utf-8")
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor" / "config.py").write_text("vendored", encoding="utf-8")

    result = json.loads(find_files(".", include="*.py", exclude="tests/**"))

    assert result["truncated"] is False
    assert [entry["relative_path"] for entry in result["results"]] == ["src/app.py", "vendor/config.py"]


def test_find_files_skips_default_noisy_directories_unless_opted_out(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("module.exports = {}", encoding="utf-8")
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "activate").write_text("activate", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('ok')", encoding="utf-8")

    default = json.loads(find_files(".", include="*"))
    opted_out = json.loads(find_files(".", include="*", no_default_exclude=True))

    assert default["no_default_exclude"] is False
    assert [entry["relative_path"] for entry in default["results"]] == ["src/app.py"]
    assert opted_out["no_default_exclude"] is True
    assert [entry["relative_path"] for entry in opted_out["results"]] == [
        ".venv/bin/activate",
        "node_modules/pkg/index.js",
        "src/app.py",
    ]


def test_find_files_exclude_globstar_skips_directory_prefix(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "dist" / "objects").mkdir(parents=True)
    (tmp_path / "dist" / "objects" / "data").write_text("hidden", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("visible", encoding="utf-8")

    result = json.loads(find_files(".", include="*", exclude="dist/**"))

    assert [entry["relative_path"] for entry in result["results"]] == ["src/app.py"]


def test_find_files_can_return_matching_directories(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "austere" / "core").mkdir(parents=True)
    (tmp_path / "austere" / "core" / "runtime.py").write_text("x = 1", encoding="utf-8")

    result = json.loads(find_files(".", include="austere/**", include_dirs=True))

    assert [entry["type"] for entry in result["results"]] == ["dir", "file"]
    assert [entry["relative_path"] for entry in result["results"]] == [
        "austere/core",
        "austere/core/runtime.py",
    ]


def test_grep_honors_include_exclude_literal_and_context(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("before\nvalue.*\nafter\n", encoding="utf-8")
    (tmp_path / "src" / "skip.py").write_text("value.*\n", encoding="utf-8")
    (tmp_path / "src" / "notes.txt").write_text("value.*\n", encoding="utf-8")

    result = _search_data(
        grep(
            "value.*",
            path=".",
            include="*.py",
            exclude="src/skip.py",
            literal=True,
            context_lines=1,
        )
    )

    assert result["literal"] is True
    assert result["include"] == ["*.py"]
    assert result["exclude"] == ["src/skip.py"]
    assert result["matched"] is True
    assert [(match["relative_path"], match["line"], match["text"]) for match in result["matches"]] == [
        ("src/app.py", 2, "value.*")
    ]
    assert result["matches"][0]["context"] == [
        {"line": 1, "text": "before"},
        {"line": 2, "text": "value.*"},
        {"line": 3, "text": "after"},
    ]


def test_grep_single_file_honors_include_and_exclude(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "app.py").write_text("needle\n", encoding="utf-8")

    include_miss = _search_data(grep("needle", path="app.py", include="*.txt"))
    excluded = _search_data(grep("needle", path="app.py", exclude="*.py"))
    included = _search_data(grep("needle", path="app.py", include="*.py"))

    assert include_miss["matched"] is False
    assert include_miss["matches"] == []
    assert excluded["matched"] is False
    assert excluded["matches"] == []
    assert [match["relative_path"] for match in included["matches"]] == ["app.py"]


def test_grep_respects_max_depth(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "top.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "deep.txt").write_text("needle\n", encoding="utf-8")

    result = _search_data(grep("needle", path=".", max_depth=1))

    assert [match["relative_path"] for match in result["matches"]] == ["top.txt"]


def test_grep_context_is_completed_when_max_matches_is_reached(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("before\nneedle\nafter\nsecond needle\n", encoding="utf-8")

    result = _search_data(grep("needle", path="data.txt", max_matches=1, context_lines=1))

    assert result["match_count_returned"] == 1
    assert result["matches"][0]["context"] == [
        {"line": 1, "text": "before"},
        {"line": 2, "text": "needle"},
        {"line": 3, "text": "after"},
    ]


def test_grep_stops_at_max_matches(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "data.txt"
    target.write_text("needle\nbad\udcff\n", encoding="utf-8", errors="surrogatepass")

    result = _search_data(grep("needle", path="data.txt", max_matches=1))

    assert result["match_count_returned"] == 1
    assert result["matches"][0]["text"] == "needle"


def test_grep_invalid_regex_returns_error(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("needle\n", encoding="utf-8")

    result = grep("[", path="data.txt")
    assert result.status == "error"
    assert result.text.startswith("Error: invalid regex:")


def test_grep_skips_default_excluded_dirs_unless_opted_out(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "index.js").write_text("needle\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("needle\n", encoding="utf-8")

    default = _search_data(grep("needle", path="."))
    opted_out = _search_data(grep("needle", path=".", no_default_exclude=True))

    assert default["no_default_exclude"] is False
    assert [match["relative_path"] for match in default["matches"]] == ["src/app.py"]
    assert opted_out["no_default_exclude"] is True
    assert sorted(match["relative_path"] for match in opted_out["matches"]) == [
        ".git/config.txt",
        "node_modules/index.js",
        "src/app.py",
    ]


def test_grep_skips_binary_files(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "blob.bin").write_bytes(b"needle\0binary data")
    (tmp_path / "text.txt").write_text("needle\n", encoding="utf-8")

    result = _search_data(grep("needle", path="."))

    assert [match["relative_path"] for match in result["matches"]] == ["text.txt"]
    assert result["skipped_binary"] == 1
    assert result["skipped_too_large"] == 0
    # Binary skips stay count-only and never raise the coverage notice.
    assert "notice" not in result


def test_grep_skips_files_over_size_cap(tmp_path, monkeypatch):
    import austere.core.tools.implementations.filesystem.search as fs_search

    _use_host_workspace(tmp_path)
    monkeypatch.setattr(fs_search, "_GREP_MAX_FILE_SIZE", 16)
    (tmp_path / "big.txt").write_text("filler " * 10 + "needle\n", encoding="utf-8")
    (tmp_path / "small.txt").write_text("needle\n", encoding="utf-8")

    result = _search_data(grep("needle", path="."))

    assert [match["relative_path"] for match in result["matches"]] == ["small.txt"]
    assert result["skipped_too_large"] == 1
    assert result["skipped_too_large_files"] == ["big.txt"]
    assert result["skipped_binary"] == 0
    # The reactive notice carries the incomplete-coverage semantics to the
    # model, capability-neutral (no shell or tool names — the gated
    # instruction bullet owns the fallback options).
    assert "Skipped 1 file exceeding the search size cap" in result["notice"]
    assert "skipped_too_large_files" in result["notice"]
    for capability_word in ("bash", "shell", "read_file"):
        assert capability_word not in result["notice"]


def test_grep_single_oversized_file_is_listed_as_skipped(tmp_path, monkeypatch):
    import austere.core.tools.implementations.filesystem.search as fs_search

    _use_host_workspace(tmp_path)
    monkeypatch.setattr(fs_search, "_GREP_MAX_FILE_SIZE", 16)
    (tmp_path / "big.log").write_text("filler " * 10 + "needle\n", encoding="utf-8")

    # The dangerous misread: the needle IS in the file but the file was skipped.
    # matched=false alone would look like "no match"; the listed path disambiguates.
    result = _search_data(grep("needle", path="big.log"))

    assert result["matched"] is False
    assert result["skipped_too_large"] == 1
    assert result["skipped_too_large_files"] == ["big.log"]
    assert "not evidence of no match" in result["notice"]


def test_grep_notice_names_the_truncated_skip_listing(tmp_path, monkeypatch):
    import austere.core.tools.implementations.filesystem.search as fs_search

    _use_host_workspace(tmp_path)
    monkeypatch.setattr(fs_search, "_GREP_MAX_FILE_SIZE", 16)
    for i in range(12):
        (tmp_path / f"big{i:02d}.txt").write_text("filler " * 10 + "needle\n", encoding="utf-8")

    # The count is unbounded but the path listing caps at 10: "inspect each
    # one" over a silently partial list would recreate the exact misread the
    # notice exists to prevent, so it must name the truncation.
    result = _search_data(grep("needle", path="."))

    assert result["skipped_too_large"] == 12
    assert len(result["skipped_too_large_files"]) == 10
    assert "skipped_too_large_files lists only the first 10" in result["notice"]
    assert "unlisted" in result["notice"]


def test_grep_non_ascii_and_class_escape_patterns_use_text_path(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("café né\nplain 123\n", encoding="utf-8")

    non_ascii = _search_data(grep("né", path="data.txt"))
    class_escape = _search_data(grep(r"\d+", path="data.txt"))

    assert [(m["line"], m["text"]) for m in non_ascii["matches"]] == [(1, "café né")]
    assert [(m["line"], m["text"]) for m in class_escape["matches"]] == [(2, "plain 123")]


def test_grep_dot_metachar_matches_across_multibyte_char(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("aéc\n", encoding="utf-8")

    # "." must match the single character é, which a bytes-level search would miss —
    # guards the bytes-eligibility gate.
    result = _search_data(grep("a.c", path="data.txt"))

    assert [(m["line"], m["text"]) for m in result["matches"]] == [(1, "aéc")]


def test_grep_anchors_match_at_line_boundaries(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.py").write_text("import x\ndef foo():\n    pass\n", encoding="utf-8")

    caret = _search_data(grep("^def", path="data.py"))
    dollar = _search_data(grep(":$", path="data.py"))

    assert [m["line"] for m in caret["matches"]] == [2]
    assert [m["line"] for m in dollar["matches"]] == [2]


def test_grep_crlf_file_matches_dollar_anchor_without_carriage_returns(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_bytes(b"alpha\r\nneedle\r\nomega\r\n")

    result = _search_data(grep("needle$", path="data.txt", context_lines=1))

    assert [(m["line"], m["text"]) for m in result["matches"]] == [(2, "needle")]
    assert result["matches"][0]["context"] == [
        {"line": 1, "text": "alpha"},
        {"line": 2, "text": "needle"},
        {"line": 3, "text": "omega"},
    ]


def test_grep_matches_last_line_without_trailing_newline(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_bytes(b"first\nneedle")

    plain = _search_data(grep("needle", path="data.txt"))
    anchored = _search_data(grep("needle$", path="data.txt"))

    assert [(m["line"], m["text"]) for m in plain["matches"]] == [(2, "needle")]
    assert [(m["line"], m["text"]) for m in anchored["matches"]] == [(2, "needle")]


def test_grep_records_one_match_per_line(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("foo bob\n", encoding="utf-8")

    result = _search_data(grep("o", path="data.txt"))

    assert [(m["line"], m["text"]) for m in result["matches"]] == [(1, "foo bob")]


def test_grep_zero_width_pattern_matches_each_line_once(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("a\nb\nc\n", encoding="utf-8")

    result = _search_data(grep("x*", path="data.txt"))

    assert [m["line"] for m in result["matches"]] == [1, 2, 3]


def test_grep_pattern_does_not_match_across_lines(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("foo\nbar\n", encoding="utf-8")

    text_path = _search_data(grep(r"foo\s+bar", path="data.txt"))
    bytes_path = _search_data(grep("foo\\nbar", path="data.txt"))

    assert text_path["matched"] is False
    assert bytes_path["matched"] is False


def test_grep_context_at_buffer_edges(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("first\nmiddle\nlast\n", encoding="utf-8")

    top = _search_data(grep("first", path="data.txt", context_lines=2))
    bottom = _search_data(grep("last", path="data.txt", context_lines=2))

    assert top["matches"][0]["context"] == [
        {"line": 1, "text": "first"},
        {"line": 2, "text": "middle"},
        {"line": 3, "text": "last"},
    ]
    assert bottom["matches"][0]["context"] == [
        {"line": 1, "text": "first"},
        {"line": 2, "text": "middle"},
        {"line": 3, "text": "last"},
    ]


def test_grep_unicode_escape_pattern_falls_back_to_text_path(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("Alpha\n", encoding="utf-8")

    # The unicode escape compiles for str (matches "A") but raises re.error
    # for bytes; the bytes fast path must degrade to the text path, not error.
    pattern = "\\" + "u0041lpha"
    result = _search_data(grep(pattern, path="data.txt"))

    assert [(m["line"], m["text"]) for m in result["matches"]] == [(1, "Alpha")]


def test_grep_lookaround_patterns_keep_per_line_semantics(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("foo\nbar\n", encoding="utf-8")

    lookahead = _search_data(grep(r"foo(?=\nbar)", path="data.txt"))
    lookbehind = _search_data(grep(r"(?<=foo\n)bar", path="data.txt"))
    negative = _search_data(grep(r"foo(?!\nbar)", path="data.txt"))

    # The old line iterator never showed a lookaround the neighboring line: positive
    # lookarounds peeking across the boundary must not match, negative ones must.
    assert lookahead["matched"] is False
    assert lookbehind["matched"] is False
    assert [(m["line"], m["text"]) for m in negative["matches"]] == [(1, "foo")]


def test_grep_same_line_lookaround_matches_with_context(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("first\nfoobar\nlast\n", encoding="utf-8")

    result = _search_data(grep(r"foo(?=bar)", path="data.txt", context_lines=1))

    assert [(m["line"], m["text"]) for m in result["matches"]] == [(2, "foobar")]
    assert result["matches"][0]["context"] == [
        {"line": 1, "text": "first"},
        {"line": 2, "text": "foobar"},
        {"line": 3, "text": "last"},
    ]


def test_grep_numeric_escapes_keep_text_regex_semantics(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_bytes("é\n©\n".encode())

    # A hex escape names a code point in a str regex but a raw byte value in a bytes
    # regex; 0xa9 is the second UTF-8 byte of é while © is U+00A9. Both directions
    # must follow str semantics: no false match on é, no missed match on © or é.
    copyright_sign = _search_data(grep(r"\xa9", path="data.txt"))
    e_acute = _search_data(grep(r"\xe9", path="data.txt"))

    assert [(m["line"], m["text"]) for m in copyright_sign["matches"]] == [(2, "©")]
    assert [(m["line"], m["text"]) for m in e_acute["matches"]] == [(1, "é")]


def test_grep_ignore_case_applies_unicode_case_folding(tmp_path):
    _use_host_workspace(tmp_path)
    # Line 1 holds KELVIN SIGN (U+212A, folds to k), line 2 LONG S (U+017F, folds to s):
    # the only characters whose Unicode fold lands on an ASCII letter. A bytes-level
    # ignore_case search would miss both, so they pin ignore_case to the text path.
    (tmp_path / "data.txt").write_bytes("temp 300K here\nlong ſtring\n".encode())

    kelvin = _search_data(grep("300k", path="data.txt", ignore_case=True))
    long_s = _search_data(grep("string", path="data.txt", ignore_case=True))

    assert [m["line"] for m in kelvin["matches"]] == [1]
    assert [m["line"] for m in long_s["matches"]] == [2]


def test_grep_inline_ignorecase_flag_applies_unicode_case_folding(tmp_path):
    _use_host_workspace(tmp_path)
    kelvin_sign = chr(0x212A)
    (tmp_path / "data.txt").write_bytes(f"temp 300{kelvin_sign} here\n".encode())

    # Inline flags bypass the ignore_case argument; both the global and the scoped
    # form must still get text-regex Unicode folding, not bytes ASCII folding.
    global_flag = _search_data(grep("(?i)300k", path="data.txt"))
    scoped_flag = _search_data(grep("(?i:300k)", path="data.txt"))

    assert [m["line"] for m in global_flag["matches"]] == [1]
    assert [m["line"] for m in scoped_flag["matches"]] == [1]


def test_grep_negated_class_keeps_character_semantics(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_bytes("aéc\nxéy\n".encode())

    # A negated class matches non-ASCII characters, which a bytes search would split
    # per byte: é must count as one [^x] unit (line 1) and one — not two — [^a]
    # units (line 2).
    single = _search_data(grep("a[^x]c", path="data.txt"))
    quantified = _search_data(grep("x[^a]{2}y", path="data.txt"))

    assert [(m["line"], m["text"]) for m in single["matches"]] == [(1, "aéc")]
    assert quantified["matched"] is False


@requires_ripgrep
def test_ripgrep_honors_glob_type_and_context(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("before\nvalue.*\nafter\n", encoding="utf-8")
    (tmp_path / "src" / "skip.py").write_text("value.*\n", encoding="utf-8")
    (tmp_path / "src" / "notes.txt").write_text("value.*\n", encoding="utf-8")

    result = _search_data(
        ripgrep(
            "value.*",
            path=".",
            glob="*.py,!**/skip.py",
            fixed_strings=True,
            context_lines=1,
        )
    )

    assert result["glob"] == ["*.py", "!**/skip.py"]
    assert result["no_ignore"] is False
    assert result["matched"] is True
    assert [(match["relative_path"], match["line"], match["text"]) for match in result["matches"]] == [
        ("src/app.py", 2, "value.*")
    ]
    assert result["matches"][0]["context"] == [
        {"line": 1, "text": "before"},
        {"line": 2, "text": "value.*"},
        {"line": 3, "text": "after"},
    ]


@requires_ripgrep
def test_ripgrep_file_type_filter(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "app.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("needle\n", encoding="utf-8")

    result = _search_data(ripgrep("needle", file_type="py"))

    assert [match["relative_path"] for match in result["matches"]] == ["app.py"]


@requires_ripgrep
def test_ripgrep_file_type_uses_native_type_names(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "main.rs").write_text("needle\n", encoding="utf-8")

    # The rg tool passes file_type straight to `rg --type`, so it needs ripgrep type names ("rust"), not
    # bare extensions ("rs"). An unknown type surfaces ripgrep's own error instead of guessing intent.
    assert [m["relative_path"] for m in _search_data(ripgrep("needle", file_type="rust"))["matches"]] == ["main.rs"]
    result = ripgrep("needle", file_type="rs")
    assert result.status == "error"
    assert result.text.startswith("Error:")
    assert "unrecognized file type" in result.text


@requires_ripgrep
def test_ripgrep_ignore_case(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("NEEDLE\n", encoding="utf-8")

    assert _search_data(ripgrep("needle", path="data.txt"))["matched"] is False
    assert _search_data(ripgrep("needle", path="data.txt", ignore_case=True))["matched"] is True


@requires_ripgrep
def test_ripgrep_respects_max_depth(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "top.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "deep.txt").write_text("needle\n", encoding="utf-8")

    result = _search_data(ripgrep("needle", path=".", max_depth=1))

    assert [match["relative_path"] for match in result["matches"]] == ["top.txt"]


@requires_ripgrep
def test_ripgrep_truncates_at_global_max_matches(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "a.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("needle\n", encoding="utf-8")

    result = _search_data(ripgrep("needle", max_matches=1))

    assert result["match_count_returned"] == 1
    assert result["truncated"] is True


@requires_ripgrep
def test_ripgrep_respects_gitignore_by_default(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / ".git").mkdir()  # mark the root as a repo so rg honors .gitignore
    (tmp_path / ".gitignore").write_text("skip.py\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "skip.py").write_text("needle\n", encoding="utf-8")

    default = _search_data(ripgrep("needle"))
    unignored = _search_data(ripgrep("needle", no_ignore=True))

    assert [match["relative_path"] for match in default["matches"]] == ["app.py"]
    assert sorted(match["relative_path"] for match in unignored["matches"]) == ["app.py", "skip.py"]


@requires_ripgrep
@requires_ripgrep_pcre2
def test_ripgrep_supports_lookahead_via_pcre2(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("foobar\nfoobaz\n", encoding="utf-8")

    result = _search_data(ripgrep(r"foo(?=bar)", path="data.txt"))

    assert [match["line"] for match in result["matches"]] == [1]


@requires_ripgrep
def test_ripgrep_invalid_regex_returns_error(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("needle\n", encoding="utf-8")

    result = ripgrep("(", path="data.txt")
    assert result.status == "error"
    assert result.text.startswith("Error: invalid regex:")


@requires_ripgrep
@requires_unprivileged_posix
def test_ripgrep_returns_partial_results_when_a_file_is_unreadable(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "ok.txt").write_text("has needle\n", encoding="utf-8")
    unreadable = tmp_path / "bad.txt"
    unreadable.write_text("secret needle\n", encoding="utf-8")
    unreadable.chmod(0o000)
    try:
        # rg exits 2 on the permission error but still completes the search pass; keep the readable match
        # instead of failing the whole call (matching the old grep's skip-unreadable behavior).
        result = _search_data(ripgrep("needle"))
    finally:
        unreadable.chmod(0o644)

    assert result["matched"] is True
    assert [match["relative_path"] for match in result["matches"]] == ["ok.txt"]


@pytest.mark.parametrize("search", [grep, pytest.param(ripgrep, marks=requires_ripgrep)])
def test_search_marks_truncated_match_and_context_lines(tmp_path, search):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text(
        "c" * 501 + "\n" + "x" * 500 + "needle\n" + "needle" + "x" * 494 + "\n" + "c" * 501 + "\n",
        encoding="utf-8",
    )

    result = search("needle", path="data.txt", context_lines=1)
    data = _search_data(result)

    first, second = data["matches"]
    assert first["text"] == "x" * 500
    assert first["text_truncated"] is True
    assert "text_truncated" not in second
    assert len(second["text"]) == 500
    assert first["context"][0]["text_truncated"] is True
    assert second["context"][-1]["text_truncated"] is True
    assert result.text.count("[text truncated]") == 3
    assert "2: " + "x" * 500 + " [text truncated]" in result.text
    assert result.text.count("3: needle" + "x" * 494) == 1


@pytest.mark.parametrize("search", [grep, pytest.param(ripgrep, marks=requires_ripgrep)])
@pytest.mark.parametrize("arguments", [{"max_depth": 0}, {"context_lines": -1}, {"path": "missing.txt"}])
def test_search_failures_are_error_results(tmp_path, search, arguments):
    _use_host_workspace(tmp_path)

    result = search("needle", **arguments)

    assert result.status == "error"
    assert result.error == result.text
    assert result.text.startswith("Error:")
    assert result.data is None


def test_ripgrep_reports_when_unavailable(tmp_path, monkeypatch):
    _use_host_workspace(tmp_path)
    monkeypatch.setattr(fs_common, "_RG_PATH", None)

    result = ripgrep("needle", path=".")
    assert result.status == "error"
    assert result.text == "Error: ripgrep (rg) is not available"


@requires_ripgrep
def test_ripgrep_searches_hidden_files_but_skips_git(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("run: needle\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("KEY=needle\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("needle\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("needle\n", encoding="utf-8")

    default = _search_data(ripgrep("needle"))
    without_hidden = _search_data(ripgrep("needle", hidden=False))

    assert default["hidden"] is True
    assert sorted(match["relative_path"] for match in default["matches"]) == [
        ".env.example",
        ".github/workflows/ci.yml",
        "src/app.py",
    ]
    assert [match["relative_path"] for match in without_hidden["matches"]] == ["src/app.py"]


@requires_ripgrep
def test_ripgrep_ignores_ambient_ripgrep_config(tmp_path, monkeypatch):
    _use_host_workspace(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("needle\n", encoding="utf-8")
    # A hostile config could inject flags (e.g. --pre, or here an all-excluding glob). --no-config must ignore it.
    config = tmp_path / "evil.rgconf"
    config.write_text("--glob=!**\n", encoding="utf-8")
    monkeypatch.setenv("RIPGREP_CONFIG_PATH", str(config))

    result = _search_data(ripgrep("needle"))

    assert [match["relative_path"] for match in result["matches"]] == ["src/app.py"]
