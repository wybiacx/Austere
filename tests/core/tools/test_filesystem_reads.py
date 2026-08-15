from __future__ import annotations

import json

import pytest

from austere.core.tools.implementations.filesystem.reads import file_info, list_directory, read_file
from austere.core.tools.implementations.filesystem.state import configure


def _use_host_workspace(tmp_path) -> None:
    configure(mode="host", workspace=[str(tmp_path)])


def test_read_file_returns_numbered_lines_with_offset_and_limit(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")

    assert read_file(str(target), offset=2, limit=1) == "2\ttwo"


def test_read_file_resolves_relative_plain_paths_against_workspace(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello", encoding="utf-8")

    assert read_file("note.txt") == "1\thello"


def test_read_file_reports_decode_failure(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "data.bin"
    target.write_bytes(b"\xff")

    result = read_file(str(target))

    assert "cannot decode" in result
    assert "UTF-8" in result


def test_list_directory_depth_does_not_follow_symlink_outside_workspace(tmp_path):
    _use_host_workspace(tmp_path)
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

        result = list_directory(".", depth=3)

        assert result.startswith(str(tmp_path))
        assert "inside.txt" in result
        assert "link_out@" in result
        assert "outside_secret.txt" not in result
    finally:
        for child in outside.iterdir():
            child.unlink()
        outside.rmdir()


def test_list_directory_depth_includes_nested_paths(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / ".git" / "gk").mkdir(parents=True)
    (tmp_path / ".git" / "gk" / "config").write_text("nested", encoding="utf-8")
    (tmp_path / "config").write_text("root", encoding="utf-8")

    result = list_directory(".", depth=3)

    assert result.startswith(str(tmp_path))
    assert "|-- .git/" in result
    assert "|   `-- gk/" in result
    assert "|       `-- config" in result
    assert "`-- config" in result


def test_list_directory_returns_compact_tree(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "README.md").write_text("hello", encoding="utf-8")

    result = list_directory(".")

    lines = result.splitlines()
    assert lines[0] == str(tmp_path)
    assert lines[1] == "|-- src/"
    assert lines[2] == "`-- README.md"


def test_list_directory_rejects_depth_outside_allowed_range(tmp_path):
    _use_host_workspace(tmp_path)

    assert list_directory(".", depth=0) == "Error: depth must be between 1 and 3"
    assert list_directory(".", depth=4) == "Error: depth must be between 1 and 3"


def test_file_info_returns_metadata_json(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello", encoding="utf-8")

    info = json.loads(file_info(str(target)))

    assert info["path"] == str(target)
    assert info["exists"] is True
    assert info["type"] == "file"
    assert info["size"] == 5
    assert "modified" in info
    assert "accessed" in info
