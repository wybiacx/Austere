from __future__ import annotations

import pytest

from austere.core.persistence.plan_file import PlanFileStore
from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.resources import AustereResourceResolver, ResourceCapability, ResourceError
from austere.core.resources.memory import project_index_path_for_memory_uri_path


def test_tool_output_resource_resolver_validates_and_resolves_current_run(tmp_path):
    store = ToolOutputStore(tmp_path / "runs")
    current_run = {"id": "run_resources"}
    stored = store.write_text(run_id=current_run["id"], invocation_id="call_1", text="alpha\n")
    dotted = store.output_dir(current_run["id"]) / "a..b.txt"
    dotted.write_text("dotted\n", encoding="utf-8")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=store,
        current_run_id=lambda: current_run["id"],
    )

    resolved = resolver.resolve(stored.uri, ResourceCapability.READ_TEXT)
    root = resolver.resolve("austere://tool-output/", ResourceCapability.LIST)

    assert resolved.path == stored.path
    assert resolved.readonly is True
    assert root.path == store.output_dir(current_run["id"])
    assert resolver.display_uri_for_path(stored.path) == stored.uri
    assert resolver.resolve("austere://tool-output/a..b.txt", ResourceCapability.READ_TEXT).path == dotted

@pytest.mark.parametrize(
    "uri",
    [
        "file://tool-output/x.txt",
        "austere://memory/x.txt",
        "austere://tool-output/x.txt?download=1",
        "austere://tool-output/x.txt#part",
        "austere://tool-output/",
        "austere://tool-output/a/b.txt",
        "austere://tool-output/a\\b.txt",
        "austere://tool-output/..",
        "austere://tool-output/a\x00b.txt",
    ],
)
def test_tool_output_resource_resolver_rejects_invalid_file_reads(tmp_path, uri):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
    )

    with pytest.raises(ResourceError):
        resolver.resolve(uri, ResourceCapability.READ_TEXT)

def test_plan_resource_resolver_resolves_readonly_named_plans(tmp_path):
    plan_store = PlanFileStore(tmp_path / "runs")
    current_run = {"id": "run_resources"}
    first = plan_store.write_text(current_run["id"], "plan-refactor.md", "# Plan A\n")
    second = plan_store.write_text(current_run["id"], "plan-bug-fix.md", "# Plan B\n")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: current_run["id"],
        plan_file_store=plan_store,
    )

    resolved_first = resolver.resolve("austere://plans/plan-refactor.md", ResourceCapability.READ_TEXT)
    resolved_second = resolver.resolve("austere://plans/plan-bug-fix.md", ResourceCapability.READ_TEXT)
    root = resolver.resolve("austere://plans/", ResourceCapability.LIST)

    assert resolved_first.path == first
    assert resolved_second.path == second
    assert resolved_first.readonly is True
    assert root.path == plan_store.plan_dir(current_run["id"])
    assert root.readonly is True
    assert resolver.display_uri_for_path(first) == "austere://plans/plan-refactor.md"

@pytest.mark.parametrize(
    "uri, capability",
    [
        ("austere://plans/", ResourceCapability.READ_TEXT),
        ("austere://plans/plan.md?x=1", ResourceCapability.READ_TEXT),
        ("austere://plans/plan.md#part", ResourceCapability.READ_TEXT),
        ("austere://plans/../plan.md", ResourceCapability.READ_TEXT),
        ("austere://plans/a/b.md", ResourceCapability.READ_TEXT),
        ("austere://plans/计划.md", ResourceCapability.READ_TEXT),
        # The plans namespace is read-only: write_plan/update_plan are the
        # single write path, never write_file via the resource layer.
        ("austere://plans/plan.md", ResourceCapability.WRITE_TEXT),
        ("austere://plans/plan.md", ResourceCapability.LIST),
        ("austere://plans/", ResourceCapability.WRITE_TEXT),
    ],
)
def test_plan_resource_resolver_rejects_invalid_names_and_writes(tmp_path, uri, capability):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        plan_file_store=PlanFileStore(tmp_path / "runs"),
    )

    with pytest.raises(ResourceError):
        resolver.resolve(uri, capability)

