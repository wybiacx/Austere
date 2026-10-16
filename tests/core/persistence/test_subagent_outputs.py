from __future__ import annotations

import pytest

from austere.core.persistence.subagent_outputs import SubagentOutputStore


@pytest.mark.parametrize(
    "text", ["中文\n", "中文\r\n", "中文\r", "中文\nnext\r\nlast\rend"], ids=["lf", "crlf", "cr", "mixed"]
)
def test_subagent_output_store_preserves_bytes(tmp_path, text):
    path = SubagentOutputStore(tmp_path).write_text("run", "answer", text)

    assert path.read_bytes() == text.encode("utf-8")


@pytest.mark.parametrize("failure", ["encoding", "replace"])
def test_failed_subagent_write_preserves_previous_answer_and_cleans_temp(tmp_path, monkeypatch, failure):
    store = SubagentOutputStore(tmp_path)
    path = store.write_text("run", "answer", "previous\r\nanswer")
    original = path.read_bytes()

    def fail_replace(*args):
        raise OSError("replace failed")

    if failure == "replace":
        monkeypatch.setattr("austere.core.persistence.subagent_outputs.os.replace", fail_replace)
    text = "\ud800" if failure == "encoding" else "new answer"
    with pytest.raises(UnicodeEncodeError if failure == "encoding" else OSError):
        store.write_text("run", "answer", text)

    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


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
