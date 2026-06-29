from __future__ import annotations

from austere.core.tools.implementations.filesystem.state import configure
from austere.core.tools.implementations.filesystem.writes import (
    preflight_update,
    preflight_write,
    preview_update,
    preview_update_file,
    preview_write,
    update_file,
    write_file,
)


def _use_host_workspace(tmp_path) -> None:
    configure(mode="host", workspace=[str(tmp_path)])


def test_write_file_writes_absolute_path_and_reports_chars(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"

    result = write_file(str(target), "hé\n")

    assert target.read_text(encoding="utf-8") == "hé\n"
    assert "Successfully wrote 3 chars" in result


def test_write_file_resolves_relative_plain_paths_against_workspace(tmp_path):
    _use_host_workspace(tmp_path)

    result = write_file("note.txt", "hello\n")

    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "hello\n"
    assert "Successfully wrote 6 chars" in result


def test_update_file_replaces_exact_text_and_returns_diff(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\nworld\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "hello", "hi")

    assert target.read_text(encoding="utf-8") == "hi\nworld\n"
    assert "Successfully updated" in result
    assert "---" in result
    assert "+++" in result
    assert "-hello" in result
    assert "+hi" in result


def test_update_file_resolves_relative_plain_paths_against_workspace(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")

    result = update_file("note.txt", "hello", "hi")

    assert target.read_text(encoding="utf-8") == "hi\n"
    assert "Successfully updated" in result
    assert str(target) in result


def test_update_file_multiple_matches_without_replace_all_is_error(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("same\nsame\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "same", "changed")

    assert target.read_text(encoding="utf-8") == "same\nsame\n"
    assert "matches 2 occurrences" in result
    assert "replace_all" in result
    assert "File was not changed" in result


def test_update_file_replace_all_replaces_all_occurrences(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("same\nsame\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "same", "changed", replace_all=True)

    assert target.read_text(encoding="utf-8") == "changed\nchanged\n"
    assert "replaced 2 occurrence(s)" in result


def test_update_file_rejects_empty_old_string(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "", "changed")

    assert target.read_text(encoding="utf-8") == "hello\n"
    assert "old_string must be non-empty" in result


def test_update_file_zero_match_returns_recovery_hint(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert target.read_text(encoding="utf-8") == "def hello():\n    return 1\n"
    assert "old_string not found" in result
    assert "Hint:" in result
    assert "closest existing text is line 1" in result


def test_update_file_writes_atomically_preserving_mode(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")
    target.chmod(0o640)
    mode_before = target.stat().st_mode

    update_file(str(tmp_path / "note.txt"), "hello", "hi")

    assert target.read_text(encoding="utf-8") == "hi\n"
    assert target.stat().st_mode == mode_before
    assert [p.name for p in tmp_path.iterdir()] == ["note.txt"]


def test_preview_update_file_returns_diff_without_writing(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("alpha\nbeta\n", encoding="utf-8")

    result = preview_update_file(str(tmp_path / "note.txt"), "alpha", "ALPHA")

    assert target.read_text(encoding="utf-8") == "alpha\nbeta\n"
    assert "Preview update" in result
    assert "-alpha" in result
    assert "+ALPHA" in result


def test_preview_update_file_resolves_relative_plain_paths_without_writing(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("alpha\n", encoding="utf-8")

    result = preview_update_file("note.txt", "alpha", "ALPHA")

    assert target.read_text(encoding="utf-8") == "alpha\n"
    assert "Preview update" in result
    assert str(target) in result
    assert "-alpha" in result
    assert "+ALPHA" in result


def test_preview_update_file_mismatch_returns_hint_without_writing(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    result = preview_update_file(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert target.read_text(encoding="utf-8") == "def hello():\n    return 1\n"
    assert "old_string not found" in result
    assert "Hint:" in result
    assert "closest existing text is line 1" in result


def test_preview_update_reports_match_count_and_diff(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("a\nfoo\nb\nfoo\n", encoding="utf-8")

    preview = preview_update("note.txt", "foo", "bar", replace_all=True)

    assert preview.kind == "diff"
    assert preview.match_count == 2
    assert "-foo" in preview.diff
    assert "+bar" in preview.diff
    assert target.read_text(encoding="utf-8") == "a\nfoo\nb\nfoo\n"


def test_preview_update_mismatch_is_error_with_hint(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    preview = preview_update(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert preview.kind == "error"
    assert preview.match_count == 0
    assert "not found" in preview.error
    assert "closest existing text" in preview.error


def test_preflight_update_mismatch_is_invalid(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    preflight = preflight_update(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert preflight.status == "invalid"
    assert preflight.preview is not None
    assert preflight.preview.kind == "error"
    assert "old_string not found" in preflight.message
    assert "File was not changed" in preflight.message
    assert "Hint:" in preflight.message
    assert "closest existing text" in preflight.message
    assert target.read_text(encoding="utf-8") == "def hello():\n    return 1\n"


def test_preflight_update_match_is_ok_with_preview(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("a\nfoo\nb\nfoo\n", encoding="utf-8")

    preflight = preflight_update("note.txt", "foo", "bar", replace_all=True)

    assert preflight.status == "ok"
    assert preflight.message == ""
    assert preflight.preview is not None
    assert preflight.preview.kind == "diff"
    assert preflight.preview.match_count == 2
    assert "-foo" in preflight.preview.diff
    assert "+bar" in preflight.preview.diff
    assert target.read_text(encoding="utf-8") == "a\nfoo\nb\nfoo\n"


def test_preview_write_create_vs_overwrite_with_absolute_paths(tmp_path):
    _use_host_workspace(tmp_path)

    create = preview_write(str(tmp_path / "new.txt"), "fresh\n")
    assert create.kind == "create"
    assert create.content == "fresh\n"

    target = tmp_path / "exist.txt"
    target.write_text("old\n", encoding="utf-8")
    overwrite = preview_write(str(target), "new\n")
    assert overwrite.kind == "overwrite"
    assert "-old" in overwrite.diff
    assert "+new" in overwrite.diff
    assert target.read_text(encoding="utf-8") == "old\n"


def test_preview_write_resolves_relative_plain_paths_like_write_file(tmp_path):
    _use_host_workspace(tmp_path)

    preview = preview_write("new.txt", "fresh\n")
    preflight = preflight_write("new.txt", "fresh\n")

    assert preview.kind == "create"
    assert preview.path == str(tmp_path / "new.txt")
    assert preview.content == "fresh\n"
    assert preflight.status == "ok"
