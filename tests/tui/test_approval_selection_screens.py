from __future__ import annotations

import pytest

from austere.app.views import (
    CheckpointRow,
    CheckpointsView,
    RollbackChangeRow,
    RollbackPreviewView,
    RunRow,
    RunsView,
)
from austere.tui import adapter as v2_adapter
from tests.helpers.tui_approval import _frontend, _TtyStdin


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

    result = await _frontend().select_rollback_scope(RollbackPreviewView(target_label="back to «fix ci»"))

    assert result == expected
    assert captured["title"] == "select rollback scope"
    assert [value for value, _label in captured["choices"]] == ["1", "2", "3"]
    assert captured["default_index"] == 0
    assert captured["kwargs"]["allow_approval_mode_cycle"] is False


def test_rollback_side_effect_warning_only_colors_the_marker(recording_console):
    from austere.tui.rollback import _preview_panel
    from austere.tui.theme import GLYPHS, PALETTE
    from tests.helpers.tui_styles import rendered_spans

    view = RollbackPreviewView(target_label="checkpoint", unknown_side_effects=("bash",))
    spans = rendered_spans(recording_console, _preview_panel(view))
    colored = [
        text.strip() for text, style in spans if style.color is not None and style.color.name == PALETTE["warning"]
    ]
    assert colored == [GLYPHS["warning"]]
    detail = [style for text, style in spans if "unknown external side effects" in text]
    assert detail and all(style.color.name == "default" for style in detail)


@pytest.mark.asyncio
async def test_rollback_preview_stays_out_of_scrollback(recording_console, monkeypatch):
    # 预览是选范围时的瞬态上下文：回滚成功后会重打整份 transcript，它若留在
    # scrollback 里就是指向已被覆盖的那段历史的残影。
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["kwargs"] = kw
        return "1"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    view = RollbackPreviewView(
        target_label="back to «fix ci»",
        changes=(RollbackChangeRow(path="/w/a.py", action="restore", conflict="modified since"),),
        unknown_side_effects=("bash",),
    )

    await _frontend().select_rollback_scope(view)

    header = captured["kwargs"]["header"]
    assert header is not None
    rendered = header.value
    assert "rollback target" in rendered
    assert "back to «fix ci»" in rendered
    assert "restore" in rendered and "/w/a.py" in rendered
    assert "conflict" in rendered
    assert "unknown external side effects" in rendered
    assert "rollback target" not in recording_console.export_text()


@pytest.mark.asyncio
async def test_rollback_preview_prints_when_there_is_no_dynamic_region(recording_console, monkeypatch):
    # 非 tty 时选单退化成一问一答，没有动态区可挂 header——预览这时必须打出来，
    # 否则那一问没有任何上下文。
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["kwargs"] = kw
        return "1"

    class _NoTty:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _NoTty())

    await _frontend().select_rollback_scope(RollbackPreviewView(target_label="back to «fix ci»"))

    assert captured["kwargs"]["header"] is None
    printed = recording_console.export_text()
    assert "rollback target" in printed
    assert "back to «fix ci»" in printed


@pytest.mark.asyncio
async def test_rollback_preview_keeps_every_conflict_row(recording_console, monkeypatch):
    # 被藏起来的冲突正是 --force 会静默覆盖的那一条：无冲突的改动可以截断，
    # 冲突不行——哪怕它排在第 9 个改动上。
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["kwargs"] = kw
        return "1"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    changes = [RollbackChangeRow(path=f"/w/clean{index}.py", action="restore") for index in range(12)]
    changes[8] = RollbackChangeRow(path="/w/edited.py", action="restore", conflict="modified after the checkpoint")
    view = RollbackPreviewView(target_label="back to «fix ci»", changes=tuple(changes))

    await _frontend().select_rollback_scope(view)

    rendered = captured["kwargs"]["header"].value
    assert "/w/edited.py" in rendered
    assert "modified after the checkpoint" in rendered
    # 干净的那些照旧只列前几条，剩下的进脚注。
    assert "/w/clean11.py" not in rendered
    assert "more files" in rendered


@pytest.mark.asyncio
async def test_rollback_preview_falls_back_to_scrollback_when_it_will_not_fit(recording_console, monkeypatch):
    # 冲突多到撑破视口时，整块预览退回 scrollback：那里可以滚动回看，而被
    # prompt_toolkit 从底部截掉的 header 连同选项一起看不见。
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["kwargs"] = kw
        return "1"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    view = RollbackPreviewView(
        target_label="back to «fix ci»",
        changes=tuple(
            RollbackChangeRow(path=f"/w/edited{index}.py", action="restore", conflict="modified since")
            for index in range(40)
        ),
    )

    await _frontend().select_rollback_scope(view)

    assert captured["kwargs"]["header"] is None
    printed = recording_console.export_text()
    assert "/w/edited0.py" in printed
    assert "/w/edited39.py" in printed
