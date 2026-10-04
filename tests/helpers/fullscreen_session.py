"""Network-free real-terminal harness used by the full-screen PTY test."""

import asyncio

from austere.app.repl import _handle_command
from austere.app.session import ModelSwitchResult, SessionStatus
from austere.app.views import ModelRow, ModelsView, ModelSwitchView, ReasoningOptionsView, ResumeHintView
from austere.core.runtime.event import Event, EventKind
from austere.tui.adapter import TerminalAdapter
from austere.tui.controls import chat_copy
from austere.tui.controls.select import ChoiceLabel
from austere.tui.display import get_display


class ModelPanelSession:
    """Local choices only; exercise the real REPL handlers without provider access."""

    def __init__(self):
        self.model = "PTY_MODEL_ONE"
        self.reasoning = "medium"
        self.selected = "default"

    def models_view(self, *, effort=False):
        return ModelsView(
            models=tuple(
                ModelRow("pty", name, name, name == self.model) for name in ("PTY_MODEL_ONE", "PTY_MODEL_TWO")
            ),
            reasoning=self.reasoning,
        )

    def reasoning_options_view(self, provider, model):
        return ReasoningOptionsView(
            model=ModelRow(provider, model, model, model == self.model),
            options=("default", "low", "medium", "high", "xhigh"),
            selected=self.selected if model == self.model else "default",
            default_reasoning="medium",
            source="protocol",
            accepts_native=True,
        )

    def preview_model(self, provider, model, option):
        return ModelSwitchView(
            code="preview", provider=provider, model=model, reasoning="medium" if option == "default" else option
        )

    async def set_model(self, provider, model, option):
        view = self.preview_model(provider, model, option)
        self.model, self.reasoning, self.selected = model, view.reasoning, option
        return ModelSwitchResult(
            "ok",
            view=ModelSwitchView(
                code="changed", provider=provider, model=model, reasoning=self.reasoning, vision_unknown=True
            ),
        )

    def status(self):
        return SessionStatus("react-v2", self.model, self.reasoning, False, 0, 100_000, 0, ())


