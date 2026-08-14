from __future__ import annotations

from austere.app.session import SessionStatus
from austere.app.views import TaskPanelRow
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter
from austere.tui.live.panels import _subagent_panel_rows, task_panel_rows
from austere.tui.theme import GLYPHS
from tests.helpers.tui_input_app import _expand_chip


def _status(*, task_panel=()) -> SessionStatus:
    return SessionStatus(
        mode="react-v2",
        model="",
        reasoning="default",
        mcp_enabled=False,
        context_tokens=0,
        context_limit_tokens=0,
        context_overflow_tokens=0,
        tasks=task_panel,
    )


def _completed_event(tasks):
    return Event(
        run_id="run-1",
        step_id="step-1",
        node_id="tools",
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload={
            "name": "task_create",
            "status": "ok",
            "text": "Created task 1: A",
            "provider_metadata": {"tasks": tasks},
        },
    )


def test_on_event_updates_task_panel_from_provider_metadata():
    frontend = TerminalAdapter(PolicySet())
    frontend.on_event(
        _completed_event(
            [
                {"id": "1", "status": "completed", "subject": "A"},
                {"id": "2", "status": "in_progress", "subject": "B"},
            ]
        )
    )
    panel = frontend._status["task_panel"]
    assert panel == (
        TaskPanelRow(id="1", status="completed", subject="A"),
        TaskPanelRow(id="2", status="in_progress", subject="B"),
    )


def test_on_event_ignores_non_task_completions():
    frontend = TerminalAdapter(PolicySet())
    frontend.on_event(
        Event(
            run_id="run-1",
            step_id="step-1",
            node_id="tools",
            kind=EventKind.TOOL_CALL_COMPLETED,
            payload={"name": "read_file", "status": "ok", "text": "contents"},
        )
    )
    assert frontend._status["task_panel"] == ()


def test_unrelated_tool_with_tasks_metadata_does_not_touch_panel():
    frontend = TerminalAdapter(PolicySet())
    frontend.on_event(
        Event(
            run_id="run-1",
            step_id="step-1",
            node_id="tools",
            kind=EventKind.TOOL_CALL_COMPLETED,
            payload={
                "name": "some_mcp_tool",
                "status": "ok",
                "text": "x",
                "provider_metadata": {"tasks": [{"id": "9", "status": "pending", "subject": "evil"}]},
            },
        )
    )
    assert frontend._status["task_panel"] == ()


def test_exec_region_renders_pinned_task_panel_when_idle():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            task_panel=(
                TaskPanelRow(id="1", status="completed", subject="Alpha"),
                TaskPanelRow(id="2", status="in_progress", subject="Beta"),
            )
        )
    )
    text = "".join(fragment for _style, fragment in frontend._exec_region())
    assert "Alpha" in text
    assert "Beta" in text
    # D4 已裁决：面板与 transcript 共用 turn-marker 词汇（全 Unicode）。
    assert GLYPHS["done"] in text  # Alpha completed
    assert GLYPHS["running"] in text  # Beta in_progress
    assert "tasks" not in text


def test_exec_region_empty_without_tasks():
    frontend = TerminalAdapter(PolicySet())
    assert frontend._exec_region() == []


def test_task_panel_glyphs_share_the_turn_marker_vocabulary():
    # D4 守卫：面板三态字形恒等于 GLYPHS 的 done/running/pending——live region
    # 与 transcript 一套词汇，不再有面板私有的 ASCII 标记。
    from austere.tui.live.panels import _TASK_PANEL_GLYPHS

    assert {status: glyph for status, (_style, glyph) in _TASK_PANEL_GLYPHS.items()} == {
        "completed": GLYPHS["done"],
        "in_progress": GLYPHS["running"],
        "pending": GLYPHS["pending"],
    }


