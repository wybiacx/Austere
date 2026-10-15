"""Full-screen viewport and embedded-modal grid snapshots."""

import asyncio
from contextlib import suppress
from unittest.mock import patch

from rich.text import Text

from austere.app.session import SessionStatus
from austere.app.views import ShellTaskDetail, ShellTaskRow, SubagentPanelRow, TaskPanelRow
from austere.core.runtime.event import EventKind
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.preview import ToolPreview
from austere.core.tools.contracts.provider import RiskLevel, RiskReason, RiskResolution
from austere.tui.adapter import TerminalAdapter
from austere.tui.approval import _menu_row, _print_approval_decision
from austere.tui.console import get_console
from austere.tui.controls.modal import input_panel
from austere.tui.controls.select import build_select_panel
from austere.tui.controls.wizard import build_question_wizard_panel
from austere.tui.markdown import CompactMarkdown
from austere.tui.tools import ToolRenderContext, get_renderer
from tests.helpers.tui_approval import _TtyStdin, outside_approval_cases
from tests.helpers.tui_events import _event
from tests.helpers.tui_input_app import _controller
from tests.helpers.tui_snapshot.harness import FIXED_MONOTONIC, SizedDummyOutput, render_app_grid
from tests.helpers.tui_snapshot.registry import scenario


async def _grid(columns, rows, *, browsing=False, modal=False, selecting=False):
    controller = _controller(status_row=lambda: [("class:muted", "manual")])
    controller._app.output = SizedDummyOutput(columns, rows)
    console = get_console()
    previous = console.transcript
    console.transcript = controller.transcript
    try:
        for index in range(24):
            console.print(CompactMarkdown(f"Message {index}: 中文与 English 混排。"))
        console.print(CompactMarkdown("```python\nprint('hello')\n```\n\n**Final response**"))
        controller._buffer.text = "draft 草稿"
        if browsing:
            controller.viewport.home()
            console.print("background task finished")
        if modal:
            panel = build_select_panel(
                "Review",
                [("approve", "Approve"), ("deny", "Deny")],
                header="\n".join(f"preview line {index}" for index in range(80)),
                framed=True,
            )
            controller.modal.panel = panel
            controller._app.layout.focus(panel.focus)
        if selecting:
            controller.viewport.home()
            render_app_grid(controller._app, columns=columns, rows=rows)
            controller.chat_selection.present(controller.chat_selection.window.render_info.ui_content)
            controller.chat_selection.pointer = (2, 0)
            controller.chat_selection.begin()
            selection = controller.chat_selection.selection
            selection.viewport.scroll(8)
            frame = selection.viewport.layout(columns, selection.viewport.height)
            frame.commit()
            selection.present(frame)
            selection.move(12, 3)
        return render_app_grid(controller._app, columns=columns, rows=rows)
    finally:
        console.transcript = previous


@scenario("chat", "fullscreen", kind="grid", width=80, height=24)
def _chat():
    return asyncio.run(_grid(80, 24))


@scenario("chat-narrow", "fullscreen", kind="grid", width=40, height=8)
def _chat_narrow():
    return asyncio.run(_grid(40, 8))


@scenario("chat-unread", "fullscreen", kind="grid", width=80, height=24)
def _chat_unread():
    return asyncio.run(_grid(80, 24, browsing=True))


@scenario("chat-selection", "fullscreen", kind="grid", width=40, height=12)
def _chat_selection():
    return asyncio.run(_grid(40, 12, selecting=True))


@scenario("approval-long", "fullscreen", kind="grid", width=60, height=12)
def _approval_long():
    return asyncio.run(_grid(60, 12, modal=True))


async def _adaptive_approval_grid():
    controller = _controller()
    controller._app.output = SizedDummyOutput(80, 24)
    controller.transcript.append(("CHAT_CONTEXT",), {})
    panel = build_select_panel(
        "",
        [("approve", "Approve"), ("deny", "Deny")],
        header="\n".join(f"preview {index}" for index in range(10)),
        show_hint=False,
        presentation="auto",
        framed=True,
    )
    task = asyncio.create_task(controller.show_modal(panel))
    await asyncio.sleep(0)
    try:
        return render_app_grid(controller._app, columns=80, rows=24)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@scenario("approval-auto-over-half", "fullscreen", kind="grid", width=80, height=24)
