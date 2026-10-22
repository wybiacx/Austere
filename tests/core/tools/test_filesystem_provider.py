from __future__ import annotations

import pytest

import austere.core.tools.implementations.filesystem.common as fs_common
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import PolicyDecision
from austere.core.tools.implementations.filesystem.provider import build_filesystem_provider


@pytest.fixture(params=[("rg", "/usr/bin/rg"), ("grep", None)], ids=["rg", "grep"])
def search_tool(request, monkeypatch):
    """Force the text-search tool surface to either ripgrep-backed ``rg`` or ``grep``."""
    name, rg_path = request.param
    monkeypatch.setattr(fs_common, "_RG_PATH", rg_path)
    return name


@pytest.mark.asyncio
async def test_filesystem_provider_registers_expected_tools_with_risk_and_category(tmp_path, search_tool):
    provider = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])

    definitions = {tool.name: tool for tool in provider.list()}

    assert set(definitions) == {
        "read_file",
        "find_files",
        "list_directory",
        search_tool,
        "file_info",
        "write_file",
        "update_file",
    }
    assert definitions["read_file"].risk == RiskLevel.READS_FS
    assert definitions["find_files"].risk == RiskLevel.READS_FS
    assert definitions["list_directory"].risk == RiskLevel.READS_FS
    assert definitions[search_tool].risk == RiskLevel.READS_FS
    assert definitions["file_info"].risk == RiskLevel.READS_FS
    assert definitions["write_file"].risk == RiskLevel.WRITES_FS
    assert definitions["update_file"].risk == RiskLevel.WRITES_FS
    assert {tool.category for tool in definitions.values()} == {ToolCategory.FILESYSTEM}


@pytest.mark.asyncio
async def test_search_result_text_data_and_errors_pass_through_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_common, "_RG_PATH", None)
    (tmp_path / "data.txt").write_text("before\nneedle\nafter\n", encoding="utf-8")
    provider = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])

    result = await provider.invoke("grep", {"path": "data.txt", "pattern": "needle", "context_lines": 1})
    absent = await provider.invoke("grep", {"path": "data.txt", "pattern": "absent"})
    invalid = await provider.invoke("grep", {"path": "data.txt", "pattern": "["})

    assert result.status == "ok"
    assert result.data["match_count_returned"] == 1
    assert result.data["matches"][0]["line"] == 2
    assert "1- before\n2: needle\n3- after" in result.text
    assert "relative_path" not in result.text
    assert absent.status == "ok"
    assert absent.data["matches"] == []
    assert "no matches returned" in absent.text
    assert invalid.status == "error"
    assert invalid.error == invalid.text
    assert invalid.data is None


@pytest.mark.asyncio
async def test_filesystem_provider_registers_preview_and_preflight_hooks(tmp_path):
    provider = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    target = tmp_path / "note.txt"
    target.write_text("old\n", encoding="utf-8")

    write_preview = await provider.preview("write_file", {"file_path": str(target), "content": "new\n"})
    write_preflight = await provider.preflight("write_file", {"file_path": str(target), "content": "new\n"})
    update_preview = await provider.preview(
        "update_file",
        {"file_path": str(target), "old_string": "old", "new_string": "new"},
    )
    update_preflight = await provider.preflight(
        "update_file",
        {"file_path": str(target), "old_string": "old", "new_string": "new"},
    )

    assert write_preview is not None
    assert write_preview.kind == "overwrite"
    assert write_preflight is not None
    assert write_preflight.status == "ok"
    assert update_preview is not None
    assert update_preview.kind == "diff"
    assert update_preflight is not None
    assert update_preflight.status == "ok"
    assert await provider.preview("read_file", {"file_path": str(target)}) is None
    assert await provider.preflight("read_file", {"file_path": str(target)}) is None


@pytest.mark.asyncio
async def test_large_write_preview_is_complete_through_provider_and_preflight_reuse(tmp_path, monkeypatch):
    provider = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    target = tmp_path / "large.txt"
    before = "old line\n" * 3000 + "OLD_TAIL\n"
    target.write_text(before, encoding="utf-8")
    arguments = {"file_path": str(target), "content": "new line\n" * 3000 + "NEW_TAIL\n"}
    preview = await provider.preview("write_file", arguments)
    assert not preview.truncated
    assert "-OLD_TAIL" in preview.diff and "+NEW_TAIL" in preview.diff

    preview_calls = []

    async def unexpected_preview(*args):
        preview_calls.append(args)
        return None

    seen = []

    async def deny(invocation):
        seen.append(invocation.preview)
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    monkeypatch.setattr(provider, "preview", unexpected_preview)
    await ToolExecutor(provider, approval_callback=deny).execute(
        ToolInvocation(tool_name="write_file", arguments=arguments, run_id="r", node_id="n"),
        policy_result=PolicyDecision.REQUIRE_APPROVAL,
    )
    assert seen == [preview]
    assert not preview_calls
    assert target.read_text(encoding="utf-8") == before


def test_filesystem_provider_search_schema_exposes_literal_option(tmp_path, search_tool):
    provider = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    definitions = {tool.name: tool for tool in provider.list()}

    properties = definitions[search_tool].schema["properties"]

    if search_tool == "grep":
        assert properties["literal"] == {"type": "boolean"}
        assert properties["no_default_exclude"] == {"type": "boolean"}
    else:
        assert properties["fixed_strings"] == {"type": "boolean"}
        assert properties["glob"] == {"type": "string"}
        assert properties["no_ignore"] == {"type": "boolean"}
        assert properties["hidden"] == {"type": "boolean"}

    find_files_properties = definitions["find_files"].schema["properties"]
    assert find_files_properties["no_default_exclude"] == {"type": "boolean"}


@pytest.mark.asyncio
async def test_filesystem_provider_threads_vision_capability_to_read_file(tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0d" + b"IHDR" + (2).to_bytes(4, "big") + (3).to_bytes(4, "big")
    (tmp_path / "shot.png").write_bytes(png)

    gated = build_filesystem_provider(mode="host", workspace=[str(tmp_path)], vision_capability=lambda: True)
    result = await gated.invoke("read_file", {"file_path": "shot.png"})
    assert result.status == "ok"
    assert result.artifacts and result.artifacts[0].mime_type == "image/png"

    # Default None = fail-closed: no injected gate, no image content, and no
    # setting.json advice (nothing in configuration can wire the gate here).
    ungated = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    fallback = await ungated.invoke("read_file", {"file_path": "shot.png"})
    assert not fallback.artifacts
    assert "not available in this runtime" in fallback.text


def test_read_file_description_follows_vision_gate_wiring(tmp_path):
    # The schema follows the wiring: an unwired gate (subagent runtimes) can
    # never open regardless of the active model, so its description must not
    # advertise a "when vision enabled" branch the model cannot satisfy.
    wired = build_filesystem_provider(mode="host", workspace=[str(tmp_path)], vision_capability=lambda: False)
    wired_description = next(tool.description for tool in wired.list() if tool.name == "read_file")
    assert "when the active model has vision enabled" in wired_description

    unwired = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    unwired_description = next(tool.description for tool in unwired.list() if tool.name == "read_file")
    assert "cannot attach image content" in unwired_description
    assert "vision enabled" not in unwired_description
