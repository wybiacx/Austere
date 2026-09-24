from __future__ import annotations

import pytest

from austere.core.runtime.event import EventKind
from austere.tui import display as v2_display
from austere.tui.stream import on_event_v2
from tests.helpers.tui_events import _bullet_triplet, _event


@pytest.mark.parametrize("kind", [EventKind.TOOL_INVOCATION_UNKNOWN, EventKind.POLICY_DECIDED])
def test_risk_events_keep_identifiers_and_reason_neutral(recording_console, kind):
    from rich.text import Text

    from austere.tui.theme import PALETTE

    on_event_v2(
        _event(
            kind,
            name="bash",
            arguments={"command": "echo pending"},
            decision="deny",
            risk="runs_code",
            reason="diagnostic detail",
        )
    )
    text = Text.from_ansi(recording_console.export_text(styles=True))
    reason_style = text.get_style_at_offset(recording_console, text.plain.index("diagnostic detail"))
    name_style = text.get_style_at_offset(recording_console, text.plain.index("Bash"))
    assert reason_style.color.name == "default"
    assert name_style.color.name == PALETTE["tool_text"]
    state = "unknown" if kind == EventKind.TOOL_INVOCATION_UNKNOWN else "policy denied"
    color = "warning" if kind == EventKind.TOOL_INVOCATION_UNKNOWN else "danger"
    assert text.get_style_at_offset(recording_console, text.plain.index(state)).color.name == PALETTE[color]
    if kind == EventKind.TOOL_INVOCATION_UNKNOWN:
        assert (
            text.get_style_at_offset(recording_console, text.plain.index("echo pending")).color.name
            == PALETTE["tool_text"]
        )


def test_tool_denied_renders_warning(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_DENIED,
            name="run_bash",
            text="user denied the action",
        )
    )
    out = recording_console.export_text()
    assert "denied" in out
    assert "user denied" in out


def test_ask_user_question_denied_renders_red_bullet_and_reason_branch(recording_console):
    from austere.tui.theme import PALETTE

    on_event_v2(
        _event(
            EventKind.TOOL_DENIED,
            node_id="tools",
            name="ask_user_question",
            arguments={"questions": [{"id": "q1", "question": "?"}]},
            text="User did not answer tool 'ask_user_question'. Feedback from user: user question canceled",
        )
    )
    triplet = _bullet_triplet(recording_console)
    from rich.text import Text

    rich_text = Text.from_ansi(recording_console.export_text(styles=True))
    out = rich_text.plain
    reason_style = rich_text.get_style_at_offset(recording_console, out.index("user question canceled"))
    assert reason_style.color.name == "default"
    # A canceled question mirrors the success block: a red ● head with the
    # reason on its own ⎿ line (not the generic "· denied ·" one-liner).
    assert triplet is not None and triplet.hex == PALETTE["danger"]
    assert "AskUserQuestion" in out
    assert "⎿" in out
    assert "user question canceled" in out


def test_policy_decided_allow_is_silent(recording_console):
    on_event_v2(_event(EventKind.POLICY_DECIDED, decision="allow", name="read_file"))
    assert recording_console.export_text() == ""


@pytest.mark.parametrize(
    ("name", "display_name"),
    [
        ("dangerous_tool", "dangerous_tool"),
        ("write_file", "Write"),
        ("Write", "Write (external)"),
    ],
)
def test_policy_decided_deny_renders_unambiguous_display_name(recording_console, name, display_name):
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            decision="deny",
            name=name,
            reason="blocked by policy",
        )
    )
    out = recording_console.export_text()
    assert f"policy · {display_name} · policy denied" in out
    assert "blocked by policy" in out


def test_policy_decided_require_approval_is_silent(recording_console):
    """审批面板紧随其后并携带全部信息;scrollback 不再回显 review required 块。"""
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="write_file",
            auto_approved=False,
            reason="state changes and code execution need approval",
        )
    )
    assert recording_console.export_text() == ""


