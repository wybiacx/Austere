"""Tests for austere.core.tools.implementations.git.provider — registration and risk resolution."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from tests.helpers.git_tools import _init_repo, _make_commit

# ── Registration ──────────────────────────────────────────────────────────


class TestRegistration:
    def test_all_five_tools_registered(self):
        from austere.core.tools.implementations.git import build_git_provider

        provider = build_git_provider()
        names = {d.name for d in provider.list()}
        assert names == {"git_status", "git_log", "git_diff", "git_show", "git_refs"}

    def test_all_reads_fs(self):
        from austere.core.tools.contracts.provider import RiskLevel
        from austere.core.tools.implementations.git import build_git_provider

        provider = build_git_provider()
        for d in provider.list():
            assert d.risk == RiskLevel.READS_FS, f"{d.name} risk is {d.risk}"

    def test_all_tools_use_foreground_persistence(self):
        from austere.core.tools.contracts.provider import OutputPersistenceKind
        from austere.core.tools.implementations.git import build_git_provider

        provider = build_git_provider()
        for d in provider.list():
            assert d.output_handling.persistence == OutputPersistenceKind.FOREGROUND, d.name

    def test_context_economy_parameters_registered(self):
        from austere.core.tools.implementations.git import build_git_provider

        provider = build_git_provider()
        properties = {d.name: d.schema["properties"] for d in provider.list()}
        assert "include_body" in properties["git_log"]
        assert "stat" in properties["git_diff"]
        assert "stat" in properties["git_show"]
        # House style: defaults documented in prose, never as a schema key.
        for schema in (
            properties["git_log"]["include_body"],
            properties["git_diff"]["stat"],
            properties["git_show"]["stat"],
        ):
            assert schema["type"] == "boolean"
            assert "default" not in schema

    def test_all_git_tools_carry_out_of_scope_resolver(self):
        from austere.core.tools.implementations.git import build_git_provider
        from austere.core.tools.implementations.git.provider import GitToolset

        provider = build_git_provider()
        for d in provider.list():
            assert d.resolve_risk is not None, f"{d.name} has no risk resolver"
            assert d.resolve_risk.__func__ is GitToolset.resolve_out_of_scope_risk


class TestOutOfScopeRiskResolver:
    """repo_path outside every workspace root escalates to DANGEROUS so it
    needs approval (denied outright in read-only subagent runs); in-scope
    and absent targets keep the static READS_FS."""

    def _toolset(self, workspace: Path):
        from austere.core.tools.implementations.git.provider import GitToolset

        return GitToolset(workspace=[str(workspace)])

    def test_absent_or_invalid_repo_path_keeps_static_risk(self, tmp_path: Path):
        toolset = self._toolset(tmp_path)
        assert toolset.resolve_out_of_scope_risk({}) is None
        assert toolset.resolve_out_of_scope_risk({"repo_path": ""}) is None
        assert toolset.resolve_out_of_scope_risk({"repo_path": 42}) is None

    def test_in_scope_paths_keep_static_risk(self, tmp_path: Path):
        toolset = self._toolset(tmp_path)
        (tmp_path / "sub").mkdir()
        assert toolset.resolve_out_of_scope_risk({"repo_path": "sub"}) is None
        assert toolset.resolve_out_of_scope_risk({"repo_path": str(tmp_path / "sub")}) is None
        assert toolset.resolve_out_of_scope_risk({"repo_path": str(tmp_path)}) is None

    def test_out_of_scope_paths_escalate(self, tmp_path: Path):
        from austere.core.tools.contracts.provider import RiskLevel

        workspace = tmp_path / "workspace"
        outside = tmp_path / "outside"
        workspace.mkdir()
        outside.mkdir()
        toolset = self._toolset(workspace)

        assert toolset.resolve_out_of_scope_risk({"repo_path": str(outside)}).risk == RiskLevel.DANGEROUS
        assert toolset.resolve_out_of_scope_risk({"repo_path": "../outside"}).risk == RiskLevel.DANGEROUS
        assert toolset.resolve_out_of_scope_risk({"repo_path": "/"}).risk == RiskLevel.DANGEROUS

    @pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
    def test_symlink_escape_escalates(self, tmp_path: Path):
        from austere.core.tools.contracts.provider import RiskLevel

        workspace = tmp_path / "workspace"
        outside = tmp_path / "outside"
        workspace.mkdir()
        outside.mkdir()
        (workspace / "sneaky").symlink_to(outside)
        toolset = self._toolset(workspace)

        assert toolset.resolve_out_of_scope_risk({"repo_path": "sneaky"}).risk == RiskLevel.DANGEROUS

    def test_multi_root_workspace_uses_any_root(self, tmp_path: Path):
        from austere.core.tools.implementations.git.provider import GitToolset

        first = tmp_path / "first"
        second = tmp_path / "second"
        first.mkdir()
        second.mkdir()
        toolset = GitToolset(workspace=[str(first), str(second)])

        assert toolset.resolve_out_of_scope_risk({"repo_path": str(second)}) is None


class TestConfinedRiskResolver:
    """confine_to_workspace also checks the DISCOVERED git root: a workspace
    nested inside a larger repository must not walk up and expose sibling
    content on unattended (subagent) surfaces. The default keeps the walk-up
    for the interactive monorepo-subdirectory workflow."""

    def _nested_workspace(self, tmp_path: Path) -> Path:
        outer = tmp_path / "outer"
        workspace = outer / "packages" / "ws"
        workspace.mkdir(parents=True)
        _init_repo(outer)
        return workspace

    def test_default_calls_escalate_when_root_is_outside(self, tmp_path: Path):
        from austere.core.tools.contracts.provider import RiskLevel
        from austere.core.tools.implementations.git.provider import GitToolset

        workspace = self._nested_workspace(tmp_path)
        confined = GitToolset(workspace=[str(workspace)], confine_to_workspace=True)
        relaxed = GitToolset(workspace=[str(workspace)])

        # No repo_path: the default repo IS the outer repository.
        assert confined.resolve_out_of_scope_risk({}).risk == RiskLevel.DANGEROUS
        # In-scope repo_path whose root still lies outside escalates too.
        assert confined.resolve_out_of_scope_risk({"repo_path": str(workspace)}).risk == RiskLevel.DANGEROUS
        # The interactive default keeps the walk-up unescalated.
        assert relaxed.resolve_out_of_scope_risk({}) is None

    def test_workspace_that_is_its_own_repo_stays_static(self, tmp_path: Path):
        from austere.core.tools.implementations.git.provider import GitToolset

        _init_repo(tmp_path)
        (tmp_path / "sub").mkdir()
        toolset = GitToolset(workspace=[str(tmp_path)], confine_to_workspace=True)

        assert toolset.resolve_out_of_scope_risk({}) is None
        assert toolset.resolve_out_of_scope_risk({"repo_path": "sub"}) is None

    def test_non_repository_workspace_defers_to_tool_error(self, tmp_path: Path):
        from austere.core.tools.implementations.git.provider import GitToolset

        # No .git anywhere under tmp isolation: not a security question, the
        # tool body reports "no git repository" itself.
        toolset = GitToolset(workspace=[str(tmp_path)], confine_to_workspace=True)

        assert toolset.resolve_out_of_scope_risk({}) is None


@pytest.mark.asyncio
async def test_first_party_git_status_uses_configured_workspace_not_process_cwd(tmp_path: Path):
    cwd_repo = tmp_path / "cwd_repo"
    workspace_repo = tmp_path / "workspace_repo"
    cwd_repo.mkdir()
    workspace_repo.mkdir()
    _init_repo(cwd_repo)
    _init_repo(workspace_repo)
    (cwd_repo / "cwd_only.txt").write_text("cwd\n")
    (workspace_repo / "workspace_only.txt").write_text("workspace\n")

    original_cwd = os.getcwd()
    os.chdir(cwd_repo)
    try:
        provider = build_first_party_provider(
            FirstPartyToolConfig(workspace=[str(workspace_repo)], git_tools_enabled=True)
        )
        result = await provider.invoke("git_status", {})
    finally:
        os.chdir(original_cwd)

    status = json.loads(result.text)
    assert status["untracked"] == ["workspace_only.txt"]


# The two tests below invoke the provider directly, bypassing ToolExecutor
# risk resolution: they pin the FUNCTIONAL contract (out-of-workspace repos
# stay readable). The approval gate lives in resolve_out_of_scope_risk and is
# enforced at the executor layer (see TestOutOfScopeRiskResolver).


@pytest.mark.asyncio
async def test_first_party_git_status_accepts_repo_path_outside_workspace(tmp_path: Path):
    workspace_repo = tmp_path / "workspace_repo"
    outside_repo = tmp_path / "outside_repo"
    workspace_repo.mkdir()
    outside_repo.mkdir()
    _init_repo(workspace_repo)
    _init_repo(outside_repo)
    (outside_repo / "outside_only.txt").write_text("outside\n")

    provider = build_first_party_provider(FirstPartyToolConfig(workspace=[str(workspace_repo)], git_tools_enabled=True))
    result = await provider.invoke("git_status", {"repo_path": str(outside_repo)})

    status = json.loads(result.text)
    assert status["untracked"] == ["outside_only.txt"]


@pytest.mark.asyncio
async def test_first_party_git_tools_accept_repo_path_outside_workspace(tmp_path: Path):
    workspace_repo = tmp_path / "workspace_repo"
    outside_repo = tmp_path / "outside_repo"
    workspace_repo.mkdir()
    outside_repo.mkdir()
    _init_repo(workspace_repo)
    _init_repo(outside_repo)
    (outside_repo / "outside.py").write_text("print('one')\n")
    subprocess.run(["git", "add", "outside.py"], cwd=outside_repo, capture_output=True, check=True)
    _make_commit(outside_repo, "feat: add outside marker")
    (outside_repo / "outside.py").write_text("print('two')\n")
    subprocess.run(["git", "tag", "outside-v1"], cwd=outside_repo, capture_output=True, check=True)

    provider = build_first_party_provider(FirstPartyToolConfig(workspace=[str(workspace_repo)], git_tools_enabled=True))

    log_result = await provider.invoke("git_log", {"repo_path": str(outside_repo), "max_count": 5})
    diff_result = await provider.invoke("git_diff", {"repo_path": str(outside_repo)})
    show_result = await provider.invoke("git_show", {"repo_path": str(outside_repo), "ref": "HEAD"})
    refs_result = await provider.invoke("git_refs", {"repo_path": str(outside_repo), "ref_type": "tags"})

    assert "feat: add outside marker" in log_result.text
    assert "outside.py" in diff_result.text
    assert "feat: add outside marker" in show_result.text
    assert "outside-v1" in refs_result.text


@pytest.mark.asyncio
async def test_first_party_git_context_economy_params_plumb_through(tmp_path: Path):
    """Guards the GitToolset kwarg plumbing that commands-level tests bypass."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    (repo / "a.py").write_text("print('one')\n")
    subprocess.run(["git", "add", "a.py"], cwd=repo, capture_output=True, check=True)
    _make_commit(repo, "feat: add a.py\n\nbody marker text")
    (repo / "a.py").write_text("print('two')\n")

    provider = build_first_party_provider(FirstPartyToolConfig(workspace=[str(repo)], git_tools_enabled=True))

    default_log = await provider.invoke("git_log", {})
    body_log = await provider.invoke("git_log", {"include_body": True})
    stat_diff = await provider.invoke("git_diff", {"stat": True})
    stat_show = await provider.invoke("git_show", {"ref": "HEAD", "stat": True})

    assert "body marker text" not in default_log.text
    assert "body marker text" in body_log.text
    assert "File-level summary" in stat_diff.text
    assert "diff --git" not in stat_diff.text
    assert "feat: add a.py" in stat_show.text
    assert "diff --git" not in stat_show.text
