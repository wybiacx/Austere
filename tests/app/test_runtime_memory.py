from __future__ import annotations

from pathlib import Path

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.resources import ResourceCapability, ResourceError


def test_runtime_v2_default_run_store_is_under_home_austere():
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
    )

    assert runtime.run_store.root == Path.home() / ".austere"


def test_runtime_bootstraps_memory_index_skeleton(tmp_path):
    workspace = tmp_path / "workspace"
    memory_root = tmp_path / "memory"
    workspace.mkdir()

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store_path=tmp_path / "runs",
        memory_root=memory_root,
    )
    project_id = runtime.workspace.current_workspace_id()
    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert (memory_root / "index.md").is_file()
    assert (memory_root / "global" / "index.md").is_file()
    assert not (memory_root / "projects" / project_id).exists()
    assert "Index from austere://memory/index.md:" in rendered
    assert "Index from austere://memory/global/index.md:" in rendered
    assert f"current project memory: austere://memory/projects/{project_id}/" in rendered
    assert f"Index from austere://memory/projects/{project_id}/index.md:" not in rendered


def test_runtime_memory_bootstrap_does_not_overwrite_existing_indexes(tmp_path):
    workspace = tmp_path / "workspace"
    memory_root = tmp_path / "memory"
    project_id = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store_path=tmp_path / "probe-runs",
        memory_root=tmp_path / "probe-memory",
    ).workspace.current_workspace_id()
    project_index = memory_root / "projects" / project_id / "index.md"
    project_index.parent.mkdir(parents=True)
    (memory_root / "index.md").write_text("custom root\n", encoding="utf-8")
    (memory_root / "global").mkdir()
    (memory_root / "global" / "index.md").write_text("custom global\n", encoding="utf-8")
    project_index.write_text("custom project\n", encoding="utf-8")

    AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store_path=tmp_path / "runs",
        memory_root=memory_root,
    )

    assert (memory_root / "index.md").read_text(encoding="utf-8") == "custom root\n"
    assert (memory_root / "global" / "index.md").read_text(encoding="utf-8") == "custom global\n"
    assert project_index.read_text(encoding="utf-8") == "custom project\n"


def test_runtime_project_memory_id_is_frozen_after_startup_cwd_changes(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    other = tmp_path / "other"
    workspace.mkdir()
    other.mkdir()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store_path=tmp_path / "runs",
        memory_root=tmp_path / "memory",
    )
    project_id = runtime.workspace.current_workspace_id()

    monkeypatch.chdir(other)

    assert runtime.workspace.current_workspace_id() == project_id
    rendered = "\n".join(layer.content for layer in runtime.workspace.resolve().layers)
    assert f"current project memory: austere://memory/projects/{project_id}/" in rendered


def test_runtime_project_memory_id_uses_git_root_for_subdirectories(tmp_path):
    repo = tmp_path / "repo"
    subdir = repo / "pkg" / "module"
    subdir.mkdir(parents=True)
    (repo / ".git").mkdir()

    root_runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=repo,
        run_store_path=tmp_path / "root-runs",
        memory_root=tmp_path / "root-memory",
    )
    subdir_runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=subdir,
        run_store_path=tmp_path / "subdir-runs",
        memory_root=tmp_path / "subdir-memory",
    )

    assert subdir_runtime.workspace.current_workspace_id() == root_runtime.workspace.current_workspace_id()


def test_runtime_project_memory_id_uses_first_workspace_git_root(tmp_path):
    first = tmp_path / "first"
    first_subdir = first / "src"
    second = tmp_path / "second"
    first_subdir.mkdir(parents=True)
    second.mkdir()
    (first / ".git").mkdir()
    (second / ".git").mkdir()

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=second,
        mcp_workspace=[str(first_subdir), str(second)],
        run_store_path=tmp_path / "runs",
        memory_root=tmp_path / "memory",
    )
    expected = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=first,
        run_store_path=tmp_path / "expected-runs",
        memory_root=tmp_path / "expected-memory",
    )

    assert runtime.workspace.current_workspace_id() == expected.workspace.current_workspace_id()


def test_runtime_memory_can_be_disabled(tmp_path):
    memory_root = tmp_path / "memory"
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        run_store_path=tmp_path / "runs",
        memory_enabled=False,
        memory_root=memory_root,
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert not memory_root.exists()
    assert "Memory:" not in rendered
    with pytest.raises(ResourceError, match="unsupported austere resource namespace: 'memory'"):
        runtime.resource_resolver.resolve("austere://memory/global/preferences.md", ResourceCapability.READ_TEXT)


def test_runtime_memory_bootstrap_failure_is_reported_without_crashing(tmp_path, monkeypatch):
    original_mkdir = Path.mkdir
    memory_root = tmp_path / "memory"

    def fail_memory_mkdir(self, *args, **kwargs):
        if self == memory_root / "global":
            raise PermissionError(13, "Permission denied", str(self))
        return original_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", fail_memory_mkdir)

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=tmp_path,
        run_store_path=tmp_path / "runs",
        memory_root=memory_root,
    )
    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert "Memory:" in rendered
    assert "memory initialization failed" in rendered
    assert "PermissionError" in rendered
    assert "Permission denied" not in rendered
    assert str(memory_root) not in rendered