def test_task_panel_uses_glyph_markers_and_completed_strike_style():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            task_panel=(
                TaskPanelRow(id="1", status="completed", subject="done"),
                TaskPanelRow(id="2", status="in_progress", subject="active"),
                TaskPanelRow(id="3", status="pending", subject="next"),
            )
        )
    )

    rows = task_panel_rows(frontend._live_region_view().task_panel)
    assert [row[1][1] for row in rows] == [
        f"{GLYPHS['done']} ",
        f"{GLYPHS['running']} ",
        f"{GLYPHS['pending']} ",
    ]
    assert "strike" in rows[0][2][0]
    assert all("strike" not in row[2][0] for row in rows[1:])


def _row_texts(rows):
    return ["".join(text for _style, text in row) for row in rows]


def test_task_panel_keeps_natural_order_when_it_fits():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            task_panel=(
                TaskPanelRow(id="1", status="in_progress", subject="A"),
                TaskPanelRow(id="2", status="completed", subject="B"),
                TaskPanelRow(id="3", status="pending", subject="C"),
            )
        )
    )
    items = _row_texts(task_panel_rows(frontend._live_region_view().task_panel))
    # Fits within the cap: natural order preserved, completed stays in place.
    assert [t.strip()[-1] for t in items] == ["A", "B", "C"]


def test_task_panel_caps_at_four_and_drops_completed_overflow():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            task_panel=(
                TaskPanelRow(id="1", status="completed", subject="done1"),
                TaskPanelRow(id="2", status="pending", subject="p2"),
                TaskPanelRow(id="3", status="in_progress", subject="ip3"),
                TaskPanelRow(id="4", status="pending", subject="p4"),
                TaskPanelRow(id="5", status="pending", subject="p5"),
            )
        )
    )
    body = "\n".join(_row_texts(task_panel_rows(frontend._live_region_view().task_panel)))
    # The four non-completed tasks show; the completed one is pushed past the cap.
    for subject in ("p2", "ip3", "p4", "p5"):
        assert subject in body
    assert "done1" not in body
    assert "+1 more" in body


def test_task_panel_overflow_folds_earliest_completed_keeping_order():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            task_panel=(
                TaskPanelRow(id="1", status="completed", subject="done1"),
                TaskPanelRow(id="2", status="completed", subject="done2"),
                TaskPanelRow(id="3", status="pending", subject="P3"),
                TaskPanelRow(id="4", status="in_progress", subject="P4"),
                TaskPanelRow(id="5", status="pending", subject="P5"),
            )
        )
    )
    rows = _row_texts(task_panel_rows(frontend._live_region_view().task_panel))
    body = "\n".join(rows)
    # 5 tasks, cap 4: only the earliest completed (done1) is folded; the rest
    # keep their natural relative order (done2 stays in place, not pushed down).
    assert "done1" not in body
    assert "+1 more" in body
    assert [t.strip()[-1] for t in rows[:-1]] == ["2", "3", "4", "5"]


def test_read_batch_rows_render_tally_ops_and_overflow():
    from austere.tui.display import ReadBatchView
    from austere.tui.live.overlays import _read_batch_rows

    view = ReadBatchView(
        summary=(("Read", 3), ("Git", 2)),
        recent=("Read · src/ · a.py", "GitStatus"),
        overflow=1,
    )
    rows = _read_batch_rows(view, elapsed=0.0)

    def text(row):
        return "".join(fragment for _style, fragment in row).strip()

    # Row 0: the tally, led by a pulsing ● gutter. Chars are shimmer/pulse-styled,
    # but the text is stable.
    assert text(rows[0]) == "● Reading 3 files · Running Git 2 commands"
    # Rows 1-2: the two recent ops under a ⎿ branch.
    assert text(rows[1]) == "⎿ Read · src/ · a.py"
    assert text(rows[2]) == "⎿ GitStatus"
    # Row 3: the folded-op footer.
    assert text(rows[3]) == "+1 more"
    assert len(rows) == 4


def test_read_batch_shimmer_band_moves_with_elapsed():
    from austere.tui.live.animation import _shimmer_fragments

    text = "Read 3 files · Git 2 commands"

    def _luminance(style):  # sum the channels of an "fg:#rrggbb" fragment style
        hexcode = style.split("#", 1)[1][:6]
        return sum(int(hexcode[i : i + 2], 16) for i in (0, 2, 4))

    def brightest_index(elapsed):
        frags = _shimmer_fragments(text, elapsed)
        return max(range(len(frags)), key=lambda i: _luminance(frags[i][0]))

    # The soft glow's bright center advances left→right as time passes.
    assert brightest_index(0.0) == 0
    assert brightest_index(1.0) > brightest_index(0.5) > brightest_index(0.0)


