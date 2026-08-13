from __future__ import annotations

from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter


def test_format_elapsed_uses_minutes_over_60s():
    from austere.tui.layout import format_elapsed

    assert format_elapsed(0.0) == "0s"
    assert format_elapsed(59.9) == "59s"
    assert format_elapsed(60.0) == "1m 0s"
    assert format_elapsed(190.6) == "3m 10s"


def test_executed_turn_prints_done_marker_to_scrollback(recording_console):
    from austere.tui.events import _DONE_WORDS

    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()  # marks a real graph execution
    frontend._end_turn()
    out = recording_console.export_text()
    # The success word is capitalized and rotates through a small set.
    assert any(f"✓ {word.capitalize()}" in out for word in _DONE_WORDS)
    assert "0s" in out
    # The live region is execution-only: nothing lingers after the turn.
    assert frontend._exec_region() == []


def test_stopped_turn_prints_stopped_marker_to_scrollback(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._turn_outcome = "stopped"
    frontend._end_turn()
    out = recording_console.export_text()
    assert "✕ stopped" in out
    assert "done" not in out


def test_canceled_turn_prints_canceled_marker_to_scrollback(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._turn_outcome = "canceled"
    frontend._end_turn()
    assert "✕ canceled" in recording_console.export_text()


def test_running_background_work_replaces_the_done_marker(recording_console):
    # The turn ended, the work did not: a ✓ + "wrapped up" would be a lie while
    # delegations and commands keep running. Only the RUNNING rows count.
    from austere.app.views import ShellTaskRow, SubagentPanelRow

    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (
        SubagentPanelRow("t1", "running", "审查核心", "", 12.0),
        SubagentPanelRow("t2", "completed", "已经完成的", "", 30.0),
    )
    frontend.shell_rows_provider = lambda: (ShellTaskRow("s1", "npm run dev", 30.0),)
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._end_turn()
    out = recording_console.export_text()
    assert "◐" in out
    assert "✓" not in out
    assert "1 exploration · 1 command in background" in out


def test_background_commands_alone_still_replace_the_marker(recording_console):
    # Nothing expanded below the marker, so it keeps its own trailing blank —
    # and the clause pluralizes.
    from austere.app.views import ShellTaskRow
    from austere.tui import display as v2_display

    frontend = TerminalAdapter(PolicySet())
    frontend.shell_rows_provider = lambda: (
        ShellTaskRow("s1", "npm run dev", 30.0),
        ShellTaskRow("s2", "pytest -q", 5.0),
    )
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._end_turn()
    out = recording_console.export_text()
    assert "◐" in out
    assert "2 commands in background" in out
    assert not v2_display.get_display().owes_transcript_gap()


def test_background_clause_rides_a_stopped_outcome(recording_console):
    # How the turn ended and what is still running are two different facts:
    # the stop keeps its own marker and only gains the clause.
    from austere.app.views import SubagentPanelRow

    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (SubagentPanelRow("t1", "running", "审查核心", "", 12.0),)
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._turn_outcome = "stopped"
    frontend._end_turn()
    out = recording_console.export_text()
    assert "✕ stopped" in out
    assert "1 exploration in background" in out


class _WakeSession:
    """Stub with the one query the marker asks (AgentSession.has_pending_background_wake)."""

    def __init__(self, pending: bool):
        self._pending = pending

    def has_pending_background_wake(self) -> bool:
        return self._pending


def test_pending_background_wake_suppresses_the_done_marker(recording_console):
    # A completion is already queued, so the REPL opens a wake turn instead of
    # idling: any marker here would announce a pause that never happens. The
    # turn still tears down — only the print is skipped.
    frontend = TerminalAdapter(PolicySet())
    frontend.session = _WakeSession(True)
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._end_turn()
    assert recording_console.export_text() == ""
    assert frontend._exec_region() == []


def test_pending_wake_still_prints_a_stopped_marker(recording_console):
    # 后台还剩什么与这一轮怎么结束是两件事：吞掉 ✕ 就等于吞掉用户那次 Esc 的反馈。
    frontend = TerminalAdapter(PolicySet())
    frontend.session = _WakeSession(True)
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._turn_outcome = "stopped"
    frontend._end_turn()
    assert "✕ stopped" in recording_console.export_text()


def test_wake_disabled_session_still_prints_the_marker(recording_console):
    # --no-auto-wake / non-tty: nothing will wake the session, so it really does
    # idle and the marker is the truth.
    frontend = TerminalAdapter(PolicySet())
    frontend.session = _WakeSession(False)
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._end_turn()
    assert "✓" in recording_console.export_text()


def test_raising_wake_query_degrades_to_printing_the_marker(recording_console):
    # 抛出不能中断 teardown：turn 会卡在 active、live region 继续转，而在 wake
    # 路径上异常还会从 _run_wake_turn 的 finally 逃出去掀翻 REPL 循环。
    class _BrokenSession:
        def has_pending_background_wake(self) -> bool:
            raise RuntimeError("registry exploded")

    frontend = TerminalAdapter(PolicySet())
    frontend.session = _BrokenSession()
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._end_turn()
    assert "✓" in recording_console.export_text()
    assert frontend._turn_active is False


def _turn_finished_event(payload):
    from austere.core.runtime.event import Event, EventKind

    return Event(run_id="run-1", step_id="", node_id="", kind=EventKind.TURN_FINISHED, payload=payload)


def test_adapter_intercepts_turn_finished_event_without_printing(recording_console):
    # live 路径：事件被拦截存起来，渲染必须等 _end_turn；事件到达时不打印。
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 87000, "outcome": "ok"}))
    assert recording_console.export_text() == ""
    assert frontend._turn_finished_payload == {"duration_ms": 87000, "outcome": "ok"}


def test_end_turn_renders_from_turn_finished_payload(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 87000, "outcome": "ok"}))
    frontend._end_turn()
    out = recording_console.export_text()
    assert "1m 27s" in out  # payload 时长优先于本地 monotonic 计时
    assert "✓" in out


def test_end_turn_renders_error_outcome_from_payload(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 2000, "outcome": "error"}))
    frontend._end_turn()
    out = recording_console.export_text()
    assert "✕ error" in out
    assert "2s" in out


def test_end_turn_local_outcome_beats_payload_ok(recording_console):
    # 审批菜单 fallback cancel 只有 adapter 知道（没有 approval_canceled 的
    # step outcome），本地非 None 的 outcome 必须压过事件里的 "ok"。
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 2000, "outcome": "ok"}))
    frontend._turn_outcome = "canceled"
    frontend._end_turn()
    assert "✕ canceled" in recording_console.export_text()


def test_begin_turn_clears_stale_turn_finished_payload(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 87000, "outcome": "error"}))
    frontend._end_turn()
    frontend._begin_turn()
    assert frontend._turn_finished_payload is None


def test_command_turn_prints_no_done_marker(recording_console):
    # A turn that begins but never runs a graph (a REPL command) prints nothing.
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()  # ticker no-ops without a running loop
    frontend._end_turn()
    assert recording_console.export_text() == ""
    assert frontend._exec_region() == []
