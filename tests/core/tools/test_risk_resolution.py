from __future__ import annotations

import os
from dataclasses import asdict, replace

import pytest

from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel, RiskReason, RiskResolution
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import InMemoryToolInvocationJournal, ToolInvocationRecord
from austere.core.tools.flow.policy import ApprovalMode, build_default_tool_policy
from austere.core.tools.implementations.filesystem import paths
from austere.core.tools.implementations.filesystem.toolset import FilesystemToolset
from austere.core.tools.implementations.git.provider import GitToolset
from austere.core.tools.providers.local import LocalToolProvider


@pytest.mark.parametrize("write", [False, True])
def test_filesystem_resolution_carries_effective_target(tmp_path, write):
    ws = tmp_path / "workspace"
    ws.mkdir()
    tools = FilesystemToolset(mode="host", workspace=[str(ws)])
    resolve = tools.resolve_write_risk if write else tools.resolve_out_of_scope_risk
    expected = RiskResolution(
        RiskLevel.DANGEROUS, RiskReason.OUTSIDE_WORKSPACE, os.path.realpath(tmp_path / "MixedCase.txt")
    )
    assert resolve({"file_path": "../MixedCase.txt"}) == expected
    assert resolve({"path": str(tmp_path / "MixedCase.txt")}) == expected
    assert resolve({"file_path": "austere://memory/test.md"}) is None
    assert resolve({"file_path": "bad\x00path"}) == RiskResolution(RiskLevel.DANGEROUS, target="bad\x00path")


def test_git_metadata_reason_and_scope_priority(tmp_path):
    ws = tmp_path / "workspace"
    (ws / ".git").mkdir(parents=True)
    tools = FilesystemToolset(mode="host", workspace=[str(ws)])
    resolution = tools.resolve_write_risk({"file_path": ".git/config"})
    assert resolution == RiskResolution(
        RiskLevel.DANGEROUS, RiskReason.GIT_METADATA, os.path.realpath(ws / ".git/config")
    )
    outside = tools.resolve_write_risk({"file_path": "../external/.git/config"})
    assert outside.reason == RiskReason.OUTSIDE_WORKSPACE
    assert tools.resolve_out_of_scope_risk({"file_path": ".git/config"}) is None


def test_metadata_discovery_failure_escalates_without_claiming_known_reason(tmp_path, monkeypatch):
    def fail(_roots):
        raise OSError("unavailable")

    monkeypatch.setattr(paths, "discover_git_metadata_paths", fail)
    tools = FilesystemToolset(mode="host", workspace=[str(tmp_path)])
    assert tools.resolve_write_risk({"file_path": "ordinary.txt"}) == RiskResolution(
        RiskLevel.DANGEROUS, target="ordinary.txt"
    )
    assert paths.is_git_metadata_path("ordinary.txt", tools._state) is True


def test_scope_check_failure_preserves_escalation(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("unavailable")

    monkeypatch.setattr(paths, "_is_inside", fail)
    tools = FilesystemToolset(mode="host", workspace=[str(tmp_path)])
    assert tools.resolve_out_of_scope_risk({"path": "sub"}) == RiskResolution(RiskLevel.DANGEROUS, target="sub")
    assert paths.is_path_in_scope("sub", tools._state) is False


def test_git_resolution_carries_target_and_unknown_fallback(tmp_path, monkeypatch):
    import austere.core.tools.implementations.git.provider as git_provider

    ws = tmp_path / "workspace"
    ws.mkdir()
    tools = GitToolset(workspace=[str(ws)])
    assert tools.resolve_out_of_scope_risk({"repo_path": "../MixedCase"}) == RiskResolution(
        RiskLevel.DANGEROUS, RiskReason.OUTSIDE_WORKSPACE, os.path.realpath(tmp_path / "MixedCase")
    )
    monkeypatch.setattr(git_provider, "_find_git_root", lambda start: str(tmp_path))
    confined = GitToolset(workspace=[str(ws)], confine_to_workspace=True)
    assert confined.resolve_out_of_scope_risk({}) == RiskResolution(
        RiskLevel.DANGEROUS, RiskReason.OUTSIDE_WORKSPACE, str(tmp_path)
    )

    def fail(*args):
        raise OSError("unavailable")

    monkeypatch.setattr(git_provider, "is_path_inside_any", fail)
    assert tools.resolve_out_of_scope_risk({"repo_path": "sub"}) == RiskResolution(RiskLevel.DANGEROUS, target="sub")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", list(ApprovalMode))
@pytest.mark.parametrize("approve", [False, True])
async def test_resolution_is_approval_only_and_keeps_mode_semantics(mode, approve):
    resolution = RiskResolution(RiskLevel.DANGEROUS, RiskReason.OUTSIDE_WORKSPACE, "/resolved/Private.txt")
    provider = LocalToolProvider()
    provider.register(
        "read_alias",
        "Read an alias",
        {"type": "object", "properties": {"file_path": {"type": "string"}}},
        lambda file_path: "content",
        risk=RiskLevel.READS_FS,
        resolve_risk=lambda args: resolution,
    )
    received = []

    def approval(invocation):
        received.append(invocation)
        return ToolApprovalResult(approved=approve, continue_batch=approve, continue_graph=approve)

    policy = build_default_tool_policy()
    policy.approval_mode = mode
    journal = InMemoryToolInvocationJournal()
    invocation = ToolInvocation("read_alias", {"file_path": "alias.txt"}, "r", "tools")
    journal.record_planned(ToolInvocationRecord("i", "r", "s", "tools", "c", 0, "read_alias", invocation.arguments))
    executor = ToolExecutor(provider, policy=policy, approval_callback=approval, journal=journal)
    outcome = await executor.execute(invocation, invocation_id="i")
    if mode == ApprovalMode.AUTO:
        assert not received
        assert outcome.result.status == "ok"
    else:
        assert received[0].risk == RiskLevel.DANGEROUS
        assert received[0].risk_resolution == resolution
        assert outcome.result.status == ("ok" if approve else "denied")
    for data in (outcome.events, asdict(journal.get("i")), asdict(outcome.result)):
        assert resolution.target not in repr(data)
        assert "risk_resolution" not in repr(data)

    # Re-enrichment must clear stale context when an older resolver returns None.
    definition = provider._definitions["read_alias"]
    provider._definitions["read_alias"] = replace(definition, resolve_risk=lambda args: None)
    enriched = executor._enrich_invocation(replace(invocation, risk_resolution=resolution))
    assert enriched.risk == RiskLevel.READS_FS
    assert enriched.risk_resolution is None