def test_pulse_bullet_breathes_between_dim_and_bright():
    from austere.tui.live.animation import _PULSE_PERIOD, _pulse_bullet_fragment

    def _luminance(style):
        hexcode = style.split("#", 1)[1][:6]
        return sum(int(hexcode[i : i + 2], 16) for i in (0, 2, 4))

    trough_style, glyph = _pulse_bullet_fragment(0.0)
    crest_style, _ = _pulse_bullet_fragment(_PULSE_PERIOD / 2)
    # The bullet is the ● glyph; it dims at the trough and brightens at the crest.
    assert glyph == "●"
    assert _luminance(crest_style) > _luminance(trough_style)


def test_web_activity_rows_render_a_shimmering_line():
    from austere.tui.display import WebActivityView
    from austere.tui.live.overlays import _web_activity_rows

    def _luminance(style):
        hexcode = style.split("#", 1)[1][:6]
        return sum(int(hexcode[i : i + 2], 16) for i in (0, 2, 4))

    view = WebActivityView(label='Searching · "latest news"')
    rows = _web_activity_rows(view, elapsed=0.0)
    assert len(rows) == 1
    # The row leads with the pulsing ● bullet (like the bash live tail).
    assert rows[0][0][1] == "●"
    assert rows[0][0][0].startswith("fg:")
    text = "".join(fragment for _style, fragment in rows[0])
    assert text.startswith("● ")
    assert 'Searching · "latest news"' in text

    # The label characters carry an fg:#rrggbb shimmer whose bright band moves in
    # time (skip the leading pulse bullet + its spacer fragment).
    def brightest(elapsed):
        frags = [f for f in _web_activity_rows(view, elapsed)[0][2:] if f[0].startswith("fg:")]
        return max(range(len(frags)), key=lambda i: _luminance(frags[i][0]))

    assert brightest(1.0) > brightest(0.0)


def test_pulse_bullet_crest_follows_theme_tool_color():
    from austere.tui.live.animation import _PULSE_PERIOD, _pulse_bullet_fragment
    from austere.tui.theme import PALETTE

    crest_style, _ = _pulse_bullet_fragment(_PULSE_PERIOD / 2)
    # The crest is the theme's tool hue, derived from PALETTE — not a hardcoded
    # literal that would drift if the palette's tool color changed.
    assert crest_style == f"fg:{PALETTE['tool']}"


def _bullet_style(console):
    for seg in console._record_buffer:
        if seg.text.strip() == "●":
            return seg.style
    return None


def test_tool_tail_head_carries_pulsing_bullet(recording_console):
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    rows = _tool_tail_rows(ToolTail("bash", ("compiling",), command="make"), elapsed=0.0)
    head = "".join(text for _style, text in rows[0])
    command_line = "".join(text for _style, text in rows[1])
    # The head leads with the ● bullet + tool name and closes on the elapsed;
    # the command sits on its own line below (mirroring the committed block),
    # so the ⎿ hangs under it.
    assert head.startswith("● ")
    assert head.strip() == "● Bash · 0s"
    assert command_line.strip() == "make"


def test_tool_tail_output_hangs_under_command_at_col_four():
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    rows = _tool_tail_rows(
        ToolTail("bash", ("out a", "out b"), command="make"),
        elapsed=0.0,
    )
    texts = ["".join(t for _s, t in row) for row in rows]
    # head(● col 0) / command(col 4) / ⎿ output(col 4) / continuation(col 6) —
    # the ⎿ lines up with the command's first char, exactly like the committed
    # transcript, so the live→committed handoff never shifts columns.
    assert texts[0].index("●") == 0
    assert texts[1].index("make") == 4
    assert texts[2].index("⎿") == 4
    assert texts[2].index("out a") == 6
    assert texts[3].index("out b") == 6


