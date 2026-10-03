from __future__ import annotations

import pytest

from austere.core.runtime.event import EventKind
from austere.tui.stream import on_event_v2
from tests.helpers.tui_events import _event


def test_read_only_tool_batch_is_summarized_as_2b(recording_console):
    calls = [
        ("list_directory", {"path": "/Users/me/project", "depth": 3}, "."),
        ("read_file", {"file_path": "/Users/me/project/benchmark.cpp"}, "bench"),
        ("read_file", {"file_path": "/Users/me/project/mergesort.cpp"}, "merge"),
        ("read_file", {"file_path": "/Users/me/project/quicksort_benchmark.cpp"}, "quick"),
        ("read_file", {"file_path": "/Users/me/project/shuffle_benchmark.cpp"}, "shuffle"),
    ]
    for name, arguments, text in calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text=text,
            )
        )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    # Committed scroll line is the "2b" tally — one chip per tool type in
    # first-appearance order with the operand noun, no path/file detail (that
    # lived only in the live overlay while the batch ran).
    assert "Listed 1 dir · Read 4 files" in out
    assert "benchmark.cpp" not in out
    assert "/Users/me/project" not in out
    assert "read-only" not in out  # no header line
    assert "├─" not in out and "└─" not in out
    assert "│" not in out


def test_skills_join_mixed_read_batch_and_keep_names_only_in_live_detail(recording_console):
    from austere.tui.display import get_display

    calls = [
        ("git_status", {}),
        ("skill", {"name": "code-review"}),
        ("read_file", {"file_path": "src/main.py"}),
        ("skill", {"name": "karpathy-guidelines"}),
    ]
    for name, arguments in calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text="private manual body",
            )
        )
        on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="tools"))

    view = get_display().read_batch_view()
    assert view is not None
    assert view.summary == (("GitStatus", 1), ("Skill", 2), ("Read", 1))
    assert len(view.recent) == 2
    assert view.recent[-1] == "Loading · karpathy-guidelines"
    assert view.overflow == 2
    assert recording_console.export_text() == ""

    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))
    assert get_display().read_batch_view() is None
    out = recording_console.export_text()
    assert out.strip() == "Ran GitStatus 1 command · Loaded 2 skills · Read 1 file"
    for hidden in ("code-review", "karpathy-guidelines", "src/main.py", "private manual body"):
        assert hidden not in out


def test_single_skill_uses_singular_tally_and_non_read_tool_seals_it(recording_console):
    arguments = {"name": "code-review"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="skill", arguments=arguments))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="skill",
            arguments=arguments,
            status="ok",
            text="manual body",
        )
    )
    assert recording_console.export_text() == ""
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments={"command": "pwd"}))
    assert recording_console.export_text().strip() == "Loaded 1 skill"


def test_failed_skill_leaves_batch_and_keeps_name_error_and_hint(recording_console):
    from austere.tui.display import get_display

    for name, status in (("code-review", "ok"), ("missing-skill", "error")):
        arguments = {"name": name}
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="skill", arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name="skill",
                arguments=arguments,
                status=status,
                text=(
                    "manual body" if status == "ok" else "unknown skill 'missing-skill'.\nHint: check available skills"
                ),
            )
        )

    assert get_display().read_batch_view() is None
    out = recording_console.export_text()
    assert "Loaded 1 skill" in out
    assert "Loaded 2 skills" not in out
    assert out.index("Loaded 1 skill") < out.index("Skill · missing-skill")
    assert "unknown skill" in out and "Hint: check available skills" in out
    assert "manual body" not in out