def _adaptive_approval():
    return asyncio.run(_adaptive_approval_grid())


async def _status_grid(presentation=None):
    frontend = TerminalAdapter()
    frontend.apply_status(
        SessionStatus(
            mode="react-v2",
            model="demo-model",
            reasoning="high",
            mcp_enabled=False,
            context_tokens=500,
            context_limit_tokens=1000,
            context_overflow_tokens=0,
            tasks=(),
            plan_active=True,
        )
    )
    frontend.shell_rows_provider = lambda: (ShellTaskRow("s1", "npm run dev", 1.0),)
    frontend.subagent_rows_provider = lambda: (SubagentPanelRow("t1", "running", "inspect tests", "reading", 1.0),)
    controller = _controller(status_row=frontend._bottom_toolbar)
    frontend._controller = controller
    controller._app.output = SizedDummyOutput(100, 24)
    controller.transcript.append(("Review the command before running it.",), {})
    if presentation is not None:
        panel = build_select_panel(
            "",
            [("approve", _menu_row("accept")), ("cancel", _menu_row("cancel"))],
            header="Bash · output a test line · in sandbox\n\nprintf 'hello\\n'",
            presentation=presentation,
            framed=True,
            frame_title="approval",
        )
        controller.modal.panel = panel
        controller._app.layout.focus(panel.focus)
    return render_app_grid(controller._app, columns=100, rows=24)


@scenario("status-normal", "fullscreen", kind="grid", width=100, height=24)
def _status_normal():
    return asyncio.run(_status_grid())


@scenario("status-modal-docked", "fullscreen", kind="grid", width=100, height=24)
def _status_modal_docked():
    return asyncio.run(_status_grid("docked"))


@scenario("status-modal-fullscreen", "fullscreen", kind="grid", width=100, height=24)
def _status_modal_fullscreen():
    return asyncio.run(_status_grid("fullscreen"))


