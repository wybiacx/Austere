"""快照生成的确定性、环境隔离与代表性交互布局检查。

双次生成一致不等于与已认可的历史画面比较；外观验收仍需人工查看产物。
"""

from __future__ import annotations

import os

import pytest

from tests.helpers.tui_snapshot import all_scenarios, run_all
from tests.helpers.tui_snapshot.harness import pinned_tui_environment

# 基线仅 POSIX 有效：展示路径分隔符依赖 os.sep（events._display_path_separators）。
pytestmark = pytest.mark.skipif(os.name == "nt", reason="snapshot baseline is POSIX-only")


def test_scenario_keys_unique():
    keys = [entry.key() for entry in all_scenarios()]
    assert len(keys) == len(set(keys)), "场景 key（family/name）必须唯一，否则产物互相覆盖"


@pytest.mark.parametrize("caller_term", ["dumb", "vt100", None])
def test_snapshot_environment_pins_and_restores_terminal(monkeypatch, caller_term):
    if caller_term is None:
        monkeypatch.delenv("TERM", raising=False)
    else:
        monkeypatch.setenv("TERM", caller_term)
    with pinned_tui_environment():
        assert os.environ["TERM"] == "xterm-256color"
    assert os.environ.get("TERM") == caller_term


def test_approval_snapshots_do_not_depend_on_callers_terminal(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    expected = run_all(only="approval")
    assert expected
    monkeypatch.setenv("TERM", "dumb")
    assert run_all(only="approval") == expected
    assert os.environ["TERM"] == "dumb"


def test_modal_status_snapshots_use_real_toolbar():
    snapshots = run_all(only="fullscreen")
    normal = snapshots["fullscreen/status-normal"]["status-normal.txt"]
    for value in ("demo-model", "high", "plan", "1 shell", "1 subagent", "50%"):
        assert value in normal
    for presentation in ("docked", "fullscreen"):
        name = f"status-modal-{presentation}"
        modal = snapshots[f"fullscreen/{name}"][f"{name}.txt"]
        assert len(modal.splitlines()) == 24
        # The legend sits on the panel's bottom border (D47).
        assert "esc cancel" in modal.splitlines()[-1]
        assert "manual" not in modal
        assert "shift+tab" not in modal
        for value in ("demo-model", "high", "plan", "1 shell", "1 subagent", "50%"):
            assert value not in modal


def test_active_approval_snapshots_hide_tail_and_show_numbered_actions():
    snapshots = run_all(only="fullscreen")
    for tool in ("web_search", "bash", "write_file", "update_file", "exit_plan_mode"):
        for columns, rows in ((80, 24), (60, 12), (36, 8)):
            name = f"approval-active-{tool}-{columns}x{rows}"
            text = snapshots[f"fullscreen/{name}"][f"{name}.txt"]
            # The grid harness trims trailing blank screen rows.
            assert 0 < len(text.splitlines()) <= rows
            assert "Working" not in text and "esc stop" not in text and "APPROVAL_TODO" not in text
            assert "1. " in text
            cancel = "3. cancel" if tool == "bash" else "4. return to user" if tool == "exit_plan_mode" else "2. cancel"
            assert cancel in text
            assert "Window too small" not in text


def _unframe(line: str) -> str:
    """A docked panel row without its frame's side borders and padding."""
    from austere.tui.theme import GLYPHS

    side = GLYPHS["frame_side"]
    return line.removeprefix(f"{side} ").rstrip().removesuffix(side).rstrip()


def test_auto_approval_over_half_screen_keeps_remaining_chat():
    snapshots = run_all(only="approval-auto-over-half")
    text = snapshots["fullscreen/approval-auto-over-half"]["approval-auto-over-half.txt"]
    lines = [_unframe(line) for line in text.splitlines()]
    assert "CHAT_CONTEXT" in text
    assert lines[11] == "preview 0"
    assert lines[20] == "preview 9"
    assert "Approve" in lines[21] and "Deny" in lines[22]


@pytest.mark.parametrize("name", ["approval-bash-over-half", "approval-bash-wrapped"])
def test_bash_approval_snapshots_use_available_space_without_hiding_chat(name):
    from austere.tui.theme import GLYPHS

    snapshots = run_all(only=name)
    text = snapshots[f"fullscreen/{name}"][f"{name}.txt"]
    lines = text.splitlines()
    assert "Review the operation before continuing." in text
    top = next(index for index, line in enumerate(lines) if line.startswith(GLYPHS["frame_top_left"]))
    assert 0 < top < 12
    assert "1. accept" in text and "2. remember" in text and "3. cancel" in text
    if name == "approval-bash-over-half":
        assert "echo item_0" in text and "echo item_5" in text
    else:
        assert text.count("x") == 240
        assert "END_MARKER" in text


def test_double_run_is_byte_identical():
    first = run_all()
    second = run_all()
    assert set(first) == set(second)
    for key in first:
        assert first[key] == second[key], f"scenario {key} 两遍输出不一致"
    # 每个场景至少产出一份产物，且 console 场景同时有 .txt 与 .ansi。
    for entry in all_scenarios():
        artifacts = first[entry.key()]
        assert artifacts, f"scenario {entry.key()} 没有产物"
        if entry.kind == "console":
            assert f"{entry.name}.txt" in artifacts and f"{entry.name}.ansi" in artifacts
