"""Network-free real-terminal harness used by the full-screen PTY test."""

import asyncio

from austere.app.views import ResumeHintView
from austere.tui.adapter import TerminalAdapter
from austere.tui.display import get_display


async def main():
    frontend = TerminalAdapter()
    with frontend.output_session():
        async with frontend.interactive_session():
            frontend.print_info("SESSION_READY")
            while True:
                submission = await frontend.read_submission()
                if submission.text == "exit":
                    frontend.print_exit_hint(ResumeHintView(run_id="pty-run", resumable=False))
                    return
                if submission.text == "crash":
                    raise RuntimeError("controlled PTY failure")
                if submission.text == "review":
                    result = await frontend._select_prompt(
                        "REVIEW_READY",
                        [("approve", "Approve"), ("deny", "Deny")],
                        allow_approval_mode_cycle=False,
                        header="\n".join(f"preview {index}" for index in range(100)),
                    )
                    frontend.print_info(f"REVIEW_RESULT={result}")
                elif submission.text == "history":
                    for index in range(100):
                        frontend.print_info(f"history item {index}")
                    frontend.print_info("HISTORY_READY")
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