async def _approval_activity_grid(tool, columns, rows, *, outcome=None, invocation=None):
    frontend = TerminalAdapter()
    store = frontend.presentation.store
    controller = _controller(transcript=store, status_row=frontend._bottom_toolbar, exec_region=frontend._exec_region)
    frontend._controller = controller
    frontend.remember_bash_prefix_callback = lambda invocation: "uv run"
    controller._app.output = SizedDummyOutput(columns, rows)
    console = get_console()
    previous, console.transcript = console.transcript, store
    preview = None
    read_only = tool in {"read_file", "rg", "git_log"}
    if invocation is not None:
        arguments = invocation.arguments
        preview = invocation.preview
        read_only = tool not in {"write_file", "update_file"}
    elif tool == "read_file":
        arguments = {"file_path": "/outside/manifest.json"}
    elif tool == "rg":
        arguments = {"path": "/outside", "pattern": "needle"}
    elif tool == "git_log":
        arguments = {"repo_path": "/outside/repo", "ref": "main"}
    elif tool == "web_search":
        arguments = {"query": "Python 3.12 release features", "max_results": 3}
    elif tool == "bash":
        arguments = {"command": "uv run pytest tests/tui", "prefix": "uv run", "explanation": "verify the UI"}
    elif tool == "write_file":
        arguments = {"file_path": "src/demo.py", "content": "def greet(name):\n    return f'Hello, {name}'\n"}
        preview = ToolPreview(tool=tool, path="src/demo.py", kind="create", content=arguments["content"])
    elif tool == "update_file":
        arguments = {"file_path": "src/demo.py", "old_string": "retries = 3", "new_string": "retries = 5"}
        preview = ToolPreview(
            tool=tool,
            path="src/demo.py",
            kind="diff",
            match_count=1,
            diff="--- src/demo.py\n+++ src/demo.py\n@@ -1,2 +1,2 @@\n-retries = 3\n+retries = 5\n run()\n",
        )
    else:
        arguments = {}
        preview = ToolPreview(
            tool=tool, path="plan.md", kind="plan", content="# Verify UI\n\n- Check the approval menu.\n- Run tests."
        )
    task = None
    try:
        console.print("Review the operation before continuing.")
        frontend.presentation.update_tasks((TaskPanelRow("1", "in_progress", "APPROVAL_TODO"),))
        frontend._turn_active = True
        frontend._turn_started = FIXED_MONOTONIC - 31
        frontend.reset_run_events()
        if read_only:
            for kind in (EventKind.TOOL_CALL_STARTED, EventKind.TOOL_CALL_COMPLETED):
                frontend.on_event(_event(kind, name="read_file", arguments={"file_path": "inside.py"}, status="ok"))
            frontend.on_event(_event(EventKind.TOOL_CALL_STARTED, name=tool, arguments=arguments))
            frontend.on_event(_event(EventKind.APPROVAL_REQUIRED, name=tool, arguments=arguments))
        with patch("sys.stdin", _TtyStdin()), patch("sys.stdout.isatty", return_value=True):
            if invocation is None:
                invocation = ToolInvocation(
                    tool_name=tool,
                    arguments=arguments,
                    run_id="snapshot",
                    node_id="tools",
                    preview=preview,
                    risk_resolution=(
                        RiskResolution(RiskLevel.DANGEROUS, RiskReason.OUTSIDE_WORKSPACE, "/outside")
                        if read_only
                        else None
                    ),
                )
            task = asyncio.create_task(frontend.request_tool_approval(invocation))
            await asyncio.sleep(0)
            assert controller.modal.active
            if outcome is not None:
                controller.modal.future.set_result(outcome)
                approved = (await task).approved
                frontend.on_event(
                    _event(
                        EventKind.TOOL_CALL_COMPLETED if approved else EventKind.TOOL_DENIED,
                        name=tool,
                        arguments=arguments,
                        status="ok" if approved else "denied",
                        text="" if approved else "User denied execution. Reason: user canceled tool approval",
                    )
                )
                frontend.flush_run_events()
                frontend._turn_finished_payload = {"duration_ms": 31_000, "outcome": "ok" if approved else "canceled"}
                frontend._end_turn()
            return render_app_grid(controller._app, columns=columns, rows=rows)
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        frontend._end_turn()
        await controller.stop()
        console.transcript = previous


@scenario("approval-bash-over-half", "fullscreen", kind="grid", width=60, height=24)
def _approval_bash_over_half():
    invocation = ToolInvocation(
        "bash",
        {"command": "\n".join(f"echo item_{i}" for i in range(6)), "prefix": "echo"},
        "snapshot",
        "tools",
    )
    return asyncio.run(_approval_activity_grid("bash", 60, 24, invocation=invocation))


@scenario("approval-bash-wrapped", "fullscreen", kind="grid", width=60, height=24)
def _approval_bash_wrapped():
    invocation = ToolInvocation(
        "bash", {"command": "echo " + "x" * 240 + "END_MARKER", "prefix": "echo"}, "snapshot", "tools"
    )
    return asyncio.run(_approval_activity_grid("bash", 60, 24, invocation=invocation))


for _tool in ("web_search", "bash", "write_file", "update_file", "exit_plan_mode"):
    for _columns, _rows in ((80, 24), (60, 12), (36, 8)):

        @scenario(
            f"approval-active-{_tool}-{_columns}x{_rows}", "fullscreen", kind="grid", width=_columns, height=_rows
        )
        def _approval_active(tool=_tool, columns=_columns, rows=_rows):
            return asyncio.run(_approval_activity_grid(tool, columns, rows))


for _tool in ("read_file", "rg", "git_log"):
    for _columns, _rows in ((80, 24), (36, 12)):
        for _outcome in (None, "approve", "cancel_to_human"):

            @scenario(
                f"read-batch-approval-{_tool}-{_outcome or 'active'}-{_columns}x{_rows}",
                "fullscreen",
                kind="grid",
                width=_columns,
                height=_rows,
            )
            def _read_batch_approval(tool=_tool, columns=_columns, rows=_rows, outcome=_outcome):
                return asyncio.run(_approval_activity_grid(tool, columns, rows, outcome=outcome))