def test_memory_resource_resolver_validates_and_resolves_markdown_resources(tmp_path):
    memory_root = tmp_path / "memory"
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=memory_root,
        current_workspace_id=lambda: "project123",
    )

    global_file = resolver.resolve("austere://memory/global/preferences.md", ResourceCapability.READ_TEXT)
    project_file = resolver.resolve("austere://memory/projects/project123/facts.md", ResourceCapability.WRITE_TEXT)

    assert global_file.path == memory_root / "global" / "preferences.md"
    assert global_file.readonly is True
    assert project_file.path == memory_root / "projects" / "project123" / "facts.md"
    assert project_file.readonly is False
    assert resolver.display_uri_for_path(project_file.path) == "austere://memory/projects/project123/facts.md"

def test_memory_resource_resolver_rejects_other_project_ids(tmp_path):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError, match="does not match the current workspace"):
        resolver.resolve("austere://memory/projects/other/facts.md", ResourceCapability.WRITE_TEXT)

    global_file = resolver.resolve("austere://memory/global/preferences.md", ResourceCapability.WRITE_TEXT)
    assert global_file.path == tmp_path / "memory" / "global" / "preferences.md"

@pytest.mark.parametrize("uri", ["austere://memory/projects", "austere://memory/projects/"])
def test_memory_resource_resolver_rejects_projects_root(tmp_path, uri):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError, match="projects root is not accessible"):
        resolver.resolve(uri, ResourceCapability.LIST)

def test_memory_resource_resolver_rejects_root_search_but_allows_scoped_search(tmp_path):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError, match="root does not support search"):
        resolver.resolve("austere://memory/", ResourceCapability.SEARCH_TEXT)
    with pytest.raises(ResourceError, match="root does not support list"):
        resolver.resolve("austere://memory/", ResourceCapability.LIST)

    project = resolver.resolve("austere://memory/projects/project123/", ResourceCapability.SEARCH_TEXT)
    global_dir = resolver.resolve("austere://memory/global/", ResourceCapability.SEARCH_TEXT)
    assert project.path == tmp_path / "memory" / "projects" / "project123"
    assert global_dir.path == tmp_path / "memory" / "global"

def test_project_index_path_for_memory_uri_path_uses_uri_not_parent_directory_names(tmp_path):
    memory_root = tmp_path / "projects" / "memory"
    facts = memory_root / "projects" / "project123" / "nested" / "facts.md"

    assert (
        project_index_path_for_memory_uri_path(
            facts,
            "austere://memory/projects/project123/nested/facts.md",
        )
        == memory_root / "projects" / "project123" / "index.md"
    )
    assert (
        project_index_path_for_memory_uri_path(facts, "austere://memory/global/preferences.md")
        is None
    )

@pytest.mark.parametrize(
    "uri",
    [
        "austere://memory/global/secrets.txt",
        "austere://memory/global/../secrets.md",
        "austere://memory/global/a\\b.md",
        "austere://memory/global/a\x00b.md",
        "austere://memory/global/preferences.md?raw=1",
        "austere://memory/global/preferences.md#part",
    ],
)
def test_memory_resource_resolver_rejects_invalid_paths(tmp_path, uri):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError):
        resolver.resolve(uri, ResourceCapability.READ_TEXT)

def test_memory_resource_resolver_rejects_symlink_escape(tmp_path):
    memory_root = tmp_path / "memory"
    outside = tmp_path / "outside"
    outside.mkdir()
    memory_root.mkdir()
    try:
        (memory_root / "link").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink creation requires Developer Mode or elevated privileges")
        raise
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=memory_root,
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError, match="escapes the memory root"):
        resolver.resolve("austere://memory/link/secret.md", ResourceCapability.READ_TEXT)
