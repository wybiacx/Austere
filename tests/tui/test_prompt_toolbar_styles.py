from __future__ import annotations

from os import terminal_size
from types import SimpleNamespace

import pytest
from prompt_toolkit.utils import get_cwidth

from austere.app.session import SessionStatus
from austere.app.views import ContextStatusView, ShellTaskRow, SubagentPanelRow
from austere.core.tools.flow.policy import ApprovalMode, PolicySet, approval_mode_label
from austere.tui.adapter import TerminalAdapter
from austere.tui.controls import PROMPT_STYLE
from austere.tui.controls.style import _CONTROL_FOCUS
from austere.tui.live.status import _context_status_fragments
from austere.tui.theme import PALETTE, THEME_STYLES
from tests.helpers.tui_input_app import _expand_chip


def _status(**kwargs) -> SessionStatus:
    values = {
        "mode": "react-v2",
        "model": "",
        "reasoning": "default",
        "mcp_enabled": False,
        "context_tokens": 0,
        "context_limit_tokens": 0,
        "context_overflow_tokens": 0,
        "tasks": (),
    }
    values.update(kwargs)
    return SessionStatus(**values)


def _style_rules() -> dict[str, str]:
    return dict(PROMPT_STYLE.style_rules)


def test_select_prompt_menu_styles_use_default_background():
    rules = _style_rules()

    for name in ("menu", "menu.title", "menu.selected", "menu.item", "menu.marker", "menu.hint", "selected"):
        style = rules[name]
        assert "bg:default" in style
        assert "noreverse" in style


def test_select_prompt_menu_matches_wizard_gray_white_scheme():
    rules = _style_rules()

    # Select menus share the ask_user_question wizard's gray/white scheme — no
    # accent orange. Title / selected / cursor read white; items / hint gray.
    for name in ("menu.title", "menu.selected", "menu.marker"):
        assert PALETTE["control_bright"] in rules[name]
        assert PALETTE["accent"] not in rules[name]
    for name in ("menu.item", "menu.hint", "menu.description"):
        assert PALETTE["muted"] in rules[name]
        assert PALETTE["accent"] not in rules[name]
        assert "bold" not in rules[name]


def test_bottom_toolbar_uses_no_accent():
    rules = _style_rules()

    # The persistent status row is white values on a dim gray skeleton — no
    # accent orange, and the separators/labels recede to `subtle` (rule color).
    for name in ("toolbar.key", "toolbar.sep"):
        assert PALETTE["accent"] not in rules[name]
        assert PALETTE["subtle"] in rules[name]
    assert PALETTE["accent"] not in rules["toolbar.value"]
    assert PALETTE["control_bright"] in rules["toolbar.value"]
    assert PALETTE["control_bright"] in rules["toolbar.hint"]


def test_bottom_toolbar_shows_model_and_reasoning_without_standing_labels():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(_status(model="deepseek-v4-pro", reasoning="high"))

    fragments = frontend._bottom_toolbar()
    text = "".join(fragment for _style, fragment in fragments)

    # Model / approval carry no "model "/"approval " label word anymore.
    assert "model " not in text
    assert "approval " not in text
    assert "mode react-v2" not in text
    assert "provider" not in text
    assert "deepseek-v4-pro · high" in text
    assert "manual" in text
    assert "thinking" not in text
    assert "trust" not in text
    assert "shift+tab approval" not in text
    assert "shift+tab" not in text
    assert "ctrl+l" not in text


