"""A real streamable-http MCP server with a slow tool, run as a subprocess."""

from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mcp.server import MCPServer

server = MCPServer("http-lifecycle-test")


@server.tool()
async def slow(seconds: float) -> str:
    await asyncio.sleep(seconds)
    return f"slept {seconds:g}"


@server.tool()
def echo(value: str) -> str:
    return f"mcp:{value}"


@dataclass
class RunningServer:
    url: str
    process: subprocess.Popen[bytes]

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _wait_until_listening(port: int, process: subprocess.Popen[bytes]) -> None:
    for _ in range(200):
        if process.poll() is not None:
            raise RuntimeError(f"MCP HTTP test server exited with {process.returncode}")
        try:
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.05)
            continue
        writer.close()
        await writer.wait_closed()
        return
    raise RuntimeError("MCP HTTP test server did not start listening")


@asynccontextmanager
async def running_http_server() -> AsyncIterator[RunningServer]:
    port = _free_port()
    process = subprocess.Popen(
        [sys.executable, "-u", __file__, str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    running = RunningServer(url=f"http://127.0.0.1:{port}/mcp", process=process)
    try:
        await _wait_until_listening(port, process)
        yield running
    finally:
        running.stop()


if __name__ == "__main__":
    # JSON responses send nothing until the tool returns, like the downstream
    # server that exposed the HTTP read-timeout failure.
    server.run(transport="streamable-http", host="127.0.0.1", port=int(sys.argv[1]), json_response=True)
