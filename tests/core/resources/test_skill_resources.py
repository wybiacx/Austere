from __future__ import annotations

from pathlib import Path

import pytest

from austere.core.resources import AustereResourceResolver, ResourceCapability, ResourceError
from austere.core.resources.skills import SkillResourceHandler
from austere.core.skills import SkillRegistry, load_skill_body, render_skill_body
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy.set import ApprovalMode, build_default_tool_policy
from austere.core.tools.implementations.filesystem import build_filesystem_provider


def skill(root, body="builtin"):
    directory = root / "demo"
    (directory / "references").mkdir(parents=True)
    (directory / "SKILL.md").write_text("---\nname: demo\ndescription: test resources\n---\n" + body)
    (directory / "references" / "model.md").write_text(body)
    return directory


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [ApprovalMode.MANUAL, ApprovalMode.AUTO_EDITS])
async def test_skill_uri_reads_through_executor_without_outside_approval(tmp_path, mode):
    directory = skill(tmp_path / "builtin")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    registry = SkillRegistry(builtin_root=directory.parent)
    handler = SkillResourceHandler(registry)
    resolver = AustereResourceResolver([handler])
    provider = build_filesystem_provider(mode="host", workspace=[str(workspace)], resource_resolver=resolver)
    approvals = []

    def deny(invocation):
        approvals.append(invocation)
        return False

    policy = build_default_tool_policy()
    policy.approval_mode = mode
    executor = ToolExecutor(provider, policy=policy, approval_callback=deny)
    uri = "austere://skills/demo/references/model.md"
    for name, args in (
        ("read_file", {"file_path": uri}),
        ("file_info", {"file_path": uri}),
        ("list_directory", {"path": "austere://skills/demo/references/"}),
    ):
        result = (
            await executor.execute(ToolInvocation(tool_name=name, arguments=args, run_id="test", node_id="tools"))
        ).result
        assert result.status == "ok" and not result.text.startswith("Error"), result.text
    assert approvals == []
    assert handler.resolve(uri, ResourceCapability.READ_TEXT).path == directory / "references/model.md"
    for capability in (ResourceCapability.WRITE_TEXT, ResourceCapability.SEARCH_TEXT):
        with pytest.raises(ResourceError):
            handler.resolve(uri, capability)
    # Real paths still follow the ordinary out-of-workspace policy.
    result = (
        await executor.execute(
            ToolInvocation(
                tool_name="read_file",
                arguments={"file_path": str(directory / "references/model.md")},
                run_id="test",
                node_id="tools",
            )
        )
    ).result
    assert result.status == "denied"
    assert len(approvals) == 1


def test_resource_override_reload_and_missing_file_never_falls_back(tmp_path):
    builtin = skill(tmp_path / "builtin")
    registry = SkillRegistry(builtin_root=builtin.parent, project_roots=[tmp_path / "project"])
    handler = SkillResourceHandler(registry)
    uri = "austere://skills/demo/references/model.md"
    assert handler.resolve(uri, ResourceCapability.READ_TEXT).path.read_text() == "builtin"
    project = skill(tmp_path / "project", "project")
    assert handler.resolve(uri, ResourceCapability.READ_TEXT).path.read_text() == "builtin"
    registry.reload()
    assert handler.resolve(uri, ResourceCapability.READ_TEXT).path.read_text() == "project"
    loaded = render_skill_body(load_skill_body(registry.get("demo")))
    assert "project" in loaded and uri in loaded
    (project / "references/model.md").unlink()
    with pytest.raises(ResourceError, match="missing"):
        handler.resolve(uri, ResourceCapability.READ_TEXT)


@pytest.mark.parametrize(
    "suffix",
    [
        "",
        "demo/../other",
        "demo/%2e%2e/other",
        "demo//x",
        "demo/C:/x",
        "demo/x?query=1",
        "demo/x#fragment",
        "demo/%00",
        "demo/%5cother",
    ],
)
def test_malformed_skill_uris_are_rejected(tmp_path, suffix):
    registry = SkillRegistry(builtin_root=tmp_path)
    with pytest.raises(ResourceError):
        SkillResourceHandler(registry).resolve("austere://skills/" + suffix, ResourceCapability.READ_TEXT)


def test_symlink_escape_is_not_resolved_or_advertised(tmp_path, create_symlink):
    directory = skill(tmp_path / "builtin")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    create_symlink(directory / "escape.md", outside)
    registry = SkillRegistry(builtin_root=directory.parent)
    with pytest.raises(ResourceError, match="escapes"):
        SkillResourceHandler(registry).resolve("austere://skills/demo/escape.md", ResourceCapability.READ_TEXT)
    assert "escape.md" not in render_skill_body(load_skill_body(registry.get("demo")))


def test_script_listing_has_uri_real_path_and_interpreter(tmp_path):
    import sys

    directory = skill(tmp_path)
    script = directory / "scripts/run.py"
    script.parent.mkdir()
    script.write_text("print('example')")
    registry = SkillRegistry(builtin_root=tmp_path)
    rendered = render_skill_body(load_skill_body(registry.get("demo")))
    assert "austere://skills/demo/scripts/run.py" in rendered
    assert str(script) in rendered and sys.executable in rendered
    assert Path(script).read_text() == "print('example')"


def test_skill_body_cannot_redirect_outside_selected_directory(tmp_path, create_symlink):
    directory = skill(tmp_path / "builtin")
    registry = SkillRegistry(builtin_root=directory.parent)
    descriptor = registry.get("demo")
    outside = tmp_path / "outside.md"
    outside.write_text("---\ndescription: redirected\n---\nnot a skill resource")
    (directory / "SKILL.md").unlink()
    create_symlink(directory / "SKILL.md", outside)
    with pytest.raises(OSError, match="escape"):
        load_skill_body(descriptor)
    registry.reload()
    assert registry.get("demo") is None