@pytest.mark.parametrize(
    ("mode", "style"),
    [
        (ApprovalMode.MANUAL, "class:toolbar.mode.manual"),
        (ApprovalMode.AUTO_EDITS, "class:toolbar.mode.auto_edits"),
        (ApprovalMode.AUTO, "class:toolbar.mode.full_auto"),
    ],
)
def test_background_panel_keeps_full_status(mode, style, monkeypatch):
    monkeypatch.setattr("austere.tui.live.status.shutil.get_terminal_size", lambda fallback: terminal_size((120, 24)))
    frontend = TerminalAdapter(PolicySet(approval_mode=mode))
    frontend.apply_status(
        _status(
            model="deepseek-v4-pro", reasoning="high", context_tokens=500, context_limit_tokens=1000, plan_active=True
        )
    )
    frontend.shell_rows_provider = lambda: (ShellTaskRow("s1", "npm run dev", 1.0),)
    frontend.subagent_rows_provider = lambda: (SubagentPanelRow("t1", "running", "brief", "thinking", 1.0),)
    _expand_chip(frontend, "shell")
    normal = frontend._bottom_toolbar()
    text = "".join(fragment for _style, fragment in normal)
    for segment in ("deepseek-v4-pro", "high", "plan", "1 shell", "1 subagent", "x kill", "50%"):
        assert segment in text

    assert normal[:2] == [("", "  "), (style, approval_mode_label(mode))]


def test_input_arrow_white_history_arrow_dim():
    # Live input arrow (prompt_toolkit) is white — not accent orange. The
    # bare `prompt` key belongs to this sheet alone: prompt_toolkit wraps the
    # whole PromptSession message in class:prompt implicitly.
    rules = _style_rules()
    assert PALETTE["control_bright"] in rules["prompt"]
    assert PALETTE["accent"] not in rules["prompt"]
    # The echoed/replayed user-message arrow (Rich) recedes to dim gray under
    # its own name — the Rich theme no longer overrides `prompt`.
    assert "prompt" not in THEME_STYLES
    history_arrow = THEME_STYLES["user_message.prompt"]
    assert PALETTE["subtle"] in history_arrow
    assert PALETTE["accent"] not in history_arrow


def test_style_sheets_share_no_conflicting_key_names():
    # 不变量 2：两套样式表出现的同名 key 必须指向同一语义。允许的交集是
    # 白名单，且交集 key 双侧必须派生自同一个 PALETTE token。
    rules = _style_rules()
    shared = set(rules) & set(THEME_STYLES)
    assert shared <= {"muted", "rule"}, shared
    same_token = {"muted": PALETTE["muted"], "rule": PALETTE["subtle"]}
    for name in shared:
        assert same_token[name] in rules[name]
        assert same_token[name] in THEME_STYLES[name]


def test_tool_text_and_normal_rules_are_neutral_without_changing_status_colors():
    from rich.style import Style

    for name in ("label.tool", "tool.name", "approval.head"):
        style = Style.parse(THEME_STYLES[name])
        assert style.color.name == PALETTE["tool_text"]
        assert style.color.name not in {PALETTE["tool"], PALETTE["accent"]}
        assert bool(style.bold) == (name == "approval.head")
    assert THEME_STYLES["left_rule.tool"] == PALETTE["subtle"]
    for name in ("tool", "success", "warning", "danger"):
        assert THEME_STYLES[name] == PALETTE[name]
    assert THEME_STYLES["left_rule.warning"] == PALETTE["warning"]
    assert THEME_STYLES["left_rule.danger"] == PALETTE["danger"]


def test_live_region_running_marker_is_tool_blue_and_spinner_stays_dim():
    rules = _style_rules()
    # 「进行中」的语义色是 tool 蓝——任务面板 ◐ 与面板 ● 脉冲同色；
    # spinner 字形是非语义锚点，保持 subtle 灰（扫光文字才是进行中信号）。
    assert PALETTE["tool"] in rules["toolbar.running"]
    assert PALETTE["accent"] not in rules["toolbar.running"]
    assert PALETTE["subtle"] in rules["toolbar.spinner"]
    # 旧名清零；后台面板的选中光标有自己的 key，钉「派生自共享 focus
    # 常量」而非与 menu.marker 恒等——面板不是菜单，两者后续可独立取色。
    assert "toolbar.spinner.dim" not in rules
    assert "toolbar.canceled" not in rules
    assert rules["toolbar.cursor"] == _CONTROL_FOCUS


def test_diff_gap_marker_is_muted_not_warning():
    # diff 的 ⋮ 是跳段/省略标记，与省略脚注同族灰；旧名 diff.hunk 清零。
    assert "diff.hunk" not in THEME_STYLES
    assert THEME_STYLES["diff.gap"] == PALETTE["muted"]


