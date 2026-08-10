from __future__ import annotations

from pathlib import Path

# 源码扫描必须独立于进程 cwd：部分测试会 chdir 进临时目录且不恢复。
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_tui_renderer_does_not_reach_into_runtime_or_history_objects():
    source = (REPO_ROOT / "austere/tui/renderer.py").read_text(encoding="utf-8")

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
