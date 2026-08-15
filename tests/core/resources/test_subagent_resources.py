from __future__ import annotations

import pytest

from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.resources import AustereResourceResolver, ResourceCapability, ResourceError


def test_subagent_resource_resolver_resolves_readonly_answers(tmp_path):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    store = SubagentOutputStore(tmp_path / "runs")
    current_run = {"id": "run_resources"}
    answer = store.write_text(current_run["id"], "aaaabbbbcccc", "paths.py:88 resolves\n")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: current_run["id"],
        subagent_output_store=store,
    )

    resolved = resolver.resolve("austere://subagent/aaaabbbbcccc.md", ResourceCapability.READ_TEXT)
    grep = resolver.resolve("austere://subagent/aaaabbbbcccc.md", ResourceCapability.SEARCH_TEXT)
    root = resolver.resolve("austere://subagent/", ResourceCapability.LIST)
    root_grep = resolver.resolve("austere://subagent/", ResourceCapability.SEARCH_TEXT)

    assert resolved.path == answer
    assert resolved.readonly is True
    assert grep.path == answer
    assert root.path == store.output_dir(current_run["id"])
    assert root_grep.readonly is True
    assert resolver.display_uri_for_path(answer) == "austere://subagent/aaaabbbbcccc.md"
    # 无扩展名的 task id 归一化到 .md。
    bare = resolver.resolve("austere://subagent/aaaabbbbcccc", ResourceCapability.READ_TEXT)
    assert bare.path == answer


@pytest.mark.parametrize(
    "uri, capability",
    [
        ("austere://subagent/", ResourceCapability.READ_TEXT),
        ("austere://subagent/a.md?x=1", ResourceCapability.READ_TEXT),
        ("austere://subagent/../a.md", ResourceCapability.READ_TEXT),
        ("austere://subagent/a/b.md", ResourceCapability.READ_TEXT),
        ("austere://subagent/UPPER.md", ResourceCapability.READ_TEXT),
        # 只读命名空间:唯一写入方是 registry 的完成路径。
        ("austere://subagent/a.md", ResourceCapability.WRITE_TEXT),
        ("austere://subagent/", ResourceCapability.WRITE_TEXT),
    ],
)
def test_subagent_resource_resolver_rejects_invalid_names_and_writes(tmp_path, uri, capability):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        subagent_output_store=SubagentOutputStore(tmp_path / "runs"),
    )

    with pytest.raises(ResourceError):
        resolver.resolve(uri, capability)