def test_palette_has_no_ansi_named_colors():
    # D17 之后全色板单一 truecolor 词汇，ANSI 具名色清零。
    assert not [k for k, v in PALETTE.items() if str(v).startswith("ansi")]


def test_bottom_toolbar_leads_with_color_coded_mode_and_dims_model():
    modes = {
        ApprovalMode.MANUAL: "class:toolbar.mode.manual",
        ApprovalMode.AUTO_EDITS: "class:toolbar.mode.auto_edits",
        ApprovalMode.AUTO: "class:toolbar.mode.full_auto",
    }
    for mode, style in modes.items():
        frontend = TerminalAdapter(PolicySet(approval_mode=mode))
        frontend.apply_status(_status(model="deepseek-v4-pro", reasoning="max"))
        fragments = frontend._bottom_toolbar()

        # 2-col inset, then the mode leads in its own color.
        assert fragments[0] == ("", "  ")
        assert fragments[1] == (style, approval_mode_label(mode))
        # Model + reasoning trail in a dim gray, after the mode.
        text = "".join(fragment for _s, fragment in fragments)
        assert text.index(approval_mode_label(mode)) < text.index("deepseek-v4-pro")
        assert [s for s, t in fragments if t in ("deepseek-v4-pro", "max")] == [
            "class:toolbar.model",
            "class:toolbar.model",
        ]

    # Every mode is a distinct color; and no mode uses accent orange or
    # warning yellow on this row.
    rules = _style_rules()
    resolved = [rules[style.removeprefix("class:")] for style in modes.values()]
    assert len(set(resolved)) == len(resolved)
    for style in modes.values():
        rule = rules[style.removeprefix("class:")]
        assert PALETTE["accent"] not in rule
        assert PALETTE["warning"] not in rule


def _fragment_width(fragments) -> int:
    return sum(get_cwidth(fragment) for _style, fragment in fragments)


def test_bottom_toolbar_shows_context_usage_on_the_right(monkeypatch):
    monkeypatch.setattr("austere.tui.live.status.shutil.get_terminal_size", lambda fallback: terminal_size((100, 24)))
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            model="deepseek-v4-pro",
            reasoning="max",
            context_tokens=8177,
            context_limit_tokens=800000,
        )
    )

    fragments = frontend._bottom_toolbar()
    text = "".join(fragment for _style, fragment in fragments)

    # A bare gauge — no standing "ctx" label, no raw token counts.
    assert "━───────── 1%" in text
    assert "ctx" not in text
    assert "8.2k" not in text
    assert fragments[-3:] == [
        ("class:toolbar.ctx.calm", "━"),
        ("class:toolbar.ctx.empty", "─────────"),
        ("class:toolbar.ctx.calm", " 1%"),
    ]
    assert fragments[-4][1].startswith("  ")
    assert get_cwidth(text) == 98  # 100 columns less the 2-column right inset


def test_context_gauge_keeps_a_constant_width_across_zero_percent():
    # The block is right-aligned, so a width change at 0%→1% would make the
    # whole indicator jump sideways. Drawing the empty track at 0% prevents it.
    assert _fragment_width(_context_status_fragments(0, 800000)) == _fragment_width(
        _context_status_fragments(8177, 800000)
    )


def test_context_gauge_never_reads_full_below_one_hundred_percent():
    # 99.4% must not render a full track — "nearly there" and "there" are
    # different states, and the gauge is the only thing showing which.
    fragments = _context_status_fragments(179_000, 180_000)
    assert fragments[0] == ("class:toolbar.ctx.warn", "━" * 9)
    assert fragments[1] == ("class:toolbar.ctx.empty", "─")
    assert fragments[2] == ("class:toolbar.ctx.warn", " 99%")


def test_context_gauge_percentage_never_contradicts_a_lit_cell():
    # 500/180_000 rounds to 0% but lights a cell; the reading rounds away from
    # zero so the bar and the number always agree.
    fragments = _context_status_fragments(500, 180_000)
    assert fragments[0] == ("class:toolbar.ctx.calm", "━")
    assert fragments[2] == ("class:toolbar.ctx.calm", " 1%")


