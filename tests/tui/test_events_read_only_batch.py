from __future__ import annotations

from austere.core.runtime.event import EventKind
from austere.tui.events import on_event_v2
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
