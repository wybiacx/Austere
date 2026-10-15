"""live 族 — prompt_toolkit 渲染面：exec region、状态栏、面板、菜单、向导。

fragments 场景返回 `(style, text)` fragment 列表（或行列表），grid 场景返回
写屏光栅化后的字符行。动画帧由「冻结时钟 − 期望 elapsed」反推 `_turn_started`
选定，shimmer/pulse 的每字符 hex 因此逐字节确定。
"""

from __future__ import annotations

from prompt_toolkit.input import DummyInput
from prompt_toolkit.keys import Keys

from austere.app.views import ShellTaskRow, SubagentPanelRow, TaskPanelRow
from austere.core.tools.flow.policy import ApprovalMode, PolicySet
from austere.tui.adapter import TerminalAdapter
from austere.tui.approval import _menu_row
from austere.tui.controls import build_question_wizard_app, build_select_app
from austere.tui.display import ReadBatchView, WebActivityView, get_display
from tests.helpers.tui_input_app import _ChipNavController, _expand_chip
from tests.helpers.tui_snapshot.harness import FIXED_MONOTONIC, SizedDummyOutput, render_app_grid
from tests.helpers.tui_snapshot.registry import scenario

_SHELL_ROWS = (
    ShellTaskRow(task_id="b8bb766dc4b2", command="uv run pytest -q", elapsed_seconds=12.0, explanation="后台跑测试"),
    ShellTaskRow(task_id="1f2e3d4c5b6a", command="npm run dev", elapsed_seconds=3.3),
)
_SUBAGENT_ROWS = (
    SubagentPanelRow(
        task_id="c4e116659635",
        status="running",
        task_brief="查 foo() 调用点",
        latest_action='→ read_file({"file_path": "src/api/handler.py"})',
        elapsed_seconds=41.0,
        tool_calls=7,
    ),
    SubagentPanelRow(
        task_id="d5f227760746",
        status="running",
        task_brief="梳理配置来源",
        latest_action="",
        elapsed_seconds=5.0,
    ),
)


def _frontend(elapsed: float = 0.0, *, turn_active: bool = True) -> TerminalAdapter:
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = turn_active
    frontend._turn_started = FIXED_MONOTONIC - elapsed
    return frontend


@scenario("exec-thinking-frame0", "live", kind="fragments")
def _exec_thinking_frame0():
    get_display().show_thinking()
    return _frontend(0.0)._exec_region()


@scenario("exec-thinking-frame055", "live", kind="fragments")
def _exec_thinking_frame055():
    get_display().show_thinking()
    return _frontend(0.55)._exec_region()


@scenario("exec-streaming-status", "live", kind="fragments")
def _exec_streaming_status():
    get_display().feed_markdown("正在写第一段……")
    return _frontend(2.0)._exec_region()


@scenario("exec-tool-tail-bash", "live", kind="fragments")
def _exec_tool_tail_bash():
    get_display().show_tool_output_lines(
        "bash",
        ["collected 42 items", "warning: slow test", "42 passed in 3.21s"],
        command="uv run pytest -q",
        head_suffix="确认没回归",
    )
    return _frontend(12.0)._exec_region()


@scenario("exec-subagent-tail", "live", kind="fragments")
def _exec_subagent_tail():
    get_display().show_tool_output_lines(
        "explore",
        [
            '→ read_file({"file_path": "src/api/handler.py"})',
            '→ grep({"pattern": "foo", "path": "src"})',
        ],
        command="查 foo() 调用点",
        head_suffix="查 foo() 调用点",
        tool_calls=2,
    )
    return _frontend(8.0)._exec_region()


@scenario("exec-read-batch-overlay", "live", kind="fragments")
def _exec_read_batch_overlay():
    get_display().show_read_batch(
        ReadBatchView(
            summary=(("Read", 4), ("Search", 1), ("GitLog", 1)),
            recent=("Reading · src/ · main.py", "Searching · src/ · TODO"),
            overflow=4,
        )
    )
    return _frontend(3.3)._exec_region()


@scenario("exec-web-activity", "live", kind="fragments")
def _exec_web_activity():
    get_display().show_web_activity(WebActivityView(label='Searching · "rust async runtime"'))
    return _frontend(1.0)._exec_region()


def _panel_fragments(frontend, width: int = 96):
    """The open group's rows, joined like a region, for style-level review.
    The frame around them is covered by the `fullscreen/background-*` grids."""
    view = frontend._background_panel()
    rows = [row for block in view.blocks(width) for row in block.rows]
    return [fragment for index, row in enumerate(rows) for fragment in ([("", "\n")] if index else []) + row]


