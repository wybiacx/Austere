from __future__ import annotations

import ntpath

from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.implementations.filesystem import paths
from austere.core.tools.implementations.filesystem.paths import is_git_metadata_path, is_path_in_scope
from austere.core.tools.implementations.filesystem.reads import read_file
from austere.core.tools.implementations.filesystem.state import configure
from austere.core.tools.implementations.filesystem.toolset import FilesystemToolset
from austere.core.tools.implementations.filesystem.writes import write_file
from austere.core.tools.implementations.shared import path_scope


def _use_host_workspace(tmp_path) -> None:
    configure(mode="host", workspace=[str(tmp_path)])


def _use_windows_path_semantics(monkeypatch) -> None:
    monkeypatch.setattr(paths, "_PATH", ntpath)
    monkeypatch.setattr(paths, "_IS_WINDOWS", True)
    # The containment primitives live in the shared path_scope module (also
    # used by the git repo_path resolver); patch its path module alongside.
    monkeypatch.setattr(path_scope, "_PATH", ntpath)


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
    assert toolset.resolve_out_of_scope_risk({"file_path": str(tmp_path / "out.txt")}).risk == RiskLevel.DANGEROUS
    assert toolset.resolve_out_of_scope_risk({"path": str(ws / "sub")}) is None
    assert toolset.resolve_out_of_scope_risk({"path": str(tmp_path / "elsewhere")}).risk == RiskLevel.DANGEROUS
    assert toolset.resolve_out_of_scope_risk({"file_path": "../out.txt"}).risk == RiskLevel.DANGEROUS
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

    assert "read-only managed store" in str(result)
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


def test_is_git_metadata_path(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    (ws / ".git" / "hooks").mkdir()
    (ws / ".github").mkdir()
    state = FilesystemToolset(mode="host", workspace=[str(ws)])._state

    assert is_git_metadata_path(str(ws / ".git"), state) is True  # the entry itself
    assert is_git_metadata_path(str(ws / ".git" / "config"), state) is True
    assert is_git_metadata_path(str(ws / ".git" / "hooks" / "pre-commit"), state) is True
    assert is_git_metadata_path(".git/config", state) is True  # relative → joined to workspace
    assert is_git_metadata_path(str(ws / "sub" / ".git" / "HEAD"), state) is True  # nested repo
    # Working-tree siblings that merely start with ".git" stay ordinary content.
    assert is_git_metadata_path(str(ws / ".gitignore"), state) is False
    assert is_git_metadata_path(str(ws / ".gitattributes"), state) is False
    assert is_git_metadata_path(str(ws / ".github" / "wf.yml"), state) is False
    assert is_git_metadata_path("austere://memory/notes", state) is False  # resource URI
    assert is_git_metadata_path("bad\x00path", state) is True  # invalid → conservative escalation


def test_is_git_metadata_path_resolves_symlink_into_git(tmp_path, create_symlink):
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    (ws / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    link = ws / "innocent.txt"
    create_symlink(link, ws / ".git" / "config")
    state = FilesystemToolset(mode="host", workspace=[str(ws)])._state

    # Classified by where the path actually lands, not by its spelling.
    assert is_git_metadata_path(str(link), state) is True


def test_resolve_write_risk_escalates_git_metadata_targets(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    toolset = FilesystemToolset(mode="host", workspace=[str(ws)])

    assert toolset.resolve_write_risk({"file_path": str(ws / ".git" / "config")}).risk == RiskLevel.DANGEROUS
    assert toolset.resolve_write_risk({"file_path": str(ws / ".git")}).risk == RiskLevel.DANGEROUS
    assert toolset.resolve_write_risk({"file_path": ".git/hooks/pre-commit"}).risk == RiskLevel.DANGEROUS
    # Ordinary working-tree writes keep the static WRITES_FS risk.
    assert toolset.resolve_write_risk({"file_path": str(ws / "a.txt")}) is None
    assert toolset.resolve_write_risk({"file_path": str(ws / ".gitignore")}) is None
    # Out-of-scope escalation is preserved (delegated, not replaced).
    assert toolset.resolve_write_risk({"file_path": str(tmp_path / "out.txt")}).risk == RiskLevel.DANGEROUS
    assert toolset.resolve_write_risk({}) is None
    # The read resolver stays git-agnostic: reads of .git content are routine.
    assert toolset.resolve_out_of_scope_risk({"file_path": str(ws / ".git" / "config")}) is None


def test_write_tools_use_write_risk_resolver(tmp_path):
    from austere.core.tools.implementations.filesystem.provider import build_filesystem_provider

    ws = tmp_path / "ws"
    ws.mkdir()
    provider = build_filesystem_provider(mode="host", workspace=[str(ws)])
    definitions = {d.name: d for d in provider.list()}

    assert definitions["write_file"].resolve_risk.__func__ is FilesystemToolset.resolve_write_risk
    assert definitions["update_file"].resolve_risk.__func__ is FilesystemToolset.resolve_write_risk
    # Read tools keep the scope-only resolver: .git reads must not escalate.
    assert definitions["read_file"].resolve_risk.__func__ is FilesystemToolset.resolve_out_of_scope_risk


def test_is_git_metadata_path_symlinked_git(tmp_path, create_symlink):
    # `.git` itself is a symlink: realpath loses the .git segment, so the
    # lexical axis must catch the spelled path and the semantic axis (shared
    # discovery) must catch direct writes into the link's target dir.
    ws = tmp_path / "ws"
    (ws / "metadata" / "hooks").mkdir(parents=True)
    create_symlink(ws / ".git", "metadata", target_is_directory=True)
    state = FilesystemToolset(mode="host", workspace=[str(ws)])._state

    assert is_git_metadata_path(str(ws / ".git" / "hooks" / "pre-commit"), state) is True  # lexical
    assert is_git_metadata_path(".git/config", state) is True  # lexical, relative
    assert is_git_metadata_path(str(ws / "metadata" / "hooks" / "pre-commit"), state) is True  # semantic
    assert is_git_metadata_path(str(ws / "ordinary.txt"), state) is False


def test_is_git_metadata_path_separate_git_dir(tmp_path):
    # `git init --separate-git-dir` layout: gitdir lives at a non-.git-named
    # workspace path reachable only via the pointer file. Only the semantic
    # axis can classify writes into it.
    ws = tmp_path / "ws"
    (ws / "gitrepo" / "hooks").mkdir(parents=True)
    (ws / ".git").write_text(f"gitdir: {ws / 'gitrepo'}\n", encoding="utf-8")
    toolset = FilesystemToolset(mode="host", workspace=[str(ws)])

    assert is_git_metadata_path(str(ws / "gitrepo" / "hooks" / "pre-commit"), toolset._state) is True
    assert is_git_metadata_path(str(ws / ".git"), toolset._state) is True  # the pointer file
    assert is_git_metadata_path(str(ws / "other.txt"), toolset._state) is False
    # End-to-end through the write resolver: this is the exact P1 bypass.
    assert (
        toolset.resolve_write_risk({"file_path": str(ws / "gitrepo" / "hooks" / "pre-commit")}).risk
        == RiskLevel.DANGEROUS
    )
