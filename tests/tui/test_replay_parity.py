"""Live vs restored-replay parity (D51): one real run, rendered twice.

`render_parity` drives a real `AgentSession` + SQLite store with the terminal
adapter as its sink, then restores the run the way a cross-process `/resume`
does and replays it. Every difference between the two halves is display
drift; trailing padding is the only thing normalized away.
"""

from __future__ import annotations

from austere.core.tools.contracts.safety import SafetyVerdict
from austere.tui.console import get_console
from tests.helpers.tui_replay_parity import _text, _tool_call, render_parity

_MARK = "──── restored ────"


def _halves(console, **kwargs) -> tuple[list[str], list[str]]:
    render_parity(between=lambda: get_console().print(_MARK, margin=False), **kwargs)
    live, restored = console.export_text().split(_MARK, 1)

    def lines(text: str) -> list[str]:
        return [line.rstrip() for line in text.strip("\n").splitlines()]

    return lines(live), lines(restored)


def test_restored_run_reads_like_live(recording_console):
    live, restored = _halves(recording_console)

    assert restored == live


def test_approval_records_survive_restore(recording_console):
    # Approved over a dangerous verdict, then canceled after an uncertain one:
    # the decision rides the call head live, and a restored run rebuilds the
    # same heads from the durable verdict and the call's own outcome.
    rm = {"command": "rm -rf build", "explanation": "清理构建产物"}
    push = {"command": "git push --force", "explanation": "推送"}
    live, restored = _halves(
        recording_console,
        prompts=("清理一下再推送", "下一轮"),
        responses=[
            _text("先清理。") + _tool_call(0, "bash_rm", "bash", rm),
            _tool_call(0, "bash_push", "bash", push),
            _text("好的。"),
        ],
        approvals=["approve", "cancel_to_human"],
        safety_verdicts={"rm -rf build": SafetyVerdict.DANGEROUS, "git push --force": SafetyVerdict.UNCERTAIN},
    )

    assert restored == live
    assert "● Bash · 清理构建产物 · dangerous · exit 0 · 1s" in live
    assert "● Bash · 推送 · canceled · uncertain" in live
    # One record per decision: no standalone denial line follows the cancel.
    assert not any("denied" in line for line in live)


def test_plain_approval_and_cancel_survive_restore(recording_console):
    # Manual mode, no reviewer: a plain approval is silent, a cancel is noted.
    ok = {"command": "uv run pytest -q", "explanation": "确认没回归"}
    push = {"command": "git push", "explanation": "推送"}
    live, restored = _halves(
        recording_console,
        prompts=("跑测试再推送",),
        responses=[_tool_call(0, "bash_ok", "bash", ok), _tool_call(0, "bash_push", "bash", push)],
        approvals=["approve", "cancel_to_human"],
    )

    assert restored == live
    assert "● Bash · 确认没回归 · exit 0 · 1s" in live
    assert "● Bash · 推送 · canceled" in live