async def main():
    frontend = TerminalAdapter()
    model_session = ModelPanelSession()
    switch_count = 0
    with frontend.output_session():
        async with frontend.interactive_session():
            frontend.print_info("SESSION_READY")
            while True:
                before = tuple(frontend.presentation.store.blocks)
                submission = await frontend.read_submission()
                if submission.text == "exit":
                    frontend.print_exit_hint(ResumeHintView(run_id="pty-run", resumable=False))
                    return
                if submission.text == "crash":
                    raise RuntimeError("controlled PTY failure")
                if submission.text == "/clear":
                    status = SessionStatus("react-v2", "PTY_HOME_MODEL", "high", False, 0, 100_000, 0, ())
                    assert frontend.reset_conversation(status)
                elif submission.text in {"/model", "/effort"}:
                    await _handle_command(submission.text, model_session, frontend)
                    frontend._end_turn()
                    assert tuple(frontend.presentation.store.blocks) == before
                    switch_count += 1
                    frontend.print_info(f"SWITCH_CLEAN_{switch_count}")
                elif submission.text == "SHIFT_A\nSHIFT_B\nSHIFT_C":
                    frontend.print_info("SHIFT_ENTER_OK")
                elif submission.text == "review":
                    result = await frontend._select_prompt(
                        "REVIEW_READY",
                        [
                            ("approve", ChoiceLabel("Approve", "run once")),
                            ("deny", ChoiceLabel("Deny", "return to user")),
                        ],
                        header="\n".join(f"preview {index}" for index in range(100)),
                    )
                    frontend.print_info(f"REVIEW_RESULT={result}")
                elif submission.text == "history":
                    for index in range(100):
                        frontend.print_info(f"history item {index}")
                    frontend.print_info("HISTORY_READY")
                elif submission.text == "ansi-panel":
                    from io import StringIO

                    from rich.console import Console
                    from rich.panel import Panel

                    frontend._controller.transcript.clear()
                    frontend.reset_run_events()
                    output = StringIO()
                    Console(file=output, width=140, force_terminal=True, color_system="truecolor").print(
                        Panel(
                            "[green]PASS[/green]  [yellow]RUNNING[/yellow]  " + "preview " * 10,
                            title="ANSI_PANEL",
                            border_style="cyan",
                            padding=(0, 1),
                        )
                    )
                    frontend.on_event(
                        Event(
                            "pty-run",
                            "ansi",
                            "tools",
                            EventKind.TOOL_CALL_COMPLETED,
                            {
                                "name": "bash",
                                "status": "ok",
                                "text": output.getvalue(),
                                "arguments": {"command": "preview"},
                            },
                        )
                    )
                    frontend.print_info("8888888888888888")
                elif submission.text == "tools":
                    frontend.reset_run_events()
                    args = {"command": "printf 'PTY command'", "explanation": "PTY tool fixture"}
                    for kind, extra in (
                        (EventKind.TOOL_CALL_STARTED, {}),
                        (EventKind.POLICY_DECIDED, {"decision": "allow"}),
                        (EventKind.TOOL_OUTPUT_DELTA, {"stream": "stdout", "text": "TOOLS_LIVE\n"}),
                        (
                            EventKind.TOOL_CALL_COMPLETED,
                            {
                                "status": "ok",
                                "text": "\n".join(
                                    [*(f"detail {i}" for i in range(20)), "DETAIL_LAST_LINE", "[exit code: 0]"]
                                ),
                            },
                        ),
                    ):
                        frontend.on_event(
                            Event(
                                "pty-run",
                                "tools",
                                "tools",
                                kind=kind,
                                payload={
                                    "name": "bash",
                                    "arguments": args,
                                    "invocation_id": "pty-call",
                                    **extra,
                                },
                            )
                        )
                    frontend.on_event(
                        Event(
                            "pty-run",
                            "tasks",
                            "tools",
                            kind=EventKind.TOOL_CALL_COMPLETED,
                            payload={
                                "name": "task_update",
                                "status": "ok",
                                "provider_metadata": {
                                    "tasks": [{"id": "1", "subject": "PTY_TODO", "status": "pending"}],
                                },
                            },
                        )
                    )
                    frontend.print_info("TOOLS_READY")
                elif submission.text.startswith("details-"):
                    name = submission.text.removeprefix("details-")
                    frontend._controller.transcript.clear()
                    frontend.reset_run_events()
                    text = "\n".join(f"row {index}" for index in range(30)) + "\nFORMATTED_DETAIL_LAST"
                    payload = {"name": name, "status": "ok", "text": text, "arguments": {}}
                    kind = EventKind.TOOL_CALL_COMPLETED
                    if name == "write_file":
                        payload.update(text="written", arguments={"file_path": "x.py", "content": text})
                    elif name == "web_fetch":
                        payload.update(
                            arguments={"url": "https://example.com"},
                            display_metadata={"web_fetch": {"url": "https://example.com"}},
                        )
                    elif name == "explore":
                        payload.update(
                            arguments={"task": "Inspect", "run_in_background": False},
                            display_metadata={"subagent": {"status": "completed"}},
                        )
                    else:
                        kind = EventKind.SUBAGENT_TASK_NOTIFIED
                        payload = {
                            "tasks": [
                                {
                                    "task_id": "answer",
                                    "status": "completed",
                                    "task": "Inspect",
                                    "summary": text,
                                    "summary_truncated": False,
                                    "answer_persisted": False,
                                }
                            ]
                        }
                    frontend.on_event(Event("pty-run", "details", "tools", kind, payload))
                    marker = ("write_file", "web_fetch", "explore", "background_explore").index(name) + 1
                    frontend.print_info(str(marker) * 16)
                elif submission.text == "copy-ssh":
                    controller = frontend._controller
                    controller.transcript.clear()
                    frontend.print_info("copy target")
                    frontend.print_info("COPY_READY")
                    controller.viewport.home()
                    before = tuple(controller.transcript.blocks)
                    copied = asyncio.Event()

                    def after_copy(_app, *, copied=copied, controller=controller):
                        if controller.chat_copy.hint == "copy request sent":
                            copied.set()

                    controller._app.after_render += after_copy
                    try:
                        await asyncio.wait_for(copied.wait(), 5)
                        assert tuple(controller.transcript.blocks) == before
                    finally:
                        controller._app.after_render -= after_copy
                    frontend.print_info("COPY_CLEAN")
                elif submission.text == "copy":
                    copied = asyncio.Event()
                    payload = []
                    loop = asyncio.get_running_loop()

                    def capture(text, *, payload=payload, loop=loop, copied=copied):
                        payload.append(text)
                        loop.call_soon_threadsafe(copied.set)
                        return "ok"

                    original = chat_copy.write_clipboard
                    chat_copy.write_clipboard = capture
                    try:
                        frontend._controller.transcript.clear()
                        frontend.print_info("copy target")
                        frontend.print_info("COPY_READY")
                        frontend._controller.viewport.home()
                        await asyncio.wait_for(copied.wait(), 5)
                        frontend.print_info("COPY_RESULT=" + repr(payload[0]))
                    finally:
                        chat_copy.write_clipboard = original
                elif submission.text == "stream":
                    display = get_display()
                    display.feed_markdown("STREAMING_VISIBLE")
                    display.flush_deferred_markdown()
                    display.feed_markdown(" completed")
                    display.hide()
                else:
                    frontend.print_info("ECHO=" + submission.text)


if __name__ == "__main__":
    asyncio.run(main())