for _case, _inv in outside_approval_cases().items():
    for _columns, _rows in ((80, 24), (60, 12), (36, 8)):

        @scenario(
            f"outside-approval-{_case}-{_columns}x{_rows}", "fullscreen", kind="grid", width=_columns, height=_rows
        )
        def _outside_approval_active(invocation=_inv, columns=_columns, rows=_rows):
            return asyncio.run(_approval_activity_grid(invocation.tool_name, columns, rows, invocation=invocation))


async def _activity_grid(
    kind="bash",
    *,
    complete=False,
    expanded=False,
    browsing=False,
    columns=80,
    rows=24,
    long_output=False,
    canceled=False,
):
    frontend = TerminalAdapter()
    store = frontend.presentation.store
    controller = _controller(transcript=store, status_row=frontend._bottom_toolbar, exec_region=frontend._exec_region)
    frontend._controller = controller
    controller._app.output = SizedDummyOutput(columns, rows)
    console = get_console()
    previous, console.transcript = console.transcript, store
    try:
        frontend.apply_status(
            SessionStatus(
                "react-v2",
                "demo-model",
                "high",
                False,
                500,
                1000,
                0,
                (
                    TaskPanelRow("1", "completed", "inspect the code"),
                    TaskPanelRow("2", "in_progress", "verify the change"),
                ),
            )
        )
        if browsing:
            for index in range(30):
                console.print(f"Earlier message {index}")
        frontend._turn_active = True
        frontend._turn_started = FIXED_MONOTONIC - 12
        frontend.reset_run_events()
        for index in range(3):
            args = {"file_path": f"src/module_{index}.py", "offset": 1, "limit": 40}
            frontend.on_event(_event(EventKind.TOOL_CALL_STARTED, name="read_file", arguments=args))
            frontend.on_event(_event(EventKind.TOOL_CALL_COMPLETED, name="read_file", arguments=args, status="ok"))
        if kind == "web":
            args = {"url": "https://example.com/reference", "query": "check the contract"}
            frontend.on_event(_event(EventKind.TOOL_CALL_STARTED, name="web_fetch", arguments=args))
            if canceled:
                _print_approval_decision(
                    ToolInvocation(tool_name="web_fetch", arguments=args, run_id="run-1", node_id="tools"),
                    Text(),
                    panel_bullet_style=None,
                    approved=False,
                    panel_in_scrollback=False,
                )
                frontend.on_event(_event(EventKind.TOOL_DENIED, name="web_fetch", arguments=args))
                frontend.flush_run_events()
                frontend._turn_finished_payload = {"duration_ms": 12_000, "outcome": "canceled"}
                frontend._end_turn()
        elif kind == "bash":
            args = {
                "command": "uv run pytest tests/tui/test_transcript.py --quiet",
                "explanation": "verify dynamic history",
            }
            frontend.on_event(
                _event(EventKind.TOOL_CALL_STARTED, name="bash", arguments=args, invocation_id="fixture-call")
            )
            frontend.on_event(_event(EventKind.POLICY_DECIDED, name="bash", decision="allow"))
            frontend.on_event(
                _event(
                    EventKind.TOOL_OUTPUT_DELTA,
                    name="bash",
                    invocation_id="fixture-call",
                    stream="stdout",
                    text=("x" * 200_000 + "END\n") if long_output else "collecting tests\nrunning transcript checks\n",
                )
            )
            if complete:
                frontend.on_event(
                    _event(
                        EventKind.TOOL_CALL_COMPLETED,
                        name="bash",
                        invocation_id="fixture-call",
                        arguments=args,
                        status="ok",
                        duration_ms=1250,
                        text="\n".join(
                            [*(f"passed check {index}" for index in range(12)), "all checks passed", "[exit code: 0]"]
                        ),
                    )
                )
                frontend.flush_run_events()
                frontend._turn_finished_payload = {"duration_ms": 12_000, "outcome": "ok"}
                frontend._end_turn()
        if expanded:
            store.set_expanded(True)
            render_app_grid(controller._app, columns=columns, rows=rows)
            controller.chat_selection.present(controller.chat_selection.window.render_info.ui_content)
            await asyncio.gather(*(task for task, _cancel in tuple(controller.details.jobs.values())))
        if browsing:
            controller.viewport.home()
            frontend.print_info("A new update does not move the reading position.")
        controller._buffer.text = "draft stays here"
        return render_app_grid(controller._app, columns=columns, rows=rows)
    finally:
        frontend.flush_run_events()
        await controller.stop()
        console.transcript = previous