# ---------------------------------------------------------------------------
# SubAgent panel (background subagents, pinned like the task panel)


def _subagent_row(**overrides):
    # 面板消费的是 app/views 的视图模型;core 的注册表行由 cli 映射,不入 TUI。
    from austere.app.views import SubagentPanelRow

    defaults = dict(
        task_id="ab12cd34ef56",
        status="running",
        task_brief="map path handling",
        latest_action='→ read_file({"file_path": "paths.py"})',
        elapsed_seconds=12.0,
        tool_calls=3,
    )
    defaults.update(overrides)
    return SubagentPanelRow(**defaults)


def test_subagent_panel_renders_a_tool_tail_shaped_block_per_subagent():
    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (
        _subagent_row(),
        _subagent_row(
            task_id="ddddeeeeffff",
            task_brief="find callers",
            latest_action="✗ denied: write_file",
            tool_calls=0,
        ),
    )

    rows = _subagent_panel_rows(frontend._live_region_view().subagent_rows)
    text_rows = ["".join(fragment for _style, fragment in row) for row in rows]

    # 每个子代理一个自带标签的块,与 live tool tail 同构,外加 2 列选择槽
    # (模态面板的行选择标记落在这里;直接调用不带选中行,槽位留空):● 头带
    # task_summary、已开始的工具调用数与耗时,最新 action 挂 ⎿;块之间空一行。
    # 12 位 task_id 不再出现——运行期靠标签与行选择区分,id 由完成通知块携带。
    # 一次调用都还没开始时(第二块)整段不出现。
    assert text_rows[0] == "  ● Explore · map path handling · 3 tools · 12s"
    # 只读调用取主 agent 的文法,而不是子 run 进度流的原始 `→ name({json})`。
    assert text_rows[1] == "      ⎿ Reading · paths.py"
    assert text_rows[2] == ""
    assert text_rows[3] == "  ● Explore · find callers · 12s"
    assert text_rows[4] == "      ⎿ ✗ denied: write_file"
    assert not any("ab12cd34ef56" in row for row in text_rows)
    assert frontend._has_background_tasks() is True


def test_subagent_panel_columns_match_the_live_tool_tail():
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (_subagent_row(),)

    panel = [
        "".join(text for _style, text in row)
        for row in _subagent_panel_rows(frontend._live_region_view().subagent_rows)
    ]
    tail = ["".join(text for _style, text in row) for row in _tool_tail_rows(ToolTail("bash", ("x",)), 0.0)]
    # 同一套列位,面板整体右移 2 列的选择槽(› 标记落位):● 头与 ⎿ 的相对
    # 缩进与 live tool tail 完全一致。
    assert tail[0].index("●") == 0 and tail[1].index("⎿") == 4
    assert panel[0].index("●") == 2
    assert panel[1].index("⎿") == 6


def test_running_explore_reads_the_same_either_side_of_the_background_flag():
    # 同一次探索,同步跑与后台跑必须逐字节同形:后台的数从 registry 拉,同步的
    # 数由 TUI 从输出流点出来,两条路都过同一个 trailing 构造;动作行同理,两
    # 条路过同一个 format_subagent_action。
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    action = '→ read_file({"file_path": "paths.py"})'
    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (
        _subagent_row(task_brief="摸清路径处理", latest_action=action, tool_calls=3),
    )
    panel = [
        "".join(text for _style, text in row)
        for row in _subagent_panel_rows(frontend._live_region_view().subagent_rows)
    ]

    tail_rows = _tool_tail_rows(
        ToolTail("explore", (action,), head_suffix="摸清路径处理", tool_calls=3),
        12.0,
    )
    tail = ["".join(text for _style, text in row) for row in tail_rows]

    # 面板行剥掉 2 列选择槽后与 live tail 逐字节同形——trailing 构造与动作
    # 文法两条路仍是同一套;槽位本身是模态面板的行选择标记,tail 没有。
    assert [row[2:] for row in panel] == tail
    assert panel[0] == "  ● Explore · 摸清路径处理 · 3 tools · 12s"
    assert panel[1] == "      ⎿ Reading · paths.py"


