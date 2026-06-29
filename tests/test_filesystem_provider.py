from __future__ import annotations

import pytest

from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.implementations.filesystem.provider import build_filesystem_provider


@pytest.mark.asyncio
async def test_filesystem_provider_registers_expected_tools_with_risk_and_category(tmp_path):
    provider = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])

    definitions = {tool.name: tool for tool in provider.list()}

    assert set(definitions) == {
        "read_file",
        "find_files",
        "list_directory",
        "grep",
        "file_info",
        "write_file",
        "preview_update_file",
        "update_file",
    }
    assert definitions["read_file"].risk == RiskLevel.READS_FS
    assert definitions["find_files"].risk == RiskLevel.READS_FS
    assert definitions["list_directory"].risk == RiskLevel.READS_FS
    assert definitions["grep"].risk == RiskLevel.READS_FS
    assert definitions["file_info"].risk == RiskLevel.READS_FS
    assert definitions["preview_update_file"].risk == RiskLevel.READS_FS
    assert definitions["write_file"].risk == RiskLevel.WRITES_FS
    assert definitions["update_file"].risk == RiskLevel.WRITES_FS
    assert {tool.category for tool in definitions.values()} == {ToolCategory.FILESYSTEM}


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


def test_filesystem_provider_grep_schema_exposes_literal_option(tmp_path):
    provider = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    definitions = {tool.name: tool for tool in provider.list()}

    grep_properties = definitions["grep"].schema["properties"]

    assert grep_properties["literal"] == {"type": "boolean"}


def test_filesystem_provider_path_schema_documents_supported_path_forms(tmp_path):
    provider = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    definitions = {tool.name: tool for tool in provider.list()}
    supported_path_forms = "Absolute path, workspace-relative path, or supported austere:// resource URI."

    expected_target_terms = {
        ("read_file", "file_path"): "file",
        ("find_files", "path"): "file or directory",
        ("list_directory", "path"): "directory",
        ("grep", "path"): "file or directory",
        ("file_info", "file_path"): "file or directory",
        ("write_file", "file_path"): "file",
        ("preview_update_file", "file_path"): "file",
        ("update_file", "file_path"): "file",
    }

    for (tool_name, property_name), target_term in expected_target_terms.items():
        description = definitions[tool_name].schema["properties"][property_name]["description"]
        assert supported_path_forms in description
        assert target_term in description
