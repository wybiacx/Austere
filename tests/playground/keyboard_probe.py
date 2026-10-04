"""Network-free manual test: real terminal -> production input -> submission.

Run in a terminal, never redirect stdout. Only type disposable test text: the
optional report records input chunks. No terminal configuration is changed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

from austere.tui.controls.input_app import ReplInputController
from austere.tui.controls.input_compat import _replace_method
from austere.tui.controls.input_terminal import POP, PUSH, QUERY


async def probe(report_path: Path | None) -> None:
    submissions = []
    incoming, outgoing = [], []
    status = "Type A, Shift+Enter, B, Ctrl+J, C, Enter. /quit exits; /crash tests cleanup."
    controller = ReplInputController(
        status_row=lambda: [("", status)], exec_region=lambda: [], cycle_approval_mode=lambda: None
    )
    app = controller._app
    if not os.isatty(app.input.fileno()) or not os.isatty(app.output.fileno()):
        raise SystemExit("Run this probe inside the terminal to test, with stdin/stdout attached to its TTY.")
    reader = getattr(app.input, "stdin_reader", None)
    if reader is None:
        raise SystemExit("This byte-recording probe currently requires POSIX VT input.")
    read = reader.read
    write = app.output.write_raw

    def record_read(*args, **kwargs):
        data = read(*args, **kwargs)
        incoming.append(data)
        return data

    def record_write(data):
        if data in (QUERY, PUSH + QUERY, POP):
            outgoing.append(data)
        write(data)

    failure = None
    with _replace_method(reader, "read", record_read), _replace_method(app.output, "write_raw", record_write):
        controller.start()
        try:
            while True:
                submission = await controller.next_submission()
                submissions.append(submission.text)
                if submission.text == "/quit":
                    break
                if submission.text == "/crash":
                    raise RuntimeError("Requested probe failure")
                status = "77777777 Received: " + repr(submission.text) + " | /quit exits; /crash tests cleanup"
                controller.invalidate()
        except (KeyboardInterrupt, EOFError, RuntimeError) as exc:
            failure = type(exc).__name__
        finally:
            await controller.stop()
    report = {
        "terminal": os.environ.get("TERM_PROGRAM", "unknown"),
        "tmux": bool(os.environ.get("TMUX")),
        "ssh": bool(os.environ.get("SSH_CONNECTION")),
        "input_chunks": incoming,
        "keyboard_output": outgoing,
        "submissions": submissions,
        "exit": failure or "normal",
    }
    encoded = json.dumps(report, ensure_ascii=True, indent=2)
    if report_path is not None:
        report_path.write_text(encoded + "\n")
    print(encoded)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional JSON report (records only what you type into this probe)")
    asyncio.run(probe(parser.parse_args().output))
