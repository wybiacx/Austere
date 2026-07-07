from __future__ import annotations

import ntpath

from austere.core.tools.implementations.filesystem import paths
from austere.core.tools.implementations.filesystem.reads import read_file
from austere.core.tools.implementations.filesystem.state import configure
from austere.core.tools.implementations.filesystem.writes import write_file


def _use_host_workspace(tmp_path) -> None:
    configure(mode="host", workspace=[str(tmp_path)])


def _use_windows_path_semantics(monkeypatch) -> None:
    monkeypatch.setattr(paths, "_PATH", ntpath)
    monkeypatch.setattr(paths, "_IS_WINDOWS", True)


def test_windows_inside_check_is_case_insensitive(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    assert paths._is_inside(r"c:\work\project\file.txt", r"C:\Work\Project") is True


def test_windows_inside_check_rejects_different_drive(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    assert paths._is_inside(r"D:\work\file.txt", r"C:\work") is False


def test_windows_inside_check_accepts_drive_root(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    assert paths._is_inside(r"C:\work\file.txt", r"C:\\") is True


def test_windows_path_validation_rejects_drive_relative_paths(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    try:
        paths._validate_user_path(r"C:secret.txt")
    except PermissionError as exc:
        assert "drive-relative" in str(exc)
    else:
        raise AssertionError("expected drive-relative path to be rejected")


def test_windows_path_validation_rejects_reserved_device_names(monkeypatch):
    _use_windows_path_semantics(monkeypatch)

    for path in (r"notes\NUL.txt", "NUL:", r"notes\CON:"):
        try:
            paths._validate_user_path(path)
        except PermissionError as exc:
            assert "reserved" in str(exc)
        else:
            raise AssertionError(f"expected Windows reserved device name to be rejected: {path}")


def test_austere_resource_uri_without_resolver_is_unsupported(tmp_path):
    _use_host_workspace(tmp_path)

    result = read_file("austere://tool-output/bash.txt")

    assert "Austere resource URIs are not supported" in result


def test_sandbox_mode_scopes_to_workspace_like_host(tmp_path):
    (tmp_path / "note.txt").write_text("hello\n", encoding="utf-8")
    configure(mode="sandbox", workspace=[str(tmp_path)])

    assert "hello" in read_file("note.txt")
    assert "outside allowed workspace" in read_file("/etc/hosts")

    configure(mode="host", workspace=[str(tmp_path)])


def test_sandbox_mode_requires_workspace():
    try:
        configure(mode="sandbox")
    except ValueError as exc:
        assert "workspace" in str(exc)
    else:
        raise AssertionError("expected sandbox mode without workspace to be rejected")


def test_readonly_roots_provider_failure_is_fail_closed(tmp_path):
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")

    def failing_roots() -> list[str]:
        raise RuntimeError("boom")

    configure(mode="host", workspace=[str(tmp_path)], readonly_roots_provider=failing_roots)

    assert "could not resolve read-only filesystem roots" in read_file(str(target))
    assert "could not resolve read-only filesystem roots" in write_file(str(target), "changed\n")
    assert target.read_text(encoding="utf-8") == "hello\n"
