from __future__ import annotations

from pathlib import Path


def test_tui_renderer_does_not_reach_into_runtime_or_history_objects():
    source = Path("austere/tui/renderer.py").read_text(encoding="utf-8")

    forbidden = [
        "runtime.",
        "history.items",
        "list_saved_runs",
        "executor.provider",
        "HistoryItemKind",
        "HistoryStore",
        "Run)",
    ]
    assert [token for token in forbidden if token in source] == []