def test_plan_drafts_join_reads_and_keep_content_only_in_details(recording_console):
    from austere.tui.display import get_display
    from austere.tui.stream import get_event_stream_state
    from austere.tui.transcript.model import TranscriptStore
    from austere.tui.transcript.render import render_block

    store = recording_console.transcript = TranscriptStore()
    calls = [
        ("read_file", {"file_path": "src/main.py"}),
        ("write_plan", {"name": "plan-fix.md", "content": "Private draft body"}),
        ("update_plan", {"old_string": "before", "new_string": "Private revision body"}),
        ("read_file", {"file_path": "src/test.py"}),
        ("update_plan", {"old_string": "before", "new_string": "Private revision body"}),
    ]
    identity = None
    for name, arguments in calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        if identity is None:
            identity = get_event_stream_state().read_batch_block_id
        assert get_event_stream_state().read_batch_block_id == identity
        on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", name=name, decision="allow"))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text="private result",
                display_diff="private diff",
            )
        )
        on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="tools"))
        recent = get_display().read_batch_view().recent
        if name == "write_plan":
            assert recent[-1] == "Writing plan · plan-fix.md"
        elif name == "update_plan":
            assert recent[-1] == "Updating plan"

    view = get_display().read_batch_view()
    assert view.summary == (("Read", 2), ("WritePlan", 1), ("UpdatePlan", 2))
    assert view.overflow == 3
    live = "\n".join("".join(text for _style, text in row) for row in render_block(store.blocks[0], 140))
    assert "Reading 2 files · Writing plan 1 time · Updating plan 2 times" in live
    on_event_v2(_event(EventKind.RUN_PAUSED))
    assert len(store.blocks) == 1
    assert store.blocks[0].id == identity
    summary = "\n".join("".join(text for _style, text in row) for row in render_block(store.blocks[0], 140))
    assert summary.strip() == "Read 2 files · Wrote plan 1 time · Updated plan 2 times"
    narrow = render_block(store.blocks[0], 36)
    assert len(narrow) == 1
    assert "".join(text for _style, text in narrow[0]).rstrip().endswith("…")
    details = "\n".join(
        "".join(text for _style, text in row) for row in render_block(store.blocks[0].for_display(True), 140)
    )
    for hidden in ("Private draft body", "Private revision body", "plan-fix.md", "src/main.py"):
        assert hidden not in live and hidden not in summary
        assert hidden in details
    assert "private result" not in summary and "private diff" not in summary


@pytest.mark.parametrize("name", ["write_plan", "update_plan"])
@pytest.mark.parametrize("retained", [False, True])
@pytest.mark.parametrize("prior", [False, True])
@pytest.mark.parametrize("outcome", ["error", "denied", "interrupted"])
def test_unsuccessful_plan_draft_stays_out_of_success_tally(recording_console, name, retained, prior, outcome):
    from austere.tui.display import get_display
    from austere.tui.stream import flush_event_stream_v2, get_event_stream_state
    from austere.tui.transcript.model import TranscriptStore
    from austere.tui.transcript.render import render_block

    store = recording_console.transcript = TranscriptStore() if retained else None
    if prior:
        for kind in (EventKind.TOOL_CALL_STARTED, EventKind.TOOL_CALL_COMPLETED):
            on_event_v2(_event(kind, node_id="tools", name="read_file", arguments={"file_path": "a.py"}, status="ok"))
    arguments = (
        {"name": "plan-fix.md", "content": "Draft body"}
        if name == "write_plan"
        else {"old_string": "before", "new_string": "after"}
    )
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
    on_event_v2(_event(EventKind.APPROVAL_REQUIRED, node_id="tools", name=name, arguments=arguments))
    if outcome != "interrupted":
        on_event_v2(
            _event(
                EventKind.TOOL_DENIED if outcome == "denied" else EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="error",
                text="User denied execution. Reason: no interaction port" if outcome == "denied" else "plan failed",
            )
        )
    flush_event_stream_v2()
    if store is not None:
        out = "\n".join(
            "".join(text for _style, text in row) for block in store.blocks for row in render_block(block, 140)
        )
    else:
        out = recording_console.export_text()
    assert "Wrote plan" not in out and "Updated plan" not in out
    assert out.count("plan-fix.md" if name == "write_plan" else "austere://plans/") == 1
    assert {"error": "plan failed", "denied": "no interaction port", "interrupted": "interrupted"}[outcome] in out
    if prior:
        assert out.index("Read 1 file") < out.index("WritePlan" if name == "write_plan" else "UpdatePlan")
    assert not get_event_stream_state().read_only_batch
    assert get_event_stream_state().deferred_call_block is None
    assert get_display().read_batch_view() is None


@pytest.mark.parametrize("boundary", ["bash", "write_file", "enter_plan_mode", "exit_plan_mode"])
def test_plan_draft_batch_ends_at_non_batch_tool(recording_console, boundary):
    arguments = {"old_string": "before", "new_string": "after"}
    for kind in (EventKind.TOOL_CALL_STARTED, EventKind.TOOL_CALL_COMPLETED):
        on_event_v2(_event(kind, node_id="tools", name="update_plan", arguments=arguments, status="ok"))
    assert recording_console.export_text() == ""
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=boundary, arguments={}))
    assert recording_console.export_text().strip() == "Updated plan 1 time"


