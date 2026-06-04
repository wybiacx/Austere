from __future__ import annotations

import ntpath

import pytest

from austere.core.mcp.servers import filesystem_server


def _use_host_workspace(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(filesystem_server, "_mode", "host")
    monkeypatch.setattr(filesystem_server, "_workspace", [str(tmp_path)])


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


def test_update_file_replaces_exact_text_and_returns_diff(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\nworld\n", encoding="utf-8")

    result = filesystem_server.update_file("note.txt", "hello", "hi")

    assert target.read_text(encoding="utf-8") == "hi\nworld\n"
    assert "Successfully updated" in result
    assert "---" in result
    assert "+++" in result
    assert "-hello" in result
    assert "+hi" in result


def test_update_file_does_not_write_when_match_count_is_unexpected(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("same\nsame\n", encoding="utf-8")

    result = filesystem_server.update_file("note.txt", "same", "changed")

    assert target.read_text(encoding="utf-8") == "same\nsame\n"
    assert "expected 1 replacement(s)" in result
    assert "found 2" in result


def test_update_file_can_replace_expected_multiple_matches(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("same\nsame\n", encoding="utf-8")

    result = filesystem_server.update_file(
        "note.txt",
        "same",
        "changed",
        expected_replacements=2,
    )

    assert target.read_text(encoding="utf-8") == "changed\nchanged\n"
    assert "2 replacement(s)" in result


def test_update_file_rejects_empty_old_text(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")

    result = filesystem_server.update_file("note.txt", "", "changed")

    assert target.read_text(encoding="utf-8") == "hello\n"
    assert "old_text must be non-empty" in result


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
