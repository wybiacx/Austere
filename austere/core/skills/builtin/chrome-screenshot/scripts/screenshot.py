#!/usr/bin/env python3
"""Local viewport screenshots with Playwright-managed Chromium."""

import argparse
import asyncio
import ipaddress
import json
import math
import os
import shutil
import signal
import sys
from pathlib import Path
from tempfile import mkdtemp
from urllib.parse import urlsplit
from urllib.request import url2pathname

CLEANUP_SECONDS = 10.0
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
READY_SCRIPT = """async () => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
}"""


class ArgumentError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ArgumentError(message)


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def positive_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be finite and positive")
    return number


def local_target(target):
    path = Path(target).expanduser()
    if path.is_file():
        return path.resolve().as_uri()
    url = urlsplit(target)
    if url.scheme == "file":
        if url.netloc not in ("", "localhost") or url.query or url.fragment:
            raise ArgumentError("file URLs must name a local file without a query or fragment")
        path = Path(url2pathname(url.path))
        if path.is_file():
            return path.resolve().as_uri()
        raise ArgumentError("input file does not exist")
    if url.scheme in ("http", "https"):
        if url.username is not None or url.password is not None:
            raise ArgumentError("URL credentials are not supported")
        # Validate the port before starting Chrome, even though only the host is checked below.
        _ = url.port
        if url.hostname == "localhost":
            return target
        try:
            if ipaddress.ip_address(url.hostname or "").is_loopback:
                return target
        except ValueError:
            pass
        raise ArgumentError("only loopback HTTP(S) targets are supported")
    raise ArgumentError("target must be an existing local file or a loopback HTTP(S) URL")


def arguments(argv=None):
    parser = Parser(description=__doc__)
    parser.add_argument("target", help="Local file/file URL or loopback HTTP(S) URL")
    parser.add_argument("--output", required=True, type=Path, help="New PNG path; its parent must exist")
    parser.add_argument("--width", type=positive_int, default=1440)
    parser.add_argument("--height", type=positive_int, default=1000)
    parser.add_argument(
        "--timeout", type=positive_seconds, default=30, help="Work deadline in seconds; cleanup adds up to 10"
    )
    parser.add_argument("--wait-selector", help="Wait for a visible element before capturing")
    options = parser.parse_args(argv)
    options.url = local_target(options.target)
    options.output = options.output.expanduser().absolute()
    if options.output.suffix.lower() != ".png":
        raise ArgumentError("output must have a .png extension")
    if not options.output.parent.is_dir():
        raise ArgumentError("output parent directory must already exist")
    if options.output.exists() or options.output.is_symlink():
        raise ArgumentError("output already exists; choose a new path")
    return options


def playwright_manager():
    # Keep --help and structured diagnostics usable in an incomplete environment.
    try:
        from playwright.async_api import async_playwright
    except ModuleNotFoundError as exc:
        if exc.name not in ("playwright", "playwright.async_api"):
            raise
        raise RuntimeError(
            "Playwright is missing from this Python environment. Restore Austere's required dependencies "
            "using its package manager (source checkout: uv sync), preserving the installed Austere version. "
            "Use the skill loader's Python interpreter, not system Python."
        ) from exc
    return async_playwright()


def write_png(output, png):
    if not png.startswith(PNG_SIGNATURE):
        raise ValueError("Chrome did not return a PNG screenshot")
    created = False
    try:
        # Exclusive creation also protects a file created after argument validation.
        with output.open("xb") as stream:
            created = True
            stream.write(png)
    except BaseException:
        if created:
            output.unlink()
        raise


async def cleanup(context, browser, manager, config_dir):
    operations = []
    if context is not None:
        operations.append(("context", context.close))
    if browser is not None:
        operations.append(("browser", browser.close))
    if manager is not None:
        operations.append(("driver", lambda: manager.__aexit__(None, None, None)))
    if config_dir is not None:
        operations.append(("config directory", lambda: asyncio.to_thread(shutil.rmtree, config_dir)))
    errors = []
    deadline = asyncio.get_running_loop().time() + CLEANUP_SECONDS
    for index, (name, close) in enumerate(operations):
        # Reserve time for browser/driver cleanup even if context.close hangs.
        budget = max(0.001, (deadline - asyncio.get_running_loop().time()) / (len(operations) - index))
        try:
            await asyncio.wait_for(close(), timeout=budget)
        except (Exception, asyncio.CancelledError) as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
    return errors