def test_context_gauge_percentage_holds_below_one_hundred_until_the_track_fills():
    # round() carries 99.5% up to 100% while the track still holds a cell back.
    # Beyond the self-contradiction, "100%" is the only reading that says
    # compaction has fired — an amber 100% that has not compacted would make
    # the red one indistinguishable from it.
    fragments = _context_status_fragments(995, 1000)
    assert fragments[0] == ("class:toolbar.ctx.warn", "━" * 9)
    assert fragments[1] == ("class:toolbar.ctx.empty", "─")
    assert fragments[2] == ("class:toolbar.ctx.warn", " 99%")

    # 100% appears only once the track is genuinely full, and it is red.
    assert _context_status_fragments(1000, 1000) == [
        ("class:toolbar.ctx.danger", "━" * 10),
        ("class:toolbar.ctx.empty", ""),
        ("class:toolbar.ctx.danger", " 100%"),
    ]


def test_context_gauge_reading_and_track_agree_across_the_whole_range():
    # The invariant behind both clamps: a full track iff a >=100% reading, and
    # a lit cell iff a nonzero reading. Sweep rather than spot-check — the two
    # ends were fixed a commit apart precisely because spot-checks miss mirrors.
    for used in range(0, 1201):
        filled, empty, reading = _context_status_fragments(used, 1000)
        pct = int(reading[1].strip().rstrip("%"))
        full_track = not empty[1]
        assert full_track == (pct >= 100), f"{used}/1000 -> {len(filled[1])} cells but {pct}%"
        assert bool(filled[1]) == (pct > 0), f"{used}/1000 -> {len(filled[1])} cells but {pct}%"


def test_context_status_fragments_go_full_danger_on_overflow_without_a_bang():
    # A full red track next to a red 101% needs no extra "!" shouting at it.
    assert _context_status_fragments(810000, 800000, 10000) == [
        ("class:toolbar.ctx.danger", "━━━━━━━━━━"),
        ("class:toolbar.ctx.empty", ""),
        ("class:toolbar.ctx.danger", " 101%"),
    ]


def test_context_status_levels_escalate_at_seventy_five_and_one_hundred():
    def level(used: int) -> str:
        return _context_status_fragments(used, 1000)[0][0].removeprefix("class:toolbar.ctx.")

    assert level(0) == "calm"
    assert level(740) == "calm"
    assert level(750) == "warn"
    assert level(999) == "warn"
    assert level(1000) == "danger"
    assert level(1200) == "danger"


def test_context_status_levels_are_three_distinct_colors_and_avoid_the_mode_green():
    rules = _style_rules()
    levels = [rules[f"toolbar.ctx.{name}"] for name in ("calm", "warn", "danger")]

    # They used to be four names over three colors (mid and high both amber).
    assert len(set(levels)) == 3
    # And `low` used to be the same green as the `manual` approval chip on the
    # same row — two unrelated meanings sharing one hue. Keep the vocabularies
    # apart: green/teal/red is the mode you toggle, gray/amber/red is the
    # budget that drifts.
    assert PALETTE["success"] not in rules["toolbar.ctx.calm"]
    assert PALETTE["success"] in rules["toolbar.mode.manual"]


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [True, False])
async def test_toolbar_updates_on_compact_completion_without_another_node(tmp_path, monkeypatch, manual):
    from austere.app.runners import run_manual_compact_v2, run_react_v2
    from austere.app.session import AgentSession
    from austere.core.runtime.event import EventKind
    from austere.core.runtime.step import Step, StepOutput, Usage
    from tests.helpers.llm_messages import llm_from_dict
    from tests.helpers.repl_commands import CompactOnlyLLM, _install_compact_llm, _runtime

    monkeypatch.setattr("austere.tui.live.status.shutil.get_terminal_size", lambda fallback: terminal_size((120, 24)))
    runtime = _runtime(tmp_path)
    _install_compact_llm(runtime, CompactOnlyLLM("short summary"))
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "long history " * 4000}))
    _, builder = runtime.build_context_builders()
    before = await builder.build(runtime.history, node_id="gate")
    runtime.run.state.steps.append(Step("old", "gate", before, StepOutput(), Usage()))
    frontend = TerminalAdapter(PolicySet())
    frontend.bind_session(AgentSession(runtime))
    before_text = "".join(text for _, text in frontend._bottom_toolbar())
    rendered = []

    def on_event(event):
        if event.node_id == "compact" and event.kind is EventKind.NODE_COMPLETED:
            expected = builder.build_window(runtime.history, node_id="compact")
            expected_text = "".join(text for _, text in _context_status_fragments(expected.estimated_tokens, 160_000))
            text = "".join(text for _, text in frontend._bottom_toolbar())
            assert expected_text in text
            assert text != before_text
            assert runtime.run.state.steps[-1].node_id == "compact"
            rendered.append(text)

    if manual:
        await run_manual_compact_v2(runtime, on_event=on_event)
    else:
        runtime.force_compact = True
        await run_react_v2(runtime, "continue", on_event=on_event)
    assert len(rendered) == 1