@scenario("history-read-active", "fullscreen", kind="grid", width=80, height=24)
def _history_read_active():
    return asyncio.run(_activity_grid("read"))


@scenario("history-read-expanded", "fullscreen", kind="grid", width=80, height=24)
def _history_read_expanded():
    return asyncio.run(_activity_grid("read", expanded=True))


@scenario("history-bash-active", "fullscreen", kind="grid", width=80, height=24)
def _history_bash_active():
    return asyncio.run(_activity_grid())


@scenario("history-bash-complete", "fullscreen", kind="grid", width=80, height=24)
def _history_bash_complete():
    return asyncio.run(_activity_grid(complete=True))


@scenario("history-details", "fullscreen", kind="grid", width=80, height=24)
def _history_details():
    return asyncio.run(_activity_grid(complete=True, expanded=True))


@scenario("history-web-active", "fullscreen", kind="grid", width=80, height=24)
def _history_web_active():
    return asyncio.run(_activity_grid("web"))


@scenario("history-active-browsing", "fullscreen", kind="grid", width=80, height=24)
def _history_active_browsing():
    return asyncio.run(_activity_grid(browsing=True))


@scenario("history-narrow", "fullscreen", kind="grid", width=40, height=8)
def _history_narrow():
    return asyncio.run(_activity_grid(complete=True, expanded=True, columns=40, rows=8))


@scenario("history-bash-long-active", "fullscreen", kind="grid", width=80, height=24)
def _history_bash_long_active():
    return asyncio.run(_activity_grid(long_output=True))


@scenario("history-web-canceled", "fullscreen", kind="grid", width=80, height=24)
def _history_web_canceled():
    return asyncio.run(_activity_grid("web", canceled=True))


async def _reflow_grid(*, ready):
    controller = _controller(status_row=lambda: [("class:muted", "manual")])
    console = get_console()
    previous, console.transcript = console.transcript, controller.transcript
    try:
        ctx = ToolRenderContext(
            "bash",
            arguments={"command": "printf test"},
            status="ok",
            result_text="\n".join(f"line {i:04d}" for i in range(1000)) + "\n[exit code: 0]",
        )
        renderer = get_renderer("bash")
        block_id = console.print(renderer.render_result(ctx), details=renderer.render_details(ctx))
        controller.transcript.set_expanded(True)
        controller.details.request(controller.transcript.blocks[0], 80)
        await asyncio.gather(*(task for task, _cancel in tuple(controller.details.jobs.values())))
        controller.viewport.following = False
        controller.viewport.anchor = block_id, 500
        controller._buffer.text = "draft survives resize"
        controller._app.output = SizedDummyOutput(80, 24)
        render_app_grid(controller._app, columns=80, rows=24)
        controller.chat_selection.present(controller.chat_selection.window.render_info.ui_content)
        controller._app.output = SizedDummyOutput(70, 24)
        frame = render_app_grid(controller._app, columns=70, rows=24)
        controller.chat_selection.present(controller.chat_selection.window.render_info.ui_content)
        if ready:
            await asyncio.gather(*(task for task, _cancel in tuple(controller.details.jobs.values())))
            frame = render_app_grid(controller._app, columns=70, rows=24)
        return frame
    finally:
        await controller.stop()
        console.transcript = previous


@scenario("history-reflow-summary", "fullscreen", kind="grid", width=70, height=24)
def _history_reflow_summary():
    return asyncio.run(_reflow_grid(ready=False))


@scenario("history-reflow-restored", "fullscreen", kind="grid", width=70, height=24)
def _history_reflow_restored():
    return asyncio.run(_reflow_grid(ready=True))


