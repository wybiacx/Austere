from __future__ import annotations


def test_subagent_output_store_memory_mode_uses_temp_root(tmp_path):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    store = SubagentOutputStore(None)
    # 读不落地:没写过就查询绝不物化临时目录。
    assert store.read_text("run_x", "aaaabbbbcccc.md") is None
    assert store.list_names("run_x") == []

    path = store.write_text("run_x", "aaaabbbbcccc", "answer body")
    assert path.is_file()
    assert store.read_text("run_x", "aaaabbbbcccc.md") == "answer body"
    assert store.list_names("run_x") == ["aaaabbbbcccc.md"]
    assert (tmp_path / "runs").exists() is False
