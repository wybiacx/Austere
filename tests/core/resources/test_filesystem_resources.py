from __future__ import annotations

import json

import pytest

import austere.core.tools.implementations.filesystem.common as fs_common
from austere.core.persistence.plan_file import PlanFileStore
from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.resources import AustereResourceResolver
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.result import (
    FilesystemEffectKind,
)
from austere.core.tools.flow.executor import ToolExecutor
from tests.helpers.tool_policies import _writes_and_runs_policy


class _RecordingMutationRecorder:
    def __init__(self):
        self.mutations = []

    def record_workspace_mutation(self, mutation) -> None:
        self.mutations.append(mutation)


@pytest.mark.asyncio
async def test_filesystem_tools_support_tool_output_resource_uris(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_common, "_RG_PATH", None)  # exercise the grep engine deterministically
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = ToolOutputStore(tmp_path / "runs")
    run_id = "run_uri_fs"
    first = store.write_text(run_id=run_id, invocation_id="bash_one", text="alpha\nneedle one\n")
    second = store.write_text(run_id=run_id, invocation_id="bash_two", text="needle two\n")
    resolver = AustereResourceResolver.for_runtime(tool_output_store=store, current_run_id=lambda: run_id)
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
        )
    )

    read_result = await provider.invoke("read_file", {"file_path": first.uri, "offset": 2, "limit": 1})
    grep_file_result = await provider.invoke("grep", {"path": first.uri, "pattern": "needle", "literal": True})
    grep_root_result = await provider.invoke("grep", {"path": "austere://tool-output/", "pattern": "needle"})
    find_result = await provider.invoke("find_files", {"path": "austere://tool-output/", "include": "*.txt"})
    find_file_result = await provider.invoke("find_files", {"path": first.uri, "include": "*.txt"})
    list_result = await provider.invoke("list_directory", {"path": "austere://tool-output/"})
    list_file_result = await provider.invoke("list_directory", {"path": first.uri})
    info_result = await provider.invoke("file_info", {"file_path": first.uri})

    assert "2\tneedle one" in read_result.text
    assert grep_file_result.status == grep_root_result.status == "ok"
    assert grep_file_result.data["match_count_returned"] == 1
    assert grep_root_result.data["match_count_returned"] == 2
    assert "2: needle one" in grep_file_result.text
    assert "1: needle two" in grep_root_result.text
    assert {item["path"] for item in json.loads(find_result.text)["results"]} == {str(first.path), str(second.path)}
    assert json.loads(find_file_result.text)["results"] == [
        {"path": str(first.path), "relative_path": first.path.name, "type": "file"}
    ]
    assert first.path.name in list_result.text
    assert second.path.name in list_result.text
    assert "not a directory" in list_file_result.text
    assert json.loads(info_result.text)["path"] == str(first.path)


@pytest.mark.skipif(not fs_common.ripgrep_available(), reason="ripgrep (rg) not on PATH")
@pytest.mark.asyncio
async def test_ripgrep_tool_maps_memory_resource_uris_back_to_display(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    memory_root = tmp_path / "memory"
    facts_dir = memory_root / "projects" / "project123"
    facts_dir.mkdir(parents=True)
    (facts_dir / "facts.md").write_text("alpha\nneedle\n", encoding="utf-8")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_memory_rg",
        memory_root=memory_root,
        current_workspace_id=lambda: "project123",
    )
    provider = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="host", workspace=[str(workspace)], resource_resolver=resolver)
    )

    rg_result = await provider.invoke("rg", {"path": "austere://memory/projects/project123/", "pattern": "needle"})

    assert rg_result.status == "ok"
    rg_data = rg_result.data
    assert rg_data["match_count_returned"] == 1
    assert rg_data["matches"][0]["file"] == "austere://memory/projects/project123/facts.md"
    assert str(memory_root) not in rg_result.text


