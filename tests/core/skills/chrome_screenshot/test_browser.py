"""Opt-in macOS Chromium checks: set AUSTERE_TEST_CHROME=1 and an absolute PLAYWRIGHT_BROWSERS_PATH."""

import asyncio
import os
import shlex
import struct
import subprocess
import sys
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = [
    pytest.mark.skipif(os.environ.get("AUSTERE_TEST_CHROME") != "1", reason="real Chromium requires explicit opt-in"),
    pytest.mark.skipif(sys.platform != "darwin", reason="process/profile integration baseline is macOS"),
]
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def processes():
    rows = subprocess.check_output(["ps", "-axo", "pid=,ppid=,comm="], text=True).splitlines()
    return {int(p[0]): (int(p[1]), p[2]) for row in rows if len(p := row.split(None, 2)) == 3}


def descendants(rows):
    result = {os.getpid()}
    while True:
        expanded = result | {pid for pid, (parent, _) in rows.items() if parent in result}
        if expanded == result:
            return result - {os.getpid()}
        result = expanded


@pytest.fixture
def observe_browser(screenshot, monkeypatch):
    from playwright.async_api import async_playwright

    cache = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    assert cache and Path(cache).is_absolute(), "set an absolute PLAYWRIGHT_BROWSERS_PATH before opting in"
    before = processes()
    daily = {pid for pid, (_, command) in before.items() if command == CHROME}
    owned = set()
    profiles = set()
    launched = asyncio.Event()

    def factory():
        manager = async_playwright()

        async def start():
            playwright = await manager.start()

            async def launch(**kwargs):
                executable = Path(playwright.chromium.executable_path).resolve()
                assert executable.is_file(), "preinstall the matching Chromium before running browser tests"
                assert executable.is_relative_to(Path(cache).resolve())
                assert kwargs["channel"] == "chromium" and kwargs["chromium_sandbox"] is True
                browser = await playwright.chromium.launch(**kwargs)
                rows = processes()
                owned.update(descendants(rows))
                browser_pid = next(
                    pid for pid in owned if pid in rows and Path(rows[pid][1]).resolve() == executable
                )
                args = shlex.split(subprocess.check_output(["ps", "-p", str(browser_pid), "-o", "args="], text=True))
                assert "--no-sandbox" not in args
                profiles.add(Path(next(arg.split("=", 1)[1] for arg in args if arg.startswith("--user-data-dir="))))
                launched.set()
                return browser

            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))

        return SimpleNamespace(start=start, __aexit__=manager.__aexit__)

    monkeypatch.setattr(screenshot, "playwright_manager", factory)
    original_write = screenshot.write_png

    def write(output, png):
        owned.update(descendants(processes()))
        return original_write(output, png)

    monkeypatch.setattr(screenshot, "write_png", write)
    yield launched
    after = processes()
    assert not (owned & after.keys()), "test browser/driver processes survived cleanup"
    assert all(not profile.exists() for profile in profiles), "temporary profile survived cleanup"
    assert daily <= after.keys(), "a pre-existing Chrome process was closed"


@pytest.fixture
def server(tmp_path):
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    service = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(tmp_path)))
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{service.server_port}"
    service.shutdown()
    service.server_close()
    thread.join(timeout=2)


@pytest.mark.asyncio
async def test_repeated_file_http_animation_screenshots(screenshot, options, tmp_path, server, observe_browser):
    source = Path(options.target)
    source.write_text("""<!doctype html><style>
    body { margin: 0; background: rgb(10, 100, 200); }
    h1 { opacity: 0; transition: opacity 5s; }
    .visible { opacity: 1; }
    </style><h1 id="ready">Ready for screenshot</h1>
    <script>requestAnimationFrame(() => requestAnimationFrame(() => {
      document.querySelector('h1').className='visible';
    }))</script>""")
    for index, target in enumerate((source.as_uri(), server + "/local%20page.html", source.as_uri())):
        options.url = target
        options.wait_selector = "#ready"
        options.output = tmp_path / f"shot-{index}.png"
        started = time.monotonic()
        result = await screenshot.capture(options)
        assert result["status"] == "ok", result
        assert result["image_written"] and result["cleanup_ok"]
        assert time.monotonic() - started < 10
        png = options.output.read_bytes()
        assert png.startswith(screenshot.PNG_SIGNATURE)
        assert struct.unpack(">II", png[16:24]) == (1440, 1000)
        decoded = subprocess.run(
            ["sips", "-s", "format", "png", str(options.output), "--out", str(tmp_path / f"decoded-{index}.png")],
            capture_output=True,
            timeout=5,
        )
        assert decoded.returncode == 0, decoded.stderr


@pytest.mark.asyncio
async def test_navigation_failure_cleanup(screenshot, options, server, observe_browser):
    options.url = server + "/missing.html"
    result = await screenshot.capture(options)
    assert result["stage"] == "navigate" and "404" in result["error"]
    assert result["cleanup_ok"] and not result["image_written"]


@pytest.mark.asyncio
async def test_wait_timeout_cleanup(screenshot, options, observe_browser):
    options.wait_selector = "#never-present"
    options.timeout = 3
    result = await screenshot.capture(options)
    assert result["stage"] == "ready" and "deadline" in result["error"]
    assert result["cleanup_ok"] and not result["image_written"]


@pytest.mark.asyncio
async def test_cancel_cleanup(screenshot, options, observe_browser):
    options.wait_selector = "#never-present"
    task = asyncio.create_task(screenshot.capture(options))
    await asyncio.wait_for(observe_browser.wait(), timeout=10)
    task.cancel()
    result = await task
    assert result["status"] == "error" and "Interrupted" in result["error"]
    assert result["cleanup_ok"] and not result["image_written"]