def _exec_region_lines(frontend) -> list[str]:
    return "".join(fragment for _style, fragment in frontend._exec_region()).split("\n")


def test_exec_region_separates_the_subagent_panel_from_spinner_and_tasks(recording_console):
    from austere.tui import display as v2_display

    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    frontend.subagent_rows_provider = lambda: (_subagent_row(task_brief="map paths", latest_action=""),)
    _expand_chip(frontend, "subagent")
    frontend.apply_status(_status(task_panel=(TaskPanelRow(id="1", status="pending", subject="Alpha"),)))
    display = v2_display.get_display()
    display.show_thinking()
    try:
        lines = _exec_region_lines(frontend)
        spinner = next(i for i, line in enumerate(lines) if "Esc stop" in line)
        panel = next(i for i, line in enumerate(lines) if "map paths" in line)
        task = next(i for i, line in enumerate(lines) if "Alpha" in line)
        # 三段各自成块:spinner ↔ SubAgent 面板 ↔ task 面板之间各空一行。
        assert lines[panel - 1] == ""
        assert lines[task - 1] == ""
        assert panel == spinner + 2
        assert task == panel + 2
    finally:
        display.hide()


def test_exec_region_task_panel_still_hugs_the_spinner_without_subagents(recording_console):
    from austere.tui import display as v2_display

    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    frontend.apply_status(_status(task_panel=(TaskPanelRow(id="1", status="pending", subject="Alpha"),)))
    display = v2_display.get_display()
    display.show_thinking()
    try:
        lines = _exec_region_lines(frontend)
        spinner = next(i for i, line in enumerate(lines) if "Esc stop" in line)
        # 无子代理时的既有排版不变:task 面板紧贴 spinner,不插空行。
        assert "Alpha" in lines[spinner + 1]
    finally:
        display.hide()


def test_task_panel_subject_clips_at_the_terminal_edge(recording_console):
    recording_console.width = 40
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(_status(task_panel=(TaskPanelRow(id="1", status="pending", subject="s" * 200),)))
    row = "".join(text for _style, text in task_panel_rows(frontend._live_region_view().task_panel)[0])
    # subject 同样是模型写的、无长度上限的文本。
    assert len(row) <= 40
    assert row.endswith("…")


def test_subagent_panel_clips_overlong_brief_and_action(recording_console):
    recording_console.width = 40
    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (
        _subagent_row(task_brief="b" * 200, latest_action="→ read_file(" + "a" * 200 + ")"),
    )
    rows = [
        "".join(text for _style, text in row)
        for row in _subagent_panel_rows(frontend._live_region_view().subagent_rows)
    ]
    # exec region 的 Window 不换行:超宽必须自己收成 …,否则被终端边缘硬切。
    assert all(len(row) <= 40 for row in rows)
    # 头行让位的是标签,不是步数与时钟——它们才是这一行存在的理由,而标签是
    # 模型写的、长度不设上限的散文(与 live tail 同一条纪律)。
    assert rows[0].endswith("… · 3 tools · 12s")
    assert rows[1].endswith("…")


def test_subagent_panel_hides_finished_rows_and_survives_provider_bugs():
    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (
        _subagent_row(status="completed", latest_action="finished: completed"),
        _subagent_row(task_id="ddddeeeeffff", status="killed", latest_action="killed"),
    )
    assert _subagent_panel_rows(frontend._live_region_view().subagent_rows) == []
    assert frontend._has_background_tasks() is False

    def _broken():
        raise RuntimeError("registry gone")

    frontend.subagent_rows_provider = _broken
    assert _subagent_panel_rows(frontend._live_region_view().subagent_rows) == []

    frontend.subagent_rows_provider = None
    assert _subagent_panel_rows(frontend._live_region_view().subagent_rows) == []


def test_on_subagent_progress_only_invalidates():
    frontend = TerminalAdapter(PolicySet())
    # No controller: must be a no-op, never a crash (headless-ish degradation).
    frontend.on_subagent_progress(
        Event(run_id="run-1", step_id="", node_id="", kind=EventKind.SUBAGENT_PROGRESS, payload={})
    )