def test_single_read_only_call_uses_same_2b_line(recording_console):
    """紧凑观感不依赖模型的调用节奏:单次调用也走同样的 2b 语法 `Search 1`。"""
    args = {"path": "austere/tui", "pattern": "safety_review"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="rg", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="rg",
            arguments=args,
            status="ok",
            text="match",
        )
    )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    assert "Searched 1 pattern" in out
    assert "safety_review" not in out  # pattern detail stays out of scroll
    assert "│" not in out


def test_thinking_delta_does_not_seal_read_only_batch(recording_console):
    """隐形推理不封口:两次读之间只夹 thinking,应合并成一条 2b,由后续真实事件封口。"""
    for path in ("/repo/a.py", "/repo/b.py"):
        args = {"file_path": path}
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name="read_file",
                arguments=args,
                status="ok",
                text="ok",
            )
        )
        on_event_v2(_event(EventKind.THINKING_DELTA, text="pondering"))
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    # One merged line for both reads — not two separate `Read 1` lines.
    assert "Read 2 files" in out
    assert out.count("Read ") == 1


def test_node_boundaries_do_not_seal_read_only_batch(recording_console):
    """Two read-only tools in SEPARATE ReAct rounds (llm→tools boundaries
    between) must fold into one 2b line, not commit once per round. With
    per-subcommand git labels this is one line carrying both chips, not two."""
    for name in ("git_diff", "git_status"):
        on_event_v2(_event(EventKind.NODE_STARTED, node_id="llm"))
        on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="llm"))
        on_event_v2(_event(EventKind.NODE_STARTED, node_id="tools"))
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments={}))
        on_event_v2(
            _event(EventKind.TOOL_CALL_COMPLETED, node_id="tools", name=name, arguments={}, status="ok", text="ok")
        )
        on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="tools"))
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    git_lines = [line for line in out.splitlines() if "Git" in line]
    assert len(git_lines) == 1
    assert "Ran GitDiff 1 command" in git_lines[0]
    assert "Ran GitStatus 1 command" in git_lines[0]


def test_read_only_start_sets_live_overlay_and_seal_clears_it(recording_console):
    from austere.tui.display import get_display

    args = {"file_path": "/repo/x.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
    on_event_v2(
        _event(EventKind.TOOL_CALL_COMPLETED, node_id="tools", name="read_file", arguments=args, status="ok", text="ok")
    )

    # Overlay is set on the read and survives its (hide()-calling) completion.
    view = get_display().read_batch_view()
    assert view is not None
    assert view.summary == (("Read", 1),)
    assert len(view.recent) == 1
    assert "x.py" in view.recent[0]
    assert view.overflow == 0

    # Sealing the batch (here: turn end) drops the overlay.
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))
    assert get_display().read_batch_view() is None


def test_read_batch_overlay_shows_latest_two_ops_and_overflow(recording_console):
    from austere.tui.display import get_display

    for i in range(5):
        args = {"file_path": f"/f{i}.py"}
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name="read_file",
                arguments=args,
                status="ok",
                text="ok",
            )
        )

    view = get_display().read_batch_view()
    assert view is not None
    assert view.summary == (("Read", 5),)
    # Only the latest two ops in detail, oldest→newest.
    assert len(view.recent) == 2
    assert "f3.py" in view.recent[0]
    assert "f4.py" in view.recent[1]
    # The 3 earlier ops are folded into the tally, surfaced as "+3 more".
    assert view.overflow == 3


def test_failed_lone_read_clears_live_overlay(recording_console):
    """A failed read is the only entry: it pops itself, then flushes an already
    empty batch. The overlay must still clear — not linger after the error."""
    from austere.tui.display import get_display

    args = {"file_path": "/missing.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
    assert get_display().read_batch_view() is not None
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="read_file",
            arguments=args,
            status="error",
            text="no such file",
        )
    )

    assert get_display().read_batch_view() is None
    assert "no such file" in recording_console.export_text()