def test_policy_decided_auto_approved_holds_execution_call_for_merged_block(recording_console):
    # Auto-approved bash: the call block stays held through the run (the
    # command lives in the live toolbar) and the completion prints one merged
    # block — no "auto approved" ceremony anywhere.
    args = {"command": "ls", "description": "list"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=True,
            approval_mode="auto_edits",
            reason="state changes and code execution need approval",
        )
    )
    # Nothing reaches scrollback while the command runs; the toolbar carries it.
    assert recording_console.export_text() == ""
    display = v2_display.get_display()
    assert display.mode == "tool_output"
    tail = display.tool_tail()
    assert tail is not None
    assert tail.command == "ls"
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            arguments=args,
            status="ok",
            text="a.txt\n[exit code: 0]",
        )
    )
    out = recording_console.export_text()
    assert "Bash · exit 0" in out
    assert "ls" in out
    assert "⎿ a.txt" in out
    assert "│" not in out
    assert out.count("Bash") == 1
    assert "auto approved" not in out
    assert "review required" not in out
    assert "state changes and code execution need approval" not in out


def test_policy_decided_pending_safety_review_sets_spinner_status_not_scrollback(recording_console):
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=False,
            pending_safety_review=True,
            approval_mode="auto_edits",
            reason="state changes and code execution need approval",
        )
    )
    # 瞬态进度住 live spinner 行,scrollback 不留任何东西。
    assert recording_console.export_text() == ""
    status = v2_display.get_display().status_line()
    assert status is not None
    assert status.kind == "safety_review"
    assert status.label == "safety · Bash"


def test_safe_by_review_event_sequence_never_prints_review_required(recording_console):
    """safe-by-review 全序列:审查中 → 自动放行,任何时刻不出现 review required。"""
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=False,
            pending_safety_review=True,
            approval_mode="auto_edits",
        )
    )
    on_event_v2(
        _event(
            EventKind.SAFETY_REVIEWED,
            node_id="tools",
            name="bash",
            verdict="safe",
            reason="read-only",
            model="mini-model",
        )
    )
    out = recording_console.export_text()
    assert "safety · Bash · safe · mini-model" in out
    assert "review required" not in out
    # Verdict clears the transient spinner status.
    assert v2_display.get_display().status_line() is None


def test_safety_reviewed_safe_renders_safe_line(recording_console):
    on_event_v2(
        _event(
            EventKind.SAFETY_REVIEWED,
            node_id="tools",
            name="bash",
            verdict="safe",
            reason="read-only",
            model="mini-model",
        )
    )
    out = recording_console.export_text()
    assert "safety · Bash · safe · mini-model" in out


def test_safety_verdict_line_packs_against_tool_head(recording_console):
    """结论行是紧凑单行,与相邻的紧凑工具行遵循同一打包协议(无空行)。"""
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            node_id="tools",
            name="skill",
            arguments={"name": "demo"},
        )
    )
    on_event_v2(
        _event(
            EventKind.SAFETY_REVIEWED,
            node_id="tools",
            name="bash",
            verdict="safe",
            reason="read-only",
            model="mini-model",
        )
    )
    out = recording_console.export_text()
    assert "\n\n" not in out.strip("\n")


@pytest.mark.parametrize("verdict", ["uncertain", "dangerous", ""])
def test_safety_reviewed_non_safe_is_silent(recording_console, verdict):
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=False,
            pending_safety_review=True,
            approval_mode="auto_edits",
        )
    )
    on_event_v2(
        _event(
            EventKind.SAFETY_REVIEWED,
            node_id="tools",
            name="bash",
            verdict=verdict,
            reason="whatever",
        )
    )
    assert recording_console.export_text() == ""
    # Non-safe verdicts also clear the transient spinner status; the approval
    # panel renders the verdict next.
    assert v2_display.get_display().status_line() is None