_PANEL_SHELL_ROWS = (
    ShellTaskRow("b8bb766dc4b2", "uv run pytest -q", 12.0, explanation="后台跑测试"),
    ShellTaskRow("1f2e3d4c5b6a", "npm run dev", 3.0),
)
_PANEL_SUBAGENT_ROWS = (
    SubagentPanelRow(
        "a1",
        "running",
        "查 foo() 调用点",
        '→ read_file({"file_path": "src/api/routes.py"})',
        41.0,
        tool_calls=7,
        recent_actions=(
            "spawned: 查 foo() 调用点",
            '→ read_file({"file_path": "src/api/handler.py"})',
            '→ rg({"pattern": "foo\\\\(", "path": "src/"})',
            "→ git_log({})",
            '→ read_file({"file_path": "src/api/routes.py"})',
        ),
    ),
    SubagentPanelRow("a2", "running", "梳理配置来源", "", 5.0),
    SubagentPanelRow("a3", "running", "对比两份回放产物的差异并列出不一致的块", "Searching · src/ · replay", 18.0, 3),
)


_PANEL_SHELL_LOG = (
    "tests/tui/test_panels.py ........",
    "tests/tui/test_replay.py ......",
    "\x1b[31mFAILED\x1b[0m tests/tui/test_frame.py::test_width - AssertionError",
    "tests/app/test_session.py ..........",
    "collected 412 items / 180 passed",
)


def _shell_detail(task_id, *, exit_code=None):
    row = next(row for row in _PANEL_SHELL_ROWS if row.task_id == task_id)
    return ShellTaskDetail(
        task_id=row.task_id,
        command="uv run pytest -q --maxfail=1 tests/tui tests/app tests/core/tools/test_bash_background.py",
        elapsed_seconds=row.elapsed_seconds,
        lines=_PANEL_SHELL_LOG,
        exit_code=exit_code,
        explanation=row.explanation,
    )


async def _background_panel_grid(
    chip, columns, rows, *, expanded=True, selected=0, confirm=None, detail=None, exit_code=None, gone=False
):
    """The real adapter + controller with the background groups wired the way
    `tui/session.py` wires them, so the status row, chips and the expanded
    group render from one shared snapshot."""
    frontend = TerminalAdapter()
    frontend.apply_status(
        SessionStatus(
            mode="react-v2",
            model="deepseek-chat",
            reasoning="default",
            mcp_enabled=False,
            context_tokens=280,
            context_limit_tokens=1000,
            context_overflow_tokens=0,
            tasks=(),
            plan_active=False,
        )
    )
    frontend.shell_rows_provider = lambda: _PANEL_SHELL_ROWS
    frontend.subagent_rows_provider = lambda: _PANEL_SUBAGENT_ROWS
    frontend.shell_detail_provider = lambda task_id: _shell_detail(task_id, exit_code=exit_code)
    store = frontend.presentation.store
    controller = _controller(
        transcript=store,
        status_row=frontend._bottom_toolbar,
        exec_region=frontend._exec_region,
        nav_chips=frontend._nav_chips,
        panel_task_ids=frontend._panel_task_ids,
        request_kill=lambda key, task_id: None,
        background_panel=frontend._background_panel,
    )
    frontend._controller = controller
    controller._app.output = SizedDummyOutput(columns, rows)
    console = get_console()
    previous, console.transcript = console.transcript, store
    try:
        for index in range(12):
            console.print(CompactMarkdown(f"Message {index}: 中文与 English 混排。"))
        controller._focused_chip = chip
        if expanded:
            controller._expanded_chip = chip
            controller._panel_selected = selected
            controller._kill_confirm = confirm
            controller._panel_detail = detail
        if gone:
            # The page saw the task once; then the registry dropped it.
            frontend._background_panel()
            frontend.shell_detail_provider = lambda task_id: None
        return render_app_grid(controller._app, columns=columns, rows=rows)
    finally:
        await controller.stop()
        console.transcript = previous


for _chip in ("shell", "subagent"):
    for _columns, _rows in ((80, 24), (60, 12), (36, 8)):

        @scenario(
            f"background-{_chip}-panel-{_columns}x{_rows}", "fullscreen", kind="grid", width=_columns, height=_rows
        )
        def _background_panel(chip=_chip, columns=_columns, rows=_rows):
            return asyncio.run(_background_panel_grid(chip, columns, rows))


