from __future__ import annotations

import json
import os

import pytest

import austere.core.tools.implementations.filesystem.common as fs_common
from austere.core.tools.implementations.filesystem.common import ripgrep_available
from austere.core.tools.implementations.filesystem.search import find_files, grep, ripgrep
from austere.core.tools.implementations.filesystem.state import configure

requires_ripgrep = pytest.mark.skipif(not ripgrep_available(), reason="ripgrep (rg) not on PATH")
_is_root = os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0
requires_unprivileged_posix = pytest.mark.skipif(
    os.name == "nt" or _is_root, reason="needs POSIX file permissions that root bypasses"
)


def _use_host_workspace(tmp_path) -> None:
    configure(mode="host", workspace=[str(tmp_path)])


def test_find_files_matches_include_and_honors_explicit_exclude(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('ok')", encoding="utf-8")
    (tmp_path / "src" / "app.pyc").write_text("compiled", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_app(): pass", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config.py").write_text("hidden", encoding="utf-8")

    result = json.loads(find_files(".", include="*.py", exclude="tests/**"))

    assert result["truncated"] is False
    assert [entry["relative_path"] for entry in result["results"]] == [".git/config.py", "src/app.py"]


def test_find_files_does_not_skip_directories_without_explicit_exclude(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("module.exports = {}", encoding="utf-8")
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "activate").write_text("activate", encoding="utf-8")

    result = json.loads(find_files(".", include="*"))

    assert [entry["relative_path"] for entry in result["results"]] == [
        ".venv/bin/activate",
        "node_modules/pkg/index.js",
    ]


def test_find_files_exclude_globstar_skips_directory_prefix(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / ".git" / "objects").mkdir(parents=True)
    (tmp_path / ".git" / "objects" / "data").write_text("hidden", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("visible", encoding="utf-8")

    result = json.loads(find_files(".", include="*", exclude=".git/**"))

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

    result = json.loads(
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

    include_miss = json.loads(grep("needle", path="app.py", include="*.txt"))
    excluded = json.loads(grep("needle", path="app.py", exclude="*.py"))
    included = json.loads(grep("needle", path="app.py", include="*.py"))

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

    result = json.loads(grep("needle", path=".", max_depth=1))

    assert [match["relative_path"] for match in result["matches"]] == ["top.txt"]


def test_grep_context_is_completed_when_max_matches_is_reached(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("before\nneedle\nafter\nsecond needle\n", encoding="utf-8")

    result = json.loads(grep("needle", path="data.txt", max_matches=1, context_lines=1))

    assert result["match_count_returned"] == 1
    assert result["matches"][0]["context"] == [
        {"line": 1, "text": "before"},
        {"line": 2, "text": "needle"},
        {"line": 3, "text": "after"},
    ]


def test_grep_without_context_stops_streaming_at_max_matches(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "data.txt"
    target.write_text("needle\nbad\udcff\n", encoding="utf-8", errors="surrogatepass")

    result = json.loads(grep("needle", path="data.txt", max_matches=1))

    assert result["match_count_returned"] == 1
    assert result["matches"][0]["text"] == "needle"


def test_grep_invalid_regex_returns_error(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("needle\n", encoding="utf-8")

    assert grep("[", path="data.txt").startswith("Error: invalid regex:")


@requires_ripgrep
def test_ripgrep_honors_glob_type_and_context(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("before\nvalue.*\nafter\n", encoding="utf-8")
    (tmp_path / "src" / "skip.py").write_text("value.*\n", encoding="utf-8")
    (tmp_path / "src" / "notes.txt").write_text("value.*\n", encoding="utf-8")

    result = json.loads(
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

    result = json.loads(ripgrep("needle", file_type="py"))

    assert [match["relative_path"] for match in result["matches"]] == ["app.py"]


@requires_ripgrep
def test_ripgrep_file_type_uses_native_type_names(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "main.rs").write_text("needle\n", encoding="utf-8")

    # The rg tool passes file_type straight to `rg --type`, so it needs ripgrep type names ("rust"), not
    # bare extensions ("rs"). An unknown type surfaces ripgrep's own error instead of guessing intent.
    assert [m["relative_path"] for m in json.loads(ripgrep("needle", file_type="rust"))["matches"]] == ["main.rs"]
    assert ripgrep("needle", file_type="rs").startswith("Error:")
    assert "unrecognized file type" in ripgrep("needle", file_type="rs")


@requires_ripgrep
def test_ripgrep_ignore_case(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("NEEDLE\n", encoding="utf-8")

    assert json.loads(ripgrep("needle", path="data.txt"))["matched"] is False
    assert json.loads(ripgrep("needle", path="data.txt", ignore_case=True))["matched"] is True


@requires_ripgrep
def test_ripgrep_respects_max_depth(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "top.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "deep.txt").write_text("needle\n", encoding="utf-8")

    result = json.loads(ripgrep("needle", path=".", max_depth=1))

    assert [match["relative_path"] for match in result["matches"]] == ["top.txt"]


@requires_ripgrep
def test_ripgrep_truncates_at_global_max_matches(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "a.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("needle\n", encoding="utf-8")

    result = json.loads(ripgrep("needle", max_matches=1))

    assert result["match_count_returned"] == 1
    assert result["truncated"] is True


@requires_ripgrep
def test_ripgrep_respects_gitignore_by_default(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / ".git").mkdir()  # mark the root as a repo so rg honors .gitignore
    (tmp_path / ".gitignore").write_text("skip.py\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "skip.py").write_text("needle\n", encoding="utf-8")

    default = json.loads(ripgrep("needle"))
    unignored = json.loads(ripgrep("needle", no_ignore=True))

    assert [match["relative_path"] for match in default["matches"]] == ["app.py"]
    assert sorted(match["relative_path"] for match in unignored["matches"]) == ["app.py", "skip.py"]


@requires_ripgrep
def test_ripgrep_supports_lookahead_via_pcre2(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("foobar\nfoobaz\n", encoding="utf-8")

    result = json.loads(ripgrep(r"foo(?=bar)", path="data.txt"))

    assert [match["line"] for match in result["matches"]] == [1]


@requires_ripgrep
def test_ripgrep_invalid_regex_returns_error(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "data.txt").write_text("needle\n", encoding="utf-8")

    assert ripgrep("(", path="data.txt").startswith("Error: invalid regex:")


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
        result = json.loads(ripgrep("needle"))
    finally:
        unreadable.chmod(0o644)

    assert result["matched"] is True
    assert [match["relative_path"] for match in result["matches"]] == ["ok.txt"]


def test_ripgrep_reports_when_unavailable(tmp_path, monkeypatch):
    _use_host_workspace(tmp_path)
    monkeypatch.setattr(fs_common, "_RG_PATH", None)

    assert ripgrep("needle", path=".") == "Error: ripgrep (rg) is not available"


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

    default = json.loads(ripgrep("needle"))
    without_hidden = json.loads(ripgrep("needle", hidden=False))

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

    result = json.loads(ripgrep("needle"))

    assert [match["relative_path"] for match in result["matches"]] == ["src/app.py"]