def test_denied_lone_read_clears_live_overlay(recording_console):
    from austere.tui.display import get_display

    args = {"file_path": "/secret.txt"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
    assert get_display().read_batch_view() is not None
    on_event_v2(
        _event(EventKind.TOOL_DENIED, node_id="tools", name="read_file", arguments=args, reason="policy denied")
    )

    assert get_display().read_batch_view() is None


def test_read_only_tool_error_flushes_prior_batch_and_renders_error(recording_console):
    ok_calls = [
        ("read_file", {"file_path": "/repo/a.py"}, "a"),
        ("read_file", {"file_path": "/repo/b.py"}, "b"),
    ]
    for name, arguments, text in ok_calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text=text,
            )
        )
    failed_args = {"file_path": "/repo/missing.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=failed_args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="read_file",
            arguments=failed_args,
            status="error",
            text="no such file",
        )
    )

    out = recording_console.export_text()
    # Prior ok reads commit as a 2b tally (no filenames); the failed read still
    # renders its own detailed call + error block.
    assert "Read 2" in out
    assert "a.py" not in out
    assert "missing.py" in out
    assert "no such file" in out


def test_non_read_only_tool_start_flushes_pending_read_only_batch(recording_console):
    for path in ("/repo/a.py", "/repo/b.py"):
        args = {"path": path}
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name="read_file",
                arguments=args,
                status="ok",
                text=path,
            )
        )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_STARTED,
            node_id="tools",
            name="calculator",
            arguments={"expression": "6*7"},
        )
    )
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="calculator"))

    out = recording_console.export_text()
    batch_line = "Read 2"
    assert batch_line in out
    assert out.index(batch_line) < out.index("Calculator · 6*7")


def test_read_only_tool_batch_tallies_mixed_tool_types(recording_console):
    calls = [
        ("grep", {"path": "src", "pattern": "TODO"}, "src/app.py:1:TODO"),
        ("find_files", {"path": "tests", "include": "*.py"}, "tests/test_app.py"),
        ("list_directory", {"path": "doc"}, "doc/README.md"),
        ("file_info", {"file_path": "src/app.py"}, "info"),
        ("file_info", {"file_path": "src/config.py"}, "info"),
    ]
    for name, arguments, text in calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text=text,
            )
        )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    # One chip per tool type, first-appearance order; grep→Search, file_info→FileInfo.
    assert "Searched 1 pattern · Found 1 glob · Listed 1 dir · Inspected 2 files" in out
    assert "TODO" not in out
    assert "app.py" not in out


def test_read_only_git_batch_keeps_subcommand_labels(recording_console):
    calls = [
        ("git_status", {}, "clean"),
        ("git_log", {"max_count": 5}, "log"),
        ("git_diff", {"staged": True}, "diff"),
    ]
    for name, arguments, text in calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text=text,
            )
        )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    # Each git subcommand keeps its own chip (first-appearance order), counted as
    # commands; no raw lowercase token leaks.
    assert "Ran GitStatus 1 command · Ran GitLog 1 command · Ran GitDiff 1 command" in out
    assert "git · status" not in out


def test_read_batch_overlay_shows_git_context_economy_args(recording_console):
    # The collapsed-tree detail must distinguish a stat=true scout call from a
    # full-patch call, and surface include_body on git_log — otherwise the
    # scout-then-requery pair renders as two identical entries.
    from austere.tui.display import get_display

    calls = [
        ("git_diff", {"staged": True, "stat": True}),
        ("git_show", {"ref": "HEAD~2", "stat": True}),
    ]
    for name, arguments in calls:
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=arguments))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name=name,
                arguments=arguments,
                status="ok",
                text="ok",
            )
        )

    view = get_display().read_batch_view()
    assert view is not None
    assert "--staged --stat" in view.recent[0]
    assert "HEAD~2 --stat" in view.recent[1]


def test_read_batch_overlay_shows_git_log_include_body(recording_console):
    from austere.tui.display import get_display

    args = {"include_body": True}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="git_log", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="git_log",
            arguments=args,
            status="ok",
            text="ok",
        )
    )

    view = get_display().read_batch_view()
    assert view is not None
    assert "include_body" in view.recent[0]


