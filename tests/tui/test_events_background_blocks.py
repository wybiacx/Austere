from __future__ import annotations

from austere.core.runtime.event import EventKind
from austere.tui.events import on_event_v2
from tests.helpers.tui_events import _bullet_triplet, _event


def test_background_companion_tools_render_one_block_per_call(recording_console):
    # bash_output/bash_kill call and result blocks both lead with the task id;
    # the held call block is superseded by the completion so each call is ONE
    # compact block: `BashOutput · <task_id>` head + result body.
    args = {"task_id": "463e2a44f0b6"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_output", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="bash_output"))
    # Held through the (fast) read: nothing printed at authorization.
    assert recording_console.export_text() == ""
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_output",
            arguments=args,
            status="ok",
            text="status: running\noutput:\nINFO: 127.0.0.1 GET /api 200 OK",
        )
    )
    out = recording_console.export_text()
    assert "BashOutput · 463e2a44f0b6" in out
    assert "⎿ status: running" in out
    assert "│" not in out
    assert out.count("BashOutput") == 1
    assert "task_id:" not in out

    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_kill", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="bash_kill"))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_kill",
            arguments=args,
            status="ok",
            text="[killed background task '463e2a44f0b6'; exit code -9]",
        )
    )
    out = recording_console.export_text()
    assert "BashKill · 463e2a44f0b6" in out
    assert out.count("BashKill") == 1
    assert "task_id:" not in out


def test_background_companion_wait_stream_stays_live_only(recording_console):
    # A blocking bash_output(wait=...) tails the task live, but the committed
    # record is still the companion block: the raw stream carries neither the
    # task id nor the status line.
    args = {"task_id": "463e2a44f0b6", "wait": 30}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_output", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="bash_output"))
    on_event_v2(
        _event(
            EventKind.TOOL_OUTPUT_DELTA,
            node_id="tools",
            name="bash_output",
            stream="combined",
            text="build step 1\n",
        )
    )
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_output",
            arguments=args,
            status="ok",
            text="status: exited with code 0\noutput:\nbuild step 1",
        )
    )

    out = recording_console.export_text()
    assert "BashOutput · 463e2a44f0b6" in out
    assert "⎿ status: exited with code 0" in out
    # One block only: the generic streamed-output window must not commit too.
    assert out.count("BashOutput") == 1
    assert "build step 1" in out
    assert out.count("build step 1") == 1


def test_background_companion_success_renders_green_bullet(recording_console):
    from austere.tui.theme import PALETTE

    args = {"task_id": "463e2a44f0b6"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_output", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_output",
            arguments=args,
            status="ok",
            text="status: running",
        )
    )
    # A successful read commits a green ● in the far-left gutter, same signal as
    # the bash execution block these companions serve.
    assert _bullet_triplet(recording_console).hex == PALETTE["success"]


def test_background_companion_failure_renders_red_bullet(recording_console):
    from austere.tui.theme import PALETTE

    args = {"task_id": "deadbeef"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash_kill", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="bash_kill",
            arguments=args,
            status="error",
            text="no such task 'deadbeef'",
        )
    )
    # A failed kill commits a red ● — scannable at a glance.
    assert _bullet_triplet(recording_console).hex == PALETTE["danger"]


def test_explore_streams_progress_live_and_commits_one_merged_block(recording_console):
    from austere.tui.display import get_display
    from austere.tui.theme import PALETTE
    from austere.tui.tool_renderers import get_renderer

    # The subagent's progress lines are a running-time surface: they tail in the
    # live box (whose head carries the summary, so it says what is being
    # explored) and the completion commits ONE merged block — head with the
    # summary and the delegation cost, then the conclusion. Sync path:
    # run_in_background=false is what selects the merged-block grammar (the
    # background default renders a small spawn block instead).
    args = {
        "task": "map every path-validation site",
        "expected_output": "file:line anchors",
        "task_summary": "摸清路径处理",
        "run_in_background": False,
    }
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="explore", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="explore"))
    # Authorization opens the live box before the first delta: a sub-run is
    # silent for seconds while its first LLM call runs.
    tail = get_display().tool_tail()
    assert tail is not None
    # No identifier line — the task has no display slot; the head says it all.
    assert tail.command == ""
    assert tail.head_suffix == "摸清路径处理"
    for index in range(8):
        on_event_v2(
            _event(
                EventKind.TOOL_OUTPUT_DELTA,
                node_id="tools",
                name="explore",
                stream="stdout",
                text=f'→ read_file({{"file_path": "paths{index}.py"}})\n',
            )
        )
    # Progress lines are long absolute paths in JSON args, so the box keeps a
    # shorter tail than the shared default — it must not push the prompt down.
    tail = get_display().tool_tail()
    assert len(tail.lines) == get_renderer("explore").live_output_max_lines
    assert tail.lines[-1][1].endswith('paths7.py"})')
    # The sync path has no registry to pull from, so the live head's running
    # count comes from this stream — tallied at append time, which is why the
    # short tail budget above does not lose the calls it scrolled past.
    assert tail.tool_calls == 8
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="explore",
            arguments=args,
            status="ok",
            text="paths.py:88 _resolve() is the single funnel",
            display_metadata={"subagent": {"model": "mini-model", "steps": 9, "usage": {}}},
        )
    )

    # Read the bullet before exporting: export_text() clears the record buffer.
    assert _bullet_triplet(recording_console).hex == PALETTE["success"]
    out = recording_console.export_text()
    assert out.count("Explore") == 1
    assert "Explore · 摸清路径处理 · mini-model · 9 steps" in out
    assert "map every path-validation site" not in out
    assert "⎿ paths.py:88" in out
    # The progress stream never reaches scrollback — the conclusion block owns it.
    assert "read_file" not in out


