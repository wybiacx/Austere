from __future__ import annotations

import pytest
from rich.style import Style

from austere.core.runtime.event import EventKind
from austere.tui import display as v2_display
from austere.tui.stream import on_event_v2
from austere.tui.theme import PALETTE
from tests.helpers.tui_events import _bullet_triplet, _event


@pytest.mark.parametrize("name", ["write_file", "update_file"])
@pytest.mark.parametrize("status,style", [("ok", "success"), ("error", "danger")])
def test_file_result_has_status_bullet(recording_console, name, status, style):
    args = {"file_path": "x.py", "content": "new", "old_string": "old", "new_string": "new"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, name=name, arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, name=name, decision="allow", auto_approved=True))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name=name,
            arguments=args,
            status=status,
            text="wrote" if status == "ok" else "disk full",
            display_diff="--- x.py\n+++ x.py\n@@ -1 +1 @@\n-old\n+new" if status == "ok" else "",
        )
    )
    assert _bullet_triplet(recording_console) == Style.parse(PALETTE[style]).color.triplet
    out = recording_console.export_text()
    assert out.count("●") == 1
    assert out.count("x.py") == 1
    if status == "error":
        assert "disk full" in out
    else:
        assert "old" in out and "new" in out


def test_auto_approved_write_renders_single_head_not_duplicate(recording_console):
    args = {"file_path": "x.py", "content": "body"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="write_file", arguments=args))
    assert recording_console.export_text() == ""
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="write_file",
            auto_approved=True,
            approval_mode="auto_edits",
        )
    )
    # Auto-approval is silent: the duplicate pre-execution call head is discarded.
    assert recording_console.export_text() == ""
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="write_file",
            arguments=args,
            status="ok",
            text="wrote",
        )
    )
    out = recording_console.export_text()
    # Exactly one head + content, no duplicate line and no "auto approved" ceremony.
    assert out.count("Write · x.py") == 1
    assert "auto approved" not in out
    assert "policy ·" not in out


def test_safe_verdict_merges_into_deferred_call_head(recording_console):
    args = {"command": "uv run pytest -q", "description": "run tests"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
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
    # Held through the review: nothing in scrollback yet.
    assert recording_console.export_text() == ""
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
    # Still held through the run: the verdict rides the merged completion head.
    assert recording_console.export_text() == ""
    display = v2_display.get_display()
    assert display.mode == "tool_output"
    tail = display.tool_tail()
    assert tail is not None
    assert tail.command == "uv run pytest -q"
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            arguments=args,
            status="ok",
            text="all passed\n[exit code: 0]",
        )
    )
    out = recording_console.export_text()
    head_line = next(line for line in out.splitlines() if "Bash" in line)
    assert "safe · exit 0" in head_line
    assert "mini-model" not in out
    assert "auto approved" not in head_line
    assert "safety · Bash" not in out
    assert "uv run pytest -q" in out


def test_held_bash_hands_its_explanation_to_the_live_tail(recording_console):
    # The live head's context is renderer-owned and sourced from the held call
    # block, exactly like the command: the raw output stream carries neither.
    args = {"command": "uv run pytest -q", "explanation": "run the suite after the edit"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="allow",
            name="bash",
            auto_approved=True,
            approval_mode="auto",
        )
    )
    tail = v2_display.get_display().tool_tail()
    assert tail is not None
    assert tail.command == "uv run pytest -q"
    assert tail.head_suffix == "run the suite after the edit"


def test_completion_without_policy_event_renders_one_merged_block(recording_console):
    # Replay/degenerate paths (no POLICY_DECIDED): the held call block is
    # superseded by the merged completion — command + output in one block,
    # exit on the head, never a duplicate call head.
    args = {"command": "make", "description": "build"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash",
            arguments=args,
            status="ok",
            text="done\n[exit code: 0]",
        )
    )
    out = recording_console.export_text()
    assert out.count("Bash") == 1
    assert "exit 0" in out
    assert "make" in out
    assert "⎿ done" in out
    assert "│" not in out
    assert out.index("make") < out.index("done")


def test_held_execution_call_flushes_standalone_when_completion_never_arrives(recording_console):
    # Safety net: a crash/stop between authorization and completion must not
    # lose the command — the turn-end flush prints the held call block as the
    # classic standalone head + command, marked as what it is. Committing it
    # bare would read as a call that simply happened, when in fact nobody knows
    # whether it finished; the red ● and the word are the whole difference.
    args = {"command": "uv run pytest", "description": "run tests"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(
        _event(
            EventKind.POLICY_DECIDED,
            node_id="tools",
            decision="require_approval",
            name="bash",
            auto_approved=True,
            approval_mode="auto",
        )
    )
    assert recording_console.export_text() == ""

    from austere.tui.stream import flush_event_stream_v2

    flush_event_stream_v2()
    out = recording_console.export_text()
    assert "Bash" in out
    assert "uv run pytest" in out
    head = next(line for line in out.splitlines() if "Bash" in line)
    assert head.startswith("● ")
    assert head.endswith("· interrupted")


def test_canceled_sync_explore_commits_a_loud_block_not_a_bare_head(recording_console):
    # 用户取消一次前台探索:工具节点补发的收口事件在这里收口那个被扣住的
    # call block。少了它,轮次末尾落盘的就是一行光秃秃的 `Explore · <摘要>`
    # ——读起来像这次委托正常发生过。
    args = {"task": "map paths", "expected_output": "anchors", "task_summary": "摸清路径处理"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="explore", arguments=args))
    on_event_v2(
        _event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="explore", approval_mode="manual")
    )
    assert recording_console.export_text() == ""

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="explore",
            arguments=args,
            status="error",
            text="Tool execution was interrupted after it may have started: user stop.",
        )
    )

    out = recording_console.export_text()
    head = next(line for line in out.splitlines() if "Explore" in line)
    assert head.startswith("● ")
    assert "摸清路径处理" in head and "failed" not in head
    assert "⎿ failed · Tool execution was interrupted after it may have started" in out