def test_plan_phase_reads_fold_into_one_2b_line(recording_console):
    # Plan-mode reads fold across rounds like normal mode: plan node boundaries
    # (plan_draft) no longer seal the batch, so the whole read burst commits as
    # one 2b line at turn end.
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="plan_enter"))
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="plan_draft"))
    args = {"path": "/ws", "depth": 2}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="plan_tools", name="list_directory", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="plan_tools",
            name="list_directory",
            arguments=args,
            status="ok",
            text="ok",
        )
    )
    on_event_v2(_event(EventKind.NODE_STARTED, node_id="plan_draft"))
    for path in ("/ws/a.py", "/ws/b.py"):
        file_args = {"file_path": path}
        on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="plan_tools", name="read_file", arguments=file_args))
        on_event_v2(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="plan_tools",
                name="read_file",
                arguments=file_args,
                status="ok",
                text="ok",
            )
        )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    assert "Listed 1 dir · Read 2 files" in out


# 子代理进度行借用同一套只读文法（format_subagent_action 与批次同住 events.py）。


def test_subagent_read_only_action_takes_the_main_agent_grammar(recording_console):
    """委托出去的读也是读:同一次 read_file,主 agent 与子代理必须同形。

    子 run 的进度行原样是 `→ read_file({...})`——一串 JSON;而同一个操作主
    agent 的 live overlay 早就有说法。断言直接拿两边的输出对比,而不是抄一份
    期望字符串:后者会随取材逻辑(路径相对化、时态)悄悄失配。
    """
    from austere.tui.display import get_display
    from austere.tui.stream import format_subagent_action

    args = {"file_path": "/ws/doc/frontend_integration.md", "offset": 1, "limit": 100}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=args))
    view = get_display().read_batch_view()
    assert view is not None

    action = '→ read_file({"file_path": "/ws/doc/frontend_integration.md", "offset": 1, "limit": 100})'
    assert format_subagent_action(action) == view.recent[-1]
    assert format_subagent_action(action).startswith("Reading · ")
    assert format_subagent_action('→ rg({"path": "austere/tui", "pattern": "subagent"})').startswith("Searching · ")


def test_subagent_action_without_read_only_grammar_passes_through():
    """没有对应文法的行原样透传,不猜。

    拒绝行、节点失败行不是工具调用;不在只读词汇表里的调用、以及任何解析不出
    结构的行(措辞漂移、参数不是 JSON 对象)同样只能照抄——猜一个说法比原样
    显示更糟。
    """
    from austere.tui.stream import format_subagent_action

    for line in (
        "✗ denied: write_file",
        '! node failed: {"error": "boom"}',
        '→ write_file({"file_path": "/ws/a.py"})',
        "→ read_file(paths.py)",
        "spawned: map path handling",
    ):
        assert format_subagent_action(line) == line


def test_subagent_action_with_unusable_arguments_falls_back_to_the_raw_line():
    """取材失败只丢这一行的文法,不丢整块 live 区。

    参数是子 agent 的原始模型输出——TOOL_CALL_STARTED 早于 schema 绑定发出,
    类型不对的值(git_log 的 max_count 走 int())到得了这里。主 agent 那条路在
    事件处理里算这行,新增的两个调用点却在 prompt_toolkit 的逐帧重绘里。
    """
    from austere.tui.stream import format_subagent_action

    for line in (
        '→ git_log({"max_count": "many"})',
        '→ git_log({"max_count": ["nope"]})',
    ):
        assert format_subagent_action(line) == line


def test_image_read_result_leaves_batch_and_prints_info_line(recording_console):
    """图片读取不能被 "Read N files" 聚合吞掉:几 MB 的 wire 负载进上下文必须
    在 live transcript 可见(渲染器 info 行是 replay 输出的 live 对应物)。"""
    text_args = {"file_path": "/repo/a.py"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=text_args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="read_file",
            arguments=text_args,
            status="ok",
            text="1\thello",
        )
    )
    image_args = {"file_path": "/repo/shot.png"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=image_args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="read_file",
            arguments=image_args,
            status="ok",
            text="Read image file: /repo/shot.png (image/png, 1024x768, 2097152 bytes)",
            display_metadata={"image": {"mime_type": "image/png", "width": 1024, "height": 768, "size_bytes": 2097152}},
        )
    )
    on_event_v2(_event(EventKind.RUN_PAUSED, node_id="llm"))

    out = recording_console.export_text()
    # 前面的纯文本读仍聚合;图片读单独成行,带格式/尺寸/大小。
    assert "Read 1 file" in out
    assert "shot.png" in out
    assert "image/png" in out
    assert "1024x768" in out
    assert "2.0 MB" in out
