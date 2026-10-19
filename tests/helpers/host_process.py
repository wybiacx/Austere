"""Drive a real ``austere.host`` subprocess over stdio from synchronous tests."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = 30.0


class HostProcess:
    """One host process with a scripted model (see ``tests.helpers.host_fake_llm``).

    Every stdout line must be a JSON-RPC message; anything else fails the test.
    Responses are matched by id and events are consumed in order per method.
    """

    def __init__(
        self,
        tmp_path: Path,
        responses: list[dict] | None = None,
        *,
        script: dict | None = None,
        args: tuple[str, ...] = (),
        session_id: str = "sess-1",
    ) -> None:
        self.tmp_path = tmp_path
        self.session_id = session_id
        self.log_path = tmp_path / f"llm_calls_{id(self)}.jsonl"
        script_path = tmp_path / f"llm_script_{id(self)}.json"
        script_path.write_text(
            json.dumps({"responses": responses or [], "log": str(self.log_path), **(script or {})}), encoding="utf-8"
        )
        self.stderr_path = tmp_path / f"host_stderr_{id(self)}.log"
        self._stderr = self.stderr_path.open("wb")
        env = {**os.environ, "DEEPSEEK_API_KEY": "test-key"}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "tests.helpers.host_fake_llm", str(script_path), "--log-level", "INFO", *args],
            cwd=REPO_ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            env=env,
        )
        self.raw_lines: list[bytes] = []
        self.messages: list[dict] = []
        self._inbox: queue.Queue[bytes | None] = queue.Queue()
        self._unread: list[dict] = []
        self._eof = False
        self._next_id = 0
        self._reading = threading.Event()
        self._reading.set()
        threading.Thread(target=self._read, daemon=True).start()
        self.ready = self.next_event("host.ready")

    def __enter__(self) -> HostProcess:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.kill()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        while True:
            self._reading.wait()
            line = self.proc.stdout.readline()
            if not line:
                break
            self.raw_lines.append(line)
            self._inbox.put(line)
        self._inbox.put(None)

    def pause_reading(self) -> None:
        """Stop draining stdout, like a frontend that stopped reading; the pipe then fills."""
        self._reading.clear()

    def resume_reading(self) -> None:
        self._reading.set()

    def _pull(self, timeout: float) -> dict | None:
        if self._eof:
            return None
        try:
            line = self._inbox.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"no host output within {timeout}s; stderr:\n{self.stderr_text()}") from None
        if line is None:
            self._eof = True
            return None
        try:
            message = json.loads(line)
        except ValueError:
            raise AssertionError(f"non-JSON line on stdout: {line!r}") from None
        assert isinstance(message, dict) and message.get("jsonrpc") == "2.0", message
        self.messages.append(message)
        self._unread.append(message)
        return message

    def _take(self, match: Callable[[dict], bool], what: str, timeout: float) -> dict:
        for message in self._unread:
            if match(message):
                self._unread.remove(message)
                return message
        while True:
            message = self._pull(timeout)
            if message is None:
                raise AssertionError(f"host exited before {what}; stderr:\n{self.stderr_text()}")
            if match(message):
                self._unread.remove(message)
                return message

    # --- requests -----------------------------------------------------------

    def send_raw(self, data: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None, *, session: bool = True) -> int:
        self._next_id += 1
        payload = dict(params or {})
        if session:
            payload.setdefault("session_id", self.session_id)
        message = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": payload}
        self.send_raw(json.dumps(message).encode("utf-8") + b"\n")
        return self._next_id

    def response(self, request_id: int | None, timeout: float = TIMEOUT) -> dict:
        def match(message: dict) -> bool:
            return "method" not in message and message.get("id") == request_id

        return self._take(match, f"response {request_id}", timeout)

    def call(self, method: str, params: dict | None = None, *, session: bool = True, timeout: float = TIMEOUT) -> dict:
        message = self.response(self.request(method, params, session=session), timeout)
        assert "error" not in message, f"{method} failed: {message['error']}"
        return message["result"]

    def call_error(
        self, method: str, params: dict | None = None, *, session: bool = True, timeout: float = TIMEOUT
    ) -> dict:
        message = self.response(self.request(method, params, session=session), timeout)
        assert "error" in message, f"{method} unexpectedly succeeded: {message['result']}"
        return message["error"]

    def open(self, config: dict | None = None, **params: Any) -> dict:
        return self.call("session.open", {"config": self.config(**(config or {})), **params})

    def config(self, **overrides: Any) -> dict:
        workspace = self.tmp_path / "workspace"
        workspace.mkdir(exist_ok=True)
        return {"home": str(self.tmp_path / "home"), "workspace": str(workspace), "provider": "deepseek", **overrides}

    # --- events -------------------------------------------------------------

    def next_event(
        self, method: str, predicate: Callable[[dict], bool] | None = None, *, timeout: float = TIMEOUT
    ) -> dict:
        def match(message: dict) -> bool:
            return message.get("method") == method and (predicate is None or predicate(message["params"]))

        return self._take(match, f"event {method}", timeout)["params"]

    def next_event_of(self, methods: set[str], *, timeout: float = TIMEOUT) -> tuple[str, dict]:
        """The earliest unconsumed event among ``methods``, as ``(method, params)``."""
        message = self._take(lambda m: m.get("method") in methods, f"one of {sorted(methods)}", timeout)
        return message["method"], message["params"]

    def events(self, method: str) -> list[dict]:
        return [message["params"] for message in self.messages if message.get("method") == method]

    def methods(self) -> list[str]:
        return [message["method"] for message in self.messages if "method" in message]

    def llm_calls(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines()]

    # --- process ------------------------------------------------------------

    def close_stdin(self) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.close()

    def wait_exit(self, timeout: float = TIMEOUT) -> int:
        code = self.proc.wait(timeout=timeout)
        while self._pull(timeout) is not None:
            pass
        return code

    def stderr_text(self) -> str:
        self._stderr.flush()
        return self.stderr_path.read_text(encoding="utf-8", errors="replace")

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=TIMEOUT)
        for stream in (self.proc.stdin, self.proc.stdout):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    pass
        self._stderr.close()