def test_live_tool_count_survives_the_raw_line_buffer_rolling_over():
    # The window keeps a bounded number of raw lines; the tally is taken as each
    # line arrives, so dropping old lines can never walk the count backwards.
    from austere.tui.events import (
        _TOOL_OUTPUT_RAW_LINE_LIMIT,
        _append_tool_output_line,
        _ToolOutputWindow,
    )

    window = _ToolOutputWindow(name="explore", lines=[])
    total = _TOOL_OUTPUT_RAW_LINE_LIMIT + 20
    for index in range(total):
        _append_tool_output_line(window, "stdout", f"→ read_file(a{index}.py)")
    assert len(window.lines) == _TOOL_OUTPUT_RAW_LINE_LIMIT
    assert window.tool_calls == total


def test_live_tool_count_is_gated_on_the_renderers_marker(recording_console):
    from austere.tui.display import get_display

    # The marker belongs to the renderer (explore's subagent trail is the only
    # countable stream today). A bash command whose stdout happens to print the
    # same glyph must not be counted as tool calls.
    args = {"command": "make", "explanation": "build"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="bash"))
    for index in range(3):
        on_event_v2(
            _event(
                EventKind.TOOL_OUTPUT_DELTA,
                node_id="tools",
                name="bash",
                stream="stdout",
                text=f"→ linking target {index}\n",
            )
        )
    tail = get_display().tool_tail()
    assert tail is not None
    assert tail.lines[-1][1] == "→ linking target 2"
    assert tail.tool_calls == 0


def test_background_explore_spawn_commits_small_block_not_merged(recording_console):
    from austere.tui.display import get_display

    # Background spawn (the default): the omitted run_in_background key is
    # ambiguous at hold time — the renderer cannot see whether the wiring has
    # a registry — so authorization HOLDS the block (the live head carries the
    # summary for the beat the spawn takes). Ambiguity must resolve toward
    # holding: a held block is reversible, and here the completion's
    # subagent_background metadata supersedes it with a single head line —
    # one block, never a duplicate call head. The promise prose in the result
    # text is model-facing and stays out of scrollback.
    args = {"task": "map every path-validation site", "expected_output": "anchors", "task_summary": "摸清路径处理"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="explore", arguments=args))
    on_event_v2(_event(EventKind.POLICY_DECIDED, node_id="tools", decision="allow", name="explore"))
    tail = get_display().tool_tail()
    assert tail is not None
    assert tail.head_suffix == "摸清路径处理"
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="explore",
            arguments=args,
            status="ok",
            text=(
                "[subagent task ab12cd34ef56 started in background]\n"
                "It runs concurrently with your turn. Do NOT poll or busy-wait."
            ),
            display_metadata={
                "subagent_background": {"task_id": "ab12cd34ef56", "task": "map every path-validation site"}
            },
        )
    )

    assert get_display().tool_tail() is None
    out = recording_console.export_text()
    assert out.count("Explore") == 1
    assert "Explore · 摸清路径处理 · task ab12cd34ef56 · background" in out
    assert "map every path-validation site" not in out
    assert "Do NOT poll" not in out


def test_pre_background_run_replay_keeps_merged_block_and_bullet(recording_console):
    from austere.tui.theme import PALETTE

    # 旧 run(后台功能之前保存)的 explore 参数没有 run_in_background 键,但
    # 结果带 display_metadata["subagent"]——判据必须以结果元数据优先,回放
    # 仍是合并块 + ● bullet,而不是按参数缺省误判成后台的分离小块。
    args = {"task": "map every path-validation site", "expected_output": "anchors"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="explore", arguments=args))
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            node_id="tools",
            name="explore",
            arguments=args,
            status="ok",
            text="paths.py:88 _resolve() is the single funnel",
            display_metadata={"subagent": {"model": "mini-model", "steps": 9, "usage": {}}},
        )
    )

    assert _bullet_triplet(recording_console).hex == PALETTE["success"]
    out = recording_console.export_text()
    assert out.count("Explore") == 1
    assert "⎿ paths.py:88" in out
