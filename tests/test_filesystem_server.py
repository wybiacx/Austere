from __future__ import annotations

import json
import ntpath

import pytest

from austere.core.tools.implementations.filesystem import toolset as filesystem_server


def _use_host_workspace(monkeypatch, tmp_path) -> None:
    filesystem_server.configure(mode="host", workspace=[str(tmp_path)])


def _use_windows_path_semantics(monkeypatch) -> None:
    monkeypatch.setattr(filesystem_server, "_PATH", ntpath)
    monkeypatch.setattr(filesystem_server, "_IS_WINDOWS", True)


def test_windows_inside_check_is_case_insensitive(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    assert filesystem_server._is_inside(r"c:\work\project\file.txt", r"C:\Work\Project") is True


def test_windows_inside_check_rejects_different_drive(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    assert filesystem_server._is_inside(r"D:\work\file.txt", r"C:\work") is False


def test_windows_inside_check_accepts_drive_root(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    assert filesystem_server._is_inside(r"C:\work\file.txt", r"C:\\") is True


def test_windows_path_validation_rejects_drive_relative_paths(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    try:
        filesystem_server._validate_user_path(r"C:secret.txt")
    except PermissionError as exc:
        assert "drive-relative" in str(exc)
    else:
        raise AssertionError("expected drive-relative path to be rejected")


def test_windows_path_validation_rejects_reserved_device_names(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    for path in (r"notes\NUL.txt", "NUL:", r"notes\CON:"):
        try:
            filesystem_server._validate_user_path(path)
        except PermissionError as exc:
            assert "reserved" in str(exc)
        else:
            raise AssertionError(f"expected Windows reserved device name to be rejected: {path}")


def test_austere_resource_uri_without_resolver_is_unsupported(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)

    result = filesystem_server.read_file("austere://tool-output/bash.txt")

    assert "Austere resource URIs are not supported" in result


def test_update_file_replaces_exact_text_and_returns_diff(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\nworld\n", encoding="utf-8")

    result = filesystem_server.update_file(str(tmp_path / "note.txt"), "hello", "hi")

    assert target.read_text(encoding="utf-8") == "hi\nworld\n"
    assert "Successfully updated" in result
    assert "---" in result
    assert "+++" in result
    assert "-hello" in result
    assert "+hi" in result


def test_update_file_multiple_matches_without_replace_all_is_error(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("same\nsame\n", encoding="utf-8")

    result = filesystem_server.update_file(str(tmp_path / "note.txt"), "same", "changed")

    assert target.read_text(encoding="utf-8") == "same\nsame\n"
    assert "matches 2 occurrences" in result
    assert "replace_all" in result
    assert "File was not changed" in result


def test_update_file_replace_all_replaces_all_occurrences(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("same\nsame\n", encoding="utf-8")

    result = filesystem_server.update_file(str(tmp_path / "note.txt"), "same", "changed", replace_all=True)

    assert target.read_text(encoding="utf-8") == "changed\nchanged\n"
    assert "replaced 2 occurrence(s)" in result


def test_update_file_rejects_empty_old_string(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")

    result = filesystem_server.update_file(str(tmp_path / "note.txt"), "", "changed")

    assert target.read_text(encoding="utf-8") == "hello\n"
    assert "old_string must be non-empty" in result


def test_update_file_zero_match_returns_recovery_hint(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    result = filesystem_server.update_file(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert target.read_text(encoding="utf-8") == "def hello():\n    return 1\n"
    assert "old_string not found" in result
    assert "Hint:" in result
    assert "closest existing text is line 1" in result


def test_update_file_writes_atomically_preserving_mode(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")
    target.chmod(0o640)
    mode_before = target.stat().st_mode

    filesystem_server.update_file(str(tmp_path / "note.txt"), "hello", "hi")

    assert target.read_text(encoding="utf-8") == "hi\n"
    assert target.stat().st_mode == mode_before
    assert [p.name for p in tmp_path.iterdir()] == ["note.txt"]


def test_preview_update_file_returns_diff_without_writing(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("alpha\nbeta\n", encoding="utf-8")

    result = filesystem_server.preview_update_file(str(tmp_path / "note.txt"), "alpha", "ALPHA")

    assert target.read_text(encoding="utf-8") == "alpha\nbeta\n"
    assert "Preview update" in result
    assert "-alpha" in result
    assert "+ALPHA" in result


def test_preview_update_file_mismatch_returns_hint_without_writing(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    result = filesystem_server.preview_update_file(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert target.read_text(encoding="utf-8") == "def hello():\n    return 1\n"
    assert "old_string not found" in result
    assert "Hint:" in result
    assert "closest existing text is line 1" in result


def test_preview_update_reports_match_count_and_diff(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("a\nfoo\nb\nfoo\n", encoding="utf-8")

    preview = filesystem_server.preview_update(str(tmp_path / "note.txt"), "foo", "bar", replace_all=True)

    assert preview.kind == "diff"
    assert preview.match_count == 2
    assert "-foo" in preview.diff
    assert "+bar" in preview.diff
    assert target.read_text(encoding="utf-8") == "a\nfoo\nb\nfoo\n"


def test_preview_update_mismatch_is_error_with_hint(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    preview = filesystem_server.preview_update(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert preview.kind == "error"
    assert preview.match_count == 0
    assert "not found" in preview.error
    assert "closest existing text" in preview.error


def test_preflight_update_mismatch_is_invalid(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    preflight = filesystem_server.preflight_update(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert preflight.status == "invalid"
    assert preflight.preview is not None
    assert preflight.preview.kind == "error"
    assert "old_string not found" in preflight.message
    assert "File was not changed" in preflight.message
    assert "Hint:" in preflight.message
    assert "closest existing text" in preflight.message
    assert target.read_text(encoding="utf-8") == "def hello():\n    return 1\n"


def test_preflight_update_match_is_ok_with_preview(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("a\nfoo\nb\nfoo\n", encoding="utf-8")

    preflight = filesystem_server.preflight_update(str(tmp_path / "note.txt"), "foo", "bar", replace_all=True)

    assert preflight.status == "ok"
    assert preflight.message == ""
    assert preflight.preview is not None
    assert preflight.preview.kind == "diff"
    assert preflight.preview.match_count == 2
    assert "-foo" in preflight.preview.diff
    assert "+bar" in preflight.preview.diff
    assert target.read_text(encoding="utf-8") == "a\nfoo\nb\nfoo\n"


def test_preview_write_create_vs_overwrite(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)

    create = filesystem_server.preview_write("new.txt", "fresh\n")
    assert create.kind == "create"
    assert create.content == "fresh\n"

    target = tmp_path / "exist.txt"
    target.write_text("old\n", encoding="utf-8")
    overwrite = filesystem_server.preview_write("exist.txt", "new\n")
    assert overwrite.kind == "overwrite"
    assert "-old" in overwrite.diff
    assert "+new" in overwrite.diff
    # Read-only.
    assert target.read_text(encoding="utf-8") == "old\n"


def test_list_directory_depth_does_not_follow_symlink_outside_workspace(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}_outside"
    outside.mkdir()
    try:
        (outside / "outside_secret.txt").write_text("secret", encoding="utf-8")
        (tmp_path / "inside.txt").write_text("ok", encoding="utf-8")
        try:
            (tmp_path / "link_out").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows symlink creation requires Developer Mode or elevated privileges")
            raise

        result = filesystem_server.list_directory(".", depth=3)

        assert result.startswith(str(tmp_path))
        assert "inside.txt" in result
        assert "link_out@" in result
        assert "outside_secret.txt" not in result
    finally:
        for child in outside.iterdir():
            child.unlink()
        outside.rmdir()


def test_list_directory_depth_includes_nested_paths(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / ".git" / "gk").mkdir(parents=True)
    (tmp_path / ".git" / "gk" / "config").write_text("nested", encoding="utf-8")
    (tmp_path / "config").write_text("root", encoding="utf-8")

    result = filesystem_server.list_directory(".", depth=3)

    assert result.startswith(str(tmp_path))
    assert "|-- .git/" in result
    assert "|   `-- gk/" in result
    assert "|       `-- config" in result
    assert "`-- config" in result


def test_list_directory_returns_compact_tree(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "README.md").write_text("hello", encoding="utf-8")

    result = filesystem_server.list_directory(".")

    lines = result.splitlines()
    assert lines[0] == str(tmp_path)
    assert lines[1] == "|-- src/"
    assert lines[2] == "`-- README.md"


def test_list_directory_rejects_depth_outside_allowed_range(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)

    assert filesystem_server.list_directory(".", depth=0) == "Error: depth must be between 1 and 3"
    assert filesystem_server.list_directory(".", depth=4) == "Error: depth must be between 1 and 3"


def test_find_files_matches_include_and_honors_explicit_exclude(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('ok')", encoding="utf-8")
    (tmp_path / "src" / "app.pyc").write_text("compiled", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_app(): pass", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config.py").write_text("hidden", encoding="utf-8")

    result = json.loads(filesystem_server.find_files(".", include="*.py", exclude="tests/**"))

    assert result["truncated"] is False
    assert [entry["relative_path"] for entry in result["results"]] == [".git/config.py", "src/app.py"]


def test_find_files_does_not_skip_directories_without_explicit_exclude(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("module.exports = {}", encoding="utf-8")
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "activate").write_text("activate", encoding="utf-8")

    result = json.loads(filesystem_server.find_files(".", include="*"))

    assert [entry["relative_path"] for entry in result["results"]] == [
        ".venv/bin/activate",
        "node_modules/pkg/index.js",
    ]


def test_find_files_exclude_globstar_skips_directory_prefix(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / ".git" / "objects").mkdir(parents=True)
    (tmp_path / ".git" / "objects" / "data").write_text("hidden", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("visible", encoding="utf-8")

    result = json.loads(filesystem_server.find_files(".", include="*", exclude=".git/**"))

    assert [entry["relative_path"] for entry in result["results"]] == ["src/app.py"]


def test_find_files_can_return_matching_directories(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / "austere" / "core").mkdir(parents=True)
    (tmp_path / "austere" / "core" / "runtime.py").write_text("x = 1", encoding="utf-8")

    result = json.loads(filesystem_server.find_files(".", include="austere/**", include_dirs=True))

    assert [entry["type"] for entry in result["results"]] == ["dir", "file"]
    assert [entry["relative_path"] for entry in result["results"]] == [
        "austere/core",
        "austere/core/runtime.py",
    ]


def test_grep_honors_include_exclude_literal_and_context(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("before\nvalue.*\nafter\n", encoding="utf-8")
    (tmp_path / "src" / "skip.py").write_text("value.*\n", encoding="utf-8")
    (tmp_path / "src" / "notes.txt").write_text("value.*\n", encoding="utf-8")

    result = json.loads(
        filesystem_server.grep(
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


def test_grep_single_file_honors_include_and_exclude(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / "app.py").write_text("needle\n", encoding="utf-8")

    include_miss = json.loads(filesystem_server.grep("needle", path="app.py", include="*.txt"))
    excluded = json.loads(filesystem_server.grep("needle", path="app.py", exclude="*.py"))
    included = json.loads(filesystem_server.grep("needle", path="app.py", include="*.py"))

    assert include_miss["matched"] is False
    assert include_miss["matches"] == []
    assert excluded["matched"] is False
    assert excluded["matches"] == []
    assert [match["relative_path"] for match in included["matches"]] == ["app.py"]


def test_grep_respects_max_depth(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / "top.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "deep.txt").write_text("needle\n", encoding="utf-8")

    result = json.loads(filesystem_server.grep("needle", path=".", max_depth=1))

    assert [match["relative_path"] for match in result["matches"]] == ["top.txt"]


def test_grep_context_is_completed_when_max_matches_is_reached(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    (tmp_path / "data.txt").write_text("before\nneedle\nafter\nsecond needle\n", encoding="utf-8")

    result = json.loads(filesystem_server.grep("needle", path="data.txt", max_matches=1, context_lines=1))

    assert result["match_count_returned"] == 1
    assert result["matches"][0]["context"] == [
        {"line": 1, "text": "before"},
        {"line": 2, "text": "needle"},
        {"line": 3, "text": "after"},
    ]


def test_grep_without_context_stops_streaming_at_max_matches(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "data.txt"
    target.write_text("needle\nbad\udcff\n", encoding="utf-8", errors="surrogatepass")

    result = json.loads(filesystem_server.grep("needle", path="data.txt", max_matches=1))

    assert result["match_count_returned"] == 1
    assert result["matches"][0]["text"] == "needle"