@scenario("background-shell-panel-kill-confirm", "fullscreen", kind="grid", width=80, height=24)
def _background_shell_kill_confirm():
    return asyncio.run(_background_panel_grid("shell", 80, 24, confirm="b8bb766dc4b2"))


@scenario("background-subagent-panel-last-selected", "fullscreen", kind="grid", width=80, height=24)
def _background_subagent_last_selected():
    return asyncio.run(_background_panel_grid("subagent", 80, 24, selected=2))


@scenario("background-chip-focused", "fullscreen", kind="grid", width=80, height=24)
def _background_chip_focused():
    return asyncio.run(_background_panel_grid("shell", 80, 24, expanded=False))


@scenario("background-shell-detail-running", "fullscreen", kind="grid", width=80, height=24)
def _background_shell_detail_running():
    return asyncio.run(_background_panel_grid("shell", 80, 24, detail="b8bb766dc4b2"))


@scenario("background-shell-detail-armed", "fullscreen", kind="grid", width=80, height=24)
def _background_shell_detail_armed():
    return asyncio.run(_background_panel_grid("shell", 80, 24, detail="b8bb766dc4b2", confirm="b8bb766dc4b2"))


@scenario("background-shell-detail-exited", "fullscreen", kind="grid", width=80, height=24)
def _background_shell_detail_exited():
    return asyncio.run(_background_panel_grid("shell", 80, 24, detail="b8bb766dc4b2", exit_code=1))


@scenario("background-shell-detail-gone", "fullscreen", kind="grid", width=80, height=24)
def _background_shell_detail_gone():
    return asyncio.run(_background_panel_grid("shell", 80, 24, detail="b8bb766dc4b2", gone=True))


@scenario("background-shell-detail-36x8", "fullscreen", kind="grid", width=36, height=8)
def _background_shell_detail_narrow():
    return asyncio.run(_background_panel_grid("shell", 36, 8, detail="b8bb766dc4b2"))


@scenario("background-subagent-detail", "fullscreen", kind="grid", width=80, height=24)
def _background_subagent_detail():
    return asyncio.run(_background_panel_grid("subagent", 80, 24, detail="a1"))


_FRAMED_WIZARD = [
    {
        "title": "核心模块采用哪种数据流方案？标题很长时在框内按可用宽度折行",
        "why": "选择会影响扩展性、维护成本与团队上手速度。",
        "multiple": True,
        "options": [
            ("event", "事件溯源 · 每次变更追加事件，回放得到当前状态，长标签折行后挂在文本列下"),
            ("crud", "直接读写 · 简单直接"),
        ],
    },
    {"title": "Risk?", "why": "", "multiple": False, "options": [("low", "Low"), ("fast", "Fast")]},
]


async def _docked_modal_grid(panel, columns, rows):
    """A docked modal in the real controller, over a page of chat."""
    controller = _controller(status_row=lambda: [("class:muted", "manual")])
    controller._app.output = SizedDummyOutput(columns, rows)
    console = get_console()
    previous, console.transcript = console.transcript, controller.transcript
    try:
        for index in range(16):
            console.print(CompactMarkdown(f"Message {index}: 中文与 English 混排。"))
        controller.modal.panel = panel
        controller._app.layout.focus(panel.focus)
        return render_app_grid(controller._app, columns=columns, rows=rows)
    finally:
        await controller.stop()
        console.transcript = previous


for _columns, _rows in ((80, 24), (48, 16), (36, 8)):

    @scenario(f"wizard-framed-{_columns}x{_rows}", "fullscreen", kind="grid", width=_columns, height=_rows)
    def _wizard_framed(columns=_columns, rows=_rows):
        panel = build_question_wizard_panel(_FRAMED_WIZARD, framed=True)
        return asyncio.run(_docked_modal_grid(panel, columns, rows))


@scenario("feedback-input-framed", "fullscreen", kind="grid", width=80, height=24)
def _feedback_input_framed():
    hint = "ctrl+j newline · enter submit · empty to go back"
    panel = input_panel("feedback ", allow_rollback_shortcut=False, framed=True, hint=hint)
    panel.focus.buffer.text = "add retry logic before calling the API"
    return asyncio.run(_docked_modal_grid(panel, 80, 24))