@pytest.mark.asyncio
async def test_filesystem_tools_reject_tool_output_resource_writes(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = ToolOutputStore(tmp_path / "runs")
    run_id = "run_uri_write"
    stored = store.write_text(run_id=run_id, invocation_id="bash_one", text="alpha\n")
    resolver = AustereResourceResolver.for_runtime(tool_output_store=store, current_run_id=lambda: run_id)
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
        )
    )

    write_result = await provider.invoke("write_file", {"file_path": stored.uri, "content": "changed"})
    update_result = await provider.invoke(
        "update_file",
        {"file_path": stored.uri, "old_string": "alpha", "new_string": "changed"},
    )
    preview_write = await provider.preview("write_file", {"file_path": stored.uri, "content": "changed"})
    preflight_write = await provider.preflight("write_file", {"file_path": stored.uri, "content": "changed"})
    preflight = await provider.preflight(
        "update_file",
        {"file_path": stored.uri, "old_string": "alpha", "new_string": "changed"},
    )

    assert "does not support write_text" in write_result.text
    assert "does not support write_text" in update_result.text
    assert preview_write is not None
    assert "does not support write_text" in preview_write.error
    assert preflight_write is not None
    assert preflight_write.status == "invalid"
    assert "does not support write_text" in preflight_write.message
    assert preflight is not None
    assert preflight.status == "invalid"
    assert "does not support write_text" in preflight.message
    assert stored.path.read_text(encoding="utf-8") == "alpha\n"


@pytest.mark.asyncio
async def test_filesystem_tools_support_memory_resource_uris_without_workspace_rollback(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_common, "_RG_PATH", None)  # exercise the grep engine deterministically
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    memory_root = tmp_path / "memory"
    (memory_root / "global").mkdir(parents=True)
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_memory_fs",
        memory_root=memory_root,
        current_workspace_id=lambda: "project123",
    )
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
        )
    )
    recorder = _RecordingMutationRecorder()
    executor = ToolExecutor(
        provider,
        mutation_recorder=recorder,
        checkpoint_id_provider=lambda: "checkpoint_1",
        display_path_mapper=resolver.display_uri_for_path,
    )
    uri = "austere://memory/projects/project123/facts.md"
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": uri, "content": "alpha\nneedle\n"},
        run_id="run_memory_fs",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )

    outcome = await executor.execute(invocation, invocation_id="invocation_1")
    read_result = await provider.invoke("read_file", {"file_path": uri})
    update_result = await provider.invoke(
        "update_file",
        {"file_path": uri, "old_string": "alpha", "new_string": "beta"},
    )
    grep_result = await provider.invoke("grep", {"path": "austere://memory/projects/project123/", "pattern": "needle"})
    find_result = await provider.invoke(
        "find_files",
        {"path": "austere://memory/projects/project123/", "include": "*.md"},
    )
    list_result = await provider.invoke("list_directory", {"path": "austere://memory/projects/project123/"})
    global_list_result = await provider.invoke("list_directory", {"path": "austere://memory/global/"})
    root_list_result = await provider.invoke("list_directory", {"path": "austere://memory/"})
    root_find_result = await provider.invoke("find_files", {"path": "austere://memory/"})
    info_result = await provider.invoke("file_info", {"file_path": uri})

    assert outcome.result.status == "ok"
    assert outcome.result.filesystem_effect is not None
    assert outcome.result.filesystem_effect.kind == FilesystemEffectKind.MEMORY_MUTATION
    assert outcome.result.filesystem_effect.path == uri
    assert recorder.mutations == []
    assert (memory_root / "projects" / "project123" / "facts.md").read_text(encoding="utf-8") == "beta\nneedle\n"
    assert (memory_root / "projects" / "project123" / "index.md").is_file()
    assert "2\tneedle" in read_result.text
    assert "austere://memory/projects/project123/facts.md" in update_result.text
    assert str(memory_root) not in outcome.result.text
    assert str(memory_root) not in update_result.text
    grep_data = grep_result.data
    assert grep_data["matches"][0]["file"] == uri
    find_data = json.loads(find_result.text)
    assert find_data["results"] == [
        {"path": uri, "relative_path": "facts.md", "type": "file"},
        {
            "path": "austere://memory/projects/project123/index.md",
            "relative_path": "index.md",
            "type": "file",
        },
    ]
    assert list_result.text.startswith("austere://memory/projects/project123/")
    assert global_list_result.text.startswith("austere://memory/global/")
    assert "memory root does not support list" in root_list_result.text
    assert "memory root does not support list" in root_find_result.text
    assert json.loads(info_result.text)["path"] == uri