def test_bottom_toolbar_reads_context_live_from_the_bound_session(monkeypatch):
    # The snapshot only refreshes at turn boundaries; the gauge has to track
    # the session mid-turn, so a live read must win over a stale apply_status.
    monkeypatch.setattr("austere.tui.live.status.shutil.get_terminal_size", lambda fallback: terminal_size((100, 24)))
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(_status(context_tokens=0, context_limit_tokens=1000))
    frontend.session = SimpleNamespace(
        context_status=lambda: ContextStatusView(
            context_tokens=800,
            compact_at_tokens=1000,
            context_overflow_tokens=0,
        ),
        plan_mode_active=lambda: False,
        approval_mode_label=lambda: "manual",
    )

    text = "".join(fragment for _style, fragment in frontend._bottom_toolbar())

    assert "━━━━━━━━── 80%" in text


def test_bottom_toolbar_falls_back_to_the_snapshot_when_the_session_query_fails(monkeypatch):
    monkeypatch.setattr("austere.tui.live.status.shutil.get_terminal_size", lambda fallback: terminal_size((100, 24)))

    def _boom():
        raise RuntimeError("no run yet")

    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(_status(context_tokens=500, context_limit_tokens=1000))
    frontend.session = SimpleNamespace(
        context_status=_boom,
        plan_mode_active=lambda: False,
        approval_mode_label=lambda: "manual",
    )

    text = "".join(fragment for _style, fragment in frontend._bottom_toolbar())

    assert "━━━━━───── 50%" in text


def test_bottom_toolbar_degrades_the_gauge_before_it_would_be_clipped(monkeypatch):
    # The status row is a height=1 window with wrap_lines=False, so an overlong
    # row is CLIPPED — a gauge that does not fit would lose its percentage and
    # become a bar with no scale. Degrade gauge → percentage → nothing instead.
    status = _status(
        model="a-very-long-model-identifier-v4",
        reasoning="max",
        context_tokens=500,
        context_limit_tokens=1000,
    )

    def row_at(columns: int):
        monkeypatch.setattr(
            "austere.tui.live.status.shutil.get_terminal_size", lambda fallback: terminal_size((columns, 24))
        )
        frontend = TerminalAdapter(PolicySet())
        frontend.apply_status(status)
        return frontend._bottom_toolbar()

    wide = row_at(100)
    assert "━" in "".join(fragment for _style, fragment in wide)
    assert _fragment_width(wide) <= 100 - 2

    # Tier 2: the track no longer fits, so it goes and the reading stays.
    narrow = row_at(60)
    narrow_text = "".join(fragment for _style, fragment in narrow)
    assert "━" not in narrow_text and "50%" in narrow_text
    assert _fragment_width(narrow) <= 60 - 2

    # Tier 3: not even the reading fits, so the indicator drops out entirely.
    # The row can still exceed the terminal here — the left block alone is
    # wider than 48 columns. Truncating the model name is a separate concern;
    # what this asserts is that the ctx indicator stops making it worse.
    tiny = row_at(48)
    tiny_text = "".join(fragment for _style, fragment in tiny)
    assert "━" not in tiny_text and "50%" not in tiny_text
    assert _fragment_width(tiny) == _fragment_width(tiny[:6])  # nothing appended
