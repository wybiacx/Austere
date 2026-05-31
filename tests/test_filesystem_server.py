from __future__ import annotations

import json

from austere.core.mcp.servers import filesystem_server


def _use_host_workspace(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(filesystem_server, "_mode", "host")
    monkeypatch.setattr(filesystem_server, "_workspace", [str(tmp_path)])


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


def test_list_directory_recursive_does_not_follow_symlink_outside_workspace(monkeypatch, tmp_path):
    _use_host_workspace(monkeypatch, tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}_outside"
    outside.mkdir()
    try:
        (outside / "outside_secret.txt").write_text("secret", encoding="utf-8")
        (tmp_path / "inside.txt").write_text("ok", encoding="utf-8")
        (tmp_path / "link_out").symlink_to(outside, target_is_directory=True)

        result = filesystem_server.list_directory(".", recursive=True)
        data = json.loads(result)
        names = [entry["name"] for entry in data["entries"]]
        types = {entry["name"]: entry["type"] for entry in data["entries"]}

        assert "inside.txt" in names
        assert "link_out" in names
        assert types["link_out"] == "symlink"
        assert "outside_secret.txt" not in names
    finally:
        for child in outside.iterdir():
            child.unlink()
        outside.rmdir()
