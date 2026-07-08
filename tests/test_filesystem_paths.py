from __future__ import annotations

import ntpath

from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.implementations.filesystem import paths
from austere.core.tools.implementations.filesystem.paths import is_path_in_scope
from austere.core.tools.implementations.filesystem.reads import read_file
from austere.core.tools.implementations.filesystem.state import configure
from austere.core.tools.implementations.filesystem.toolset import FilesystemToolset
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


def test_sandbox_mode_matches_host_for_fs_tools(tmp_path):
    # fs tools never go through the OS sandbox, so sandbox and host behave
    # identically: in-scope reads work and out-of-scope reads are allowed
    # (option B — reads放行). Out-of-scope WRITE gating is via tool risk, not a
    # hard _resolve error (see test_out_of_scope_write_*).
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "note.txt").write_text("hello\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("out\n", encoding="utf-8")

    configure(mode="sandbox", workspace=[str(ws)])
    assert "hello" in read_file("note.txt")
    assert "out" in read_file(str(outside))

    configure(mode="host", workspace=[str(ws)])
    assert "hello" in read_file("note.txt")
    assert "out" in read_file(str(outside))


def test_is_path_in_scope(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    state = FilesystemToolset(mode="host", workspace=[str(ws)])._state

    assert is_path_in_scope(str(ws / "a.txt"), state) is True
    assert is_path_in_scope("a.txt", state) is True  # relative → joined to workspace
    assert is_path_in_scope(str(tmp_path / "outside.txt"), state) is False
    # A relative ".." must be resolved before the check — it escapes the
    # workspace and must read as out-of-scope (P1-2), not auto-approved.
    assert is_path_in_scope("../outside.txt", state) is False
    assert is_path_in_scope("sub/../../outside.txt", state) is False
    assert is_path_in_scope("austere://memory/notes", state) is True  # resource URI
    assert is_path_in_scope("bad\x00path", state) is False  # invalid → conservative out-of-scope


def test_resolve_out_of_scope_risk_gates_reads_and_writes(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    toolset = FilesystemToolset(mode="host", workspace=[str(ws)])

    # write arg (file_path) and read arg (path) both gated; in-scope → static.
    assert toolset.resolve_out_of_scope_risk({"file_path": str(ws / "a.txt")}) is None
    assert toolset.resolve_out_of_scope_risk({"file_path": str(tmp_path / "out.txt")}) == RiskLevel.DANGEROUS
    assert toolset.resolve_out_of_scope_risk({"path": str(ws / "sub")}) is None
    assert toolset.resolve_out_of_scope_risk({"path": str(tmp_path / "elsewhere")}) == RiskLevel.DANGEROUS
    assert toolset.resolve_out_of_scope_risk({"file_path": "../out.txt"}) == RiskLevel.DANGEROUS
    assert toolset.resolve_out_of_scope_risk({}) is None  # no path → static risk


def test_out_of_scope_write_resolves_instead_of_erroring(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "out.txt"
    toolset = FilesystemToolset(mode="host", workspace=[str(ws)])

    result = toolset.write_file(str(outside), "hi\n")

    assert "outside allowed workspace" not in str(result)
    assert outside.read_text(encoding="utf-8") == "hi\n"


def test_readonly_store_still_blocks_write_when_out_of_scope_allowed(tmp_path):
    # require_in_scope=False must NOT relax the read-only tool-output-store guard.
    ws = tmp_path / "ws"
    ws.mkdir()
    ro = tmp_path / "ro"
    ro.mkdir()
    toolset = FilesystemToolset(mode="host", workspace=[str(ws)], readonly_roots=[str(ro)])

    result = toolset.write_file(str(ro / "x.txt"), "no\n")

    assert "read-only tool output store" in str(result)
    assert not (ro / "x.txt").exists()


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