@scenario("chip-shell-panel", "live", kind="fragments")
def _chip_shell_panel():
    frontend = _frontend(turn_active=False)
    frontend.shell_rows_provider = lambda: _SHELL_ROWS
    _expand_chip(frontend, "shell", selected=0, confirm="b8bb766dc4b2")
    return _panel_fragments(frontend)


@scenario("chip-subagent-panel", "live", kind="fragments")
def _chip_subagent_panel():
    frontend = _frontend(turn_active=False)
    frontend.subagent_rows_provider = lambda: _SUBAGENT_ROWS
    _expand_chip(frontend, "subagent", selected=1)
    return _panel_fragments(frontend)


@scenario("task-panel-rows", "live", kind="fragments")
def _task_panel_rows():
    frontend = _frontend(turn_active=False)
    frontend._status["task_panel"] = (
        TaskPanelRow(id="1", status="completed", subject="采集执行基线"),
        TaskPanelRow(id="2", status="completed", subject="通读源码"),
        TaskPanelRow(id="3", status="in_progress", subject="编写场景集，标题很长时按可用宽度裁剪并以省略号收尾"),
        TaskPanelRow(id="4", status="pending", subject="meta-test"),
        TaskPanelRow(id="5", status="pending", subject="更新台账"),
    )
    return frontend._exec_region()


@scenario("toolbar-manual-calm", "live", kind="fragments")
def _toolbar_manual_calm():
    frontend = _frontend(turn_active=False)
    frontend._status.update({"model": "deepseek-chat", "context_tokens": 12000, "context_limit_tokens": 96000})
    return frontend._bottom_toolbar()


@scenario("toolbar-auto-edits-warn", "live", kind="fragments")
def _toolbar_auto_edits_warn():
    policy = PolicySet(approval_mode=ApprovalMode.AUTO_EDITS)
    frontend = TerminalAdapter(policy)
    frontend._status.update({"model": "deepseek-chat", "context_tokens": 80000, "context_limit_tokens": 96000})
    return frontend._bottom_toolbar()


@scenario("toolbar-auto-plan-danger", "live", kind="fragments")
def _toolbar_auto_plan_danger():
    policy = PolicySet(approval_mode=ApprovalMode.AUTO)
    frontend = TerminalAdapter(policy)
    frontend._status.update(
        {
            "model": "deepseek-chat",
            "plan_active": True,
            "context_tokens": 99000,
            "context_limit_tokens": 96000,
            "context_overflow_tokens": 3000,
        }
    )
    return frontend._bottom_toolbar()


@scenario("toolbar-chips-panel-hint", "live", kind="fragments")
def _toolbar_chips_panel_hint():
    frontend = _frontend(turn_active=False)
    frontend._status.update({"model": "deepseek-chat", "context_tokens": 12000, "context_limit_tokens": 96000})
    frontend.shell_rows_provider = lambda: _SHELL_ROWS
    frontend.subagent_rows_provider = lambda: _SUBAGENT_ROWS[:1]
    # A focused chip says what Enter does; an open panel's legend is on its
    # own frame now (D48), not on this row.
    frontend._controller = _ChipNavController(focused="shell")
    return frontend._bottom_toolbar()


@scenario("select-menu-approval", "live", kind="fragments")
def _select_menu_approval():
    app = build_select_app(
        "select an action",
        [("approve", _menu_row("approve")), ("cancel_to_human", _menu_row("cancel"))],
        default_index=1,
        input=DummyInput(),
        output=SizedDummyOutput(100),
    )
    return app.layout.container.content.text()


@scenario("select-menu-paged", "live", kind="fragments")
def _select_menu_paged():
    choices = [(f"run_{index}", f"run_{index:02d} · paused · 2023-11-14 22:13") for index in range(12)]
    app = build_select_app(
        "select run to load/resume",
        choices,
        default_index=0,
        page_size=5,
        input=DummyInput(),
        output=SizedDummyOutput(100),
    )
    return app.layout.container.content.text()


