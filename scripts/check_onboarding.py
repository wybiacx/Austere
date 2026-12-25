"""Exercise the installed uv tool outside the checkout with a loopback streaming API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not (
            self.path == "/v1/chat/completions"
            and self.headers.get("Authorization") == "Bearer onboarding-test-only"
            and body["model"] == "onboarding-model"
            and body["stream"] is True
        ):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, reason in [({"content": "OnboardingOK"}, None), ({}, "stop")]:
            event = {
                "id": "test",
                "created": 0,
                "object": "chat.completion.chunk",
                "model": body["model"],
                "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
            }
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


def first_turn(cli, env, workspace, url):
    import fcntl
    import select
    import struct
    import termios

    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 100, 0, 0))
    process = subprocess.Popen(
        [cli], stdin=slave, stdout=slave, stderr=slave, start_new_session=True, env=env, cwd=workspace
    )
    os.close(slave)
    output = bytearray()

    def answer(prompt, value):
        start = len(output)
        deadline = time.monotonic() + 60
        while prompt.encode() not in output[start:]:
            if time.monotonic() > deadline or process.poll() is not None:
                raise RuntimeError(f"Installed CLI did not reach {prompt!r}")
            if select.select([master], [], [], 0.5)[0]:
                output.extend(os.read(master, 65536))
        os.write(master, (value + "\r").encode())

    try:
        answer("Service number or name", "custom")
        answer("API base URL", url)
        answer("API key (hidden)", "onboarding-test-only")
        answer("Model ID", "onboarding-model")
        answer("Save settings?", "y")
        answer("/help", "hello")
        answer("OnboardingOK", "/exit")
        if process.wait(timeout=15) or b"onboarding-test-only" in output:
            raise RuntimeError("Terminal setup failed or echoed credentials")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)


def check(root, url):
    home = root / "home"
    home.mkdir()
    workspace = root / "new-project"
    workspace.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), TERM="xterm-256color", NO_PROXY="localhost,127.0.0.1")
    env.pop("DEEPSEEK_API_KEY", None)
    env.pop("PYTHONPATH", None)
    cli = Path(env["UV_TOOL_BIN_DIR"]) / ("austere.exe" if os.name == "nt" else "austere")
    python = Path(env["UV_TOOL_DIR"]) / "austere" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if os.name == "nt":
        # CI has no interactive Windows console. Exercise the real wizard and ACLs with scripted input.
        code = """
from unittest.mock import patch
from austere.app import cli
import sys
answers = iter(['custom', sys.argv[1], 'onboarding-model', 'y'])
sys.argv = ['austere', 'init']
with (patch('austere.tui.setup.interactive_terminal', return_value=True),
      patch('builtins.input', side_effect=lambda label: next(answers)),
      patch('getpass.getpass', return_value='onboarding-test-only')):
    cli.main()
"""
        subprocess.run([python, "-I", "-c", code, url], cwd=workspace, env=env, check=True, timeout=30)
    else:
        first_turn(cli, env, workspace, url)
    # A clean second project should inherit the model with no additional setup.
    other = root / "other"
    other.mkdir()
    # The saved loopback model must work even when the project forces an HTTP proxy.
    (other / ".env").write_text(
        "DEEPSEEK_BASE_URL=http://127.0.0.1:1\nhttp_proxy=http://127.0.0.1:1\nNO_PROXY=\nno_proxy=\n",
        encoding="utf-8",
    )
    for cmd in ([cli], [python, "-I", "-c", "import asyncio,austere; print(asyncio.run(austere.ask('hello')).answer)"]):
        result = subprocess.run(cmd, cwd=other, env=env, input=b"hello\n/exit\n", capture_output=True, timeout=60)
        if result.returncode or b"OnboardingOK" not in result.stdout:
            raise RuntimeError(f"Missing reply from {cmd[0].name}")
        if b"onboarding-test-only" in result.stdout + result.stderr:
            raise RuntimeError("Credential in output")
    for path in home.rglob("*"):
        if path.is_file() and path.name != "credentials.json" and b"onboarding-test-only" in path.read_bytes():
            raise RuntimeError("Credential persisted outside the credential store")


if __name__ == "__main__":
    with TemporaryDirectory() as temp, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            check(Path(temp), f"http://127.0.0.1:{server.server_port}/v1")
        finally:
            server.shutdown()
    print(f"Installed CLI and SDK onboarding passed on {sys.platform}")