@pytest.mark.asyncio
async def test_write_file_preflight_rejects_invalid_memory_extension_before_approval(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_memory_invalid",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
        )
    )
    preflight = await provider.preflight(
        "write_file",
        {"file_path": "austere://memory/global/preferences.json", "content": "{}"},
    )

    def fail_approval(_invocation):
        raise AssertionError("invalid memory write must not request approval")

    executor = ToolExecutor(provider, policy=_writes_and_runs_policy(), approval_callback=fail_approval)
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "austere://memory/global/preferences.json", "content": "{}"},
        run_id="run_memory_invalid",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )

    outcome = await executor.execute(invocation, invocation_id="invocation_invalid_memory")

    assert preflight is not None
    assert preflight.status == "invalid"
    assert "memory resource files must use the .md extension" in preflight.message
    assert outcome.result.status == "error"
    assert outcome.result.filesystem_effect is not None
    assert outcome.result.filesystem_effect.kind == FilesystemEffectKind.NO_CHANGE
    assert "memory resource files must use the .md extension" in outcome.result.text


@pytest.mark.asyncio
async def test_filesystem_readonly_roots_are_readable_but_not_writable(tmp_path):
    workspace = tmp_path / "workspace"
    output_root = tmp_path / "runs" / "run_1" / "tool_outputs"
    workspace.mkdir(parents=True)
    output_root.mkdir(parents=True)
    output_file = output_root / "bash.txt"
    output_file.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            readonly_roots_provider=lambda: [str(output_root)],
        )
    )

    read_result = await provider.invoke("read_file", {"file_path": str(output_file), "offset": 2, "limit": 1})
    info_result = await provider.invoke("file_info", {"file_path": str(output_file)})
    write_result = await provider.invoke(
        "write_file",
        {"file_path": str(output_file), "content": "changed"},
    )
    update_result = await provider.invoke(
        "update_file",
        {"file_path": str(output_file), "old_string": "beta", "new_string": "changed"},
    )

    assert "2\tbeta" in read_result.text
    assert '"exists": true' in info_result.text
    assert "read-only managed store" in write_result.text
    assert "read-only managed store" in update_result.text
    assert output_file.read_text(encoding="utf-8") == "alpha\nbeta\ngamma\n"


@pytest.mark.asyncio
async def test_plan_file_is_readable_everywhere_but_writable_only_via_plan_tools(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    plan_store = PlanFileStore(tmp_path / "runs")
    plan_path = plan_store.write_text("run_1", "plan-fix.md", "# The plan\n")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_1",
        plan_file_store=plan_store,
    )
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
            readonly_roots_provider=lambda: [str(plan_store.plan_dir("run_1"))],
        )
    )

    uri_read = await provider.invoke("read_file", {"file_path": "austere://plans/plan-fix.md"})
    path_read = await provider.invoke("read_file", {"file_path": str(plan_path)})
    uri_write = await provider.invoke("write_file", {"file_path": "austere://plans/plan-fix.md", "content": "x"})
    path_write = await provider.invoke("write_file", {"file_path": str(plan_path), "content": "x"})
    path_update = await provider.invoke(
        "update_file",
        {"file_path": str(plan_path), "old_string": "The plan", "new_string": "changed"},
    )

    assert "# The plan" in uri_read.text
    assert "# The plan" in path_read.text
    # The plans namespace has no WRITE_TEXT capability...
    assert "does not support write_text" in uri_write.text
    # ...and the real path sits under a read-only managed root, so write_file/
    # update_file can never bypass the plan-mode tools.
    assert "read-only managed store" in path_write.text
    assert "read-only managed store" in path_update.text
    assert plan_path.read_text(encoding="utf-8") == "# The plan\n"