_WIZARD_SINGLE = [
    {
        "title": "部署到哪个环境？",
        "why": "staging 会先跑冒烟测试，prod 直接面向用户。",
        "multiple": False,
        "options": [("staging", "staging · 先冒烟"), ("prod", "prod · 直接上")],
    }
]
_WIZARD_WRAPPED = [
    {
        "title": "核心模块采用哪种数据流方案？",
        "why": "选择会影响扩展性、维护成本与团队上手速度。",
        "multiple": False,
        "options": [
            ("bus", "方案 A：中心化命令总线与同步请求响应，顺序可预测，吞吐受限于单一调度节点"),
            ("queue", "方案 B：消息队列驱动的异步事件流，可水平扩展，代价是最终一致性抬高调试成本"),
        ],
    }
]
_WIZARD_MULTI = [
    {
        "title": "要启用哪些检查？",
        "why": "",
        "multiple": True,
        "options": [("unit", "单元测试"), ("integ", "集成测试"), ("lint", "静态检查")],
    },
    {
        "title": "Risk?",
        "why": "",
        "multiple": False,
        "options": [("low", "Low"), ("fast", "Fast")],
    },
]


def _wizard_app(view: list[dict], columns: int):
    return build_question_wizard_app(view, input=DummyInput(), output=SizedDummyOutput(columns, 24))


def _wizard_feed(app, *keys) -> None:
    """把按键交给**真实的** `KeyProcessor` 裁决，不自己复刻库的选择规则。

    同 `tests/tui/test_panel_kill.py::_feed` 的理由：编辑态的绑定与 `<any>`
    输入层是靠「精确绑定排在 Any 之后、处理器取最后一个匹配」共存的，直接调
    handler 只能证明 handler 做对了事，证明不了它会被选中。走 app 自己的
    `key_processor`（`_CombinedRegistry`），与运行期是同一张注册表。字符串按
    字符展开，`Keys` 成员原样喂——`Keys` 是 `str` 的子类，判序不能反过来写。
    """
    from prompt_toolkit.application.current import set_app
    from prompt_toolkit.key_binding.key_processor import KeyPress

    # `process_keys` 末尾无条件启动 flush 超时协程，那需要一个运行中的事件
    # 循环；快照生成是同步的。`timeoutlen=None` 让它提前返回——本场景要的是
    # 处理完这批键之后的那一帧，Esc 的超时 flush 行为由 tests/tui 的用例覆盖。
    timeoutlen, app.timeoutlen = app.timeoutlen, None
    try:
        with set_app(app):
            for item in keys:
                for key in [item] if isinstance(item, Keys) else item:
                    app.key_processor.feed(KeyPress(key))
            app.key_processor.process_keys()
    finally:
        app.timeoutlen = timeoutlen


def _wizard_grid(view: list[dict], columns: int) -> list[str]:
    return render_app_grid(_wizard_app(view, columns), columns=columns, rows=24)


@scenario("wizard-single-grid", "live", kind="grid", width=80)
def _wizard_single_grid():
    return _wizard_grid(_WIZARD_SINGLE, 80)


@scenario("wizard-multi-grid", "live", kind="grid", width=80)
def _wizard_multi_grid():
    return _wizard_grid(_WIZARD_MULTI, 80)


@scenario("wizard-narrow-grid", "live", kind="grid", width=48)
def _wizard_narrow_grid():
    return _wizard_grid(_WIZARD_SINGLE, 48)


@scenario("wizard-wrapped-options-grid", "live", kind="grid", width=56)
def _wizard_wrapped_options_grid():
    # 折行的选项：续行挂在选项文本列（光标槽 4 + 编号与 mark 5 = 9）而不是回到
    # 4 列 gutter（D32）。既有的三个 wizard 场景选项都短到不折行，这一屏是那条
    # 缩进规则唯一的快照证据——也是「渲染层自己预折」与 Window 软换行的分野在
    # 外观上现形的地方。
    return _wizard_grid(_WIZARD_WRAPPED, 56)


@scenario("wizard-editing-grid", "live", kind="grid", width=80)
def _wizard_editing_grid():
    # 内联编辑态：数字 3 落到自定义行并开编辑器，键入一段带空格的文本后左移
    # 两格，光标 ▌ 因此停在词中间而不是行尾。首帧场景看不到这一态，而它正是
    # 自定义行标签、编辑态图例与光标字形的唯一渲染点。
    app = _wizard_app(_WIZARD_SINGLE, 80)
    _wizard_feed(app, "3", "roll back first", Keys.Left, Keys.Left)
    return render_app_grid(app, columns=80, rows=24)


@scenario("wizard-submit-warn-grid", "live", kind="grid", width=80)
def _wizard_submit_warn_grid():
    # 提交步的未答警告：第一题勾一项、跳到提交步按 Enter，第二题空着，于是
    # 警告行顶替图例并指回第一处缺口。
    app = _wizard_app(_WIZARD_MULTI, 80)
    _wizard_feed(app, "1", Keys.Right, Keys.Right, Keys.Enter)
    return render_app_grid(app, columns=80, rows=24)