async def capture(options):
    result = {
        "status": "error",
        "stage": "dependency",
        "output": str(options.output),
        "image_written": False,
        "cleanup_ok": True,
    }
    manager = browser = context = config_dir = None
    try:
        manager = playwright_manager()
        async with asyncio.timeout(options.timeout):
            result["stage"] = "launch"
            playwright = await manager.start()
            launch_options = {}
            if sys.platform == "linux":
                result["stage"] = "prepare"
                config_dir = mkdtemp(prefix="austere-chromium-config-")
                # Crashpad uses XDG config outside Playwright's isolated browser profile.
                launch_options["env"] = {**os.environ, "XDG_CONFIG_HOME": config_dir}
            result["stage"] = "launch"
            browser = await playwright.chromium.launch(
                channel="chromium",
                headless=True,
                chromium_sandbox=True,
                timeout=options.timeout * 1000,
                **launch_options,
            )
            result["chrome_version"] = browser.version
            context = await browser.new_context(
                viewport={"width": options.width, "height": options.height}, device_scale_factor=1
            )
            page = await context.new_page()
            # One overall deadline owns work; operation defaults must not shorten it.
            page.set_default_timeout(0)
            page.set_default_navigation_timeout(0)
            result["stage"] = "navigate"
            response = await page.goto(options.url, wait_until="load")
            if response is not None and response.status >= 400:
                raise RuntimeError(f"HTTP response status {response.status}")
            result["stage"] = "ready"
            if options.wait_selector:
                await page.locator(options.wait_selector).wait_for(state="visible")
            await page.evaluate(READY_SCRIPT)
            result["stage"] = "screenshot"
            png = await page.screenshot(type="png", animations="disabled", full_page=False, scale="css")
            result["stage"] = "output"
            write_png(options.output, png)
            result["image_written"] = True
            result["width"] = options.width
            result["height"] = options.height
    except asyncio.CancelledError:
        result["error"] = "Interrupted; browser cleanup was requested."
    except TimeoutError:
        result["error"] = f"Work deadline exceeded ({options.timeout:g}s)."
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        errors = await cleanup(context, browser, manager, config_dir)
        if errors:
            result["cleanup_ok"] = False
            result["cleanup_errors"] = errors
            if "error" not in result:
                result["stage"] = "cleanup"
                result["error"] = "Screenshot was written, but browser cleanup did not complete normally."
    if "error" not in result and result["image_written"] and result["cleanup_ok"]:
        result["status"] = "ok"
        result["stage"] = "complete"
    elif result["stage"] == "launch":
        result["hint"] = (
            "Check the launch error for missing Playwright-managed Chromium, system libraries, or sandbox permissions. "
            "If the matching browser is missing, obtain approval and use this Python interpreter to run "
            "-m playwright install chromium --no-shell --no-remove. If the browser exists but system libraries "
            "are missing on supported Linux, provide a manual command using this interpreter: "
            "-m playwright install-deps chromium. Do not execute system installation through tools. "
            "Do not ask for passwords. After the user confirms completion and the failed attempt was cleaned up, "
            "continue the original screenshot task and verify the result. Explicitly set the same persistent absolute "
            "PLAYWRIGHT_BROWSERS_PATH for "
            "every check, install, and capture command, including the manual repair; do not use temporary XDG caches. "
            "On macOS Seatbelt, use approved host execution. Do not disable Chromium sandboxing or fall back to "
            "system Chrome."
        )
    return result


async def run(options):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    installed_handler = False
    try:
        try:
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
            installed_handler = True
        except NotImplementedError:
            pass  # Windows event loops do not expose POSIX signal handlers.
        return await capture(options)
    finally:
        if installed_handler:
            loop.remove_signal_handler(signal.SIGTERM)


def main(argv=None):
    try:
        options = arguments(argv)
    except (ValueError, OSError) as exc:
        print(
            json.dumps(
                {
                    "status": "error",
                    "stage": "arguments",
                    "image_written": False,
                    "cleanup_ok": True,
                    "error": str(exc),
                }
            )
        )
        return 2
    result = asyncio.run(run(options))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
