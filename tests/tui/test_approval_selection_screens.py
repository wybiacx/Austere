from __future__ import annotations

import pytest

from austere.app.views import CheckpointRow, CheckpointsView, RunRow, RunsView
from austere.tui import adapter as v2_adapter
from tests.helpers.tui_approval import _frontend


@pytest.mark.asyncio
async def test_run_selection_uses_latest_top_run_as_default(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["title"] = title
        captured["choices"] = choices
        captured["default_index"] = default_index
        captured["kwargs"] = kw
        return "newer-run"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    view = RunsView(
        runs=(
            RunRow(
                run_id="newer-run",
                graph_name="react",
                status="incomplete",
                current_node="llm",
                updated_at=2,
                summary="newer",
            ),
            RunRow(
                run_id="older-run",
                graph_name="react",
                status="waiting",
                current_node="human",
                updated_at=1,
                summary="older",
            ),
        )
    )

    result = await _frontend().select_run(view)

    assert result == "newer-run"
    assert captured["title"] == "select run to load/resume"
    assert [value for value, _label in captured["choices"]] == ["newer-run", "older-run"]
    assert captured["choices"][0][1].startswith("newer-ru · incomplete · ")
    assert captured["choices"][0][1].endswith(" · newer")
    assert "node=" not in captured["choices"][0][1]
    assert captured["default_index"] == 0
    assert captured["kwargs"]["allow_approval_mode_cycle"] is False
    assert captured["kwargs"]["page_size"] == 5


@pytest.mark.asyncio
async def test_checkpoint_selection_uses_numbered_values(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["title"] = title
        captured["choices"] = choices
        captured["default_index"] = default_index
        captured["kwargs"] = kw
        return "2"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    view = CheckpointsView(
        checkpoints=(
            CheckpointRow(checkpoint_id="000002-new", created_at=2, summary="new", label="new label"),
            CheckpointRow(checkpoint_id="000001-old", created_at=1, summary="old", label="old label"),
        )
    )

    result = await _frontend().select_checkpoint(view)

    assert result == "000001-old"
    assert captured["title"] == "select rollback point"
    assert captured["choices"] == [("1", "new label"), ("2", "old label")]
    assert captured["default_index"] == 0
    assert captured["kwargs"]["allow_approval_mode_cycle"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("selected", "expected"),
    [
        ("1", "conversation"),
        ("2", "all"),
        ("3", None),
        (None, None),
    ],
)
async def test_rollback_scope_selection(recording_console, monkeypatch, selected, expected):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["title"] = title
        captured["choices"] = choices
        captured["default_index"] = default_index
        captured["kwargs"] = kw
        return selected

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend().select_rollback_scope()

    assert result == expected
    assert captured["title"] == "select rollback scope"
    assert [value for value, _label in captured["choices"]] == ["1", "2", "3"]
    assert captured["default_index"] == 0
    assert captured["kwargs"]["allow_approval_mode_cycle"] is False
