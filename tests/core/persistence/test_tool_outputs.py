from __future__ import annotations

import hashlib

import pytest

from austere.core.persistence.tool_outputs import ToolOutputStore


@pytest.mark.parametrize(
    "text", ["中文\n", "中文\r\n", "中文\r", "中文\nnext\r\nlast\rend"], ids=["lf", "crlf", "cr", "mixed"]
)
def test_tool_output_store_preserves_bytes_and_digest(tmp_path, text):
    saved = ToolOutputStore(tmp_path).write_text(run_id="run", invocation_id="call", text=text)

    raw = saved.path.read_bytes()
    assert raw == text.encode("utf-8")
    assert saved.sha256 == hashlib.sha256(raw).hexdigest()
    assert saved.chars == len(text)


def test_tool_output_store_avoids_sanitized_invocation_id_collisions(tmp_path):
    store = ToolOutputStore(tmp_path / "runs")

    first = store.write_text(run_id="run_collision", invocation_id="run:step:a/b:1", text="first")
    second = store.write_text(run_id="run_collision", invocation_id="run:step:a?b:1", text="second")

    assert first.path != second.path
    assert first.uri.startswith("austere://tool-output/")
    assert second.uri.startswith("austere://tool-output/")
    assert first.path.name.startswith("tool-output-")
    assert second.path.name.startswith("tool-output-")
    assert len(first.path.name) == len("tool-output-") + 12 + len(".txt")
    assert first.path.read_text(encoding="utf-8") == "first"
    assert second.path.read_text(encoding="utf-8") == "second"
