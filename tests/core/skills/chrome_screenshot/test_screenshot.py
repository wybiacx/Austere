import asyncio
import json
import nturl2path
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest


@pytest.fixture(params=["linux", "darwin", "win32"])
def browser_api(screenshot, monkeypatch, request):
    monkeypatch.setattr(screenshot, "sys", SimpleNamespace(platform=request.param))
    page = SimpleNamespace(
        set_default_timeout=Mock(),
        set_default_navigation_timeout=Mock(),
        goto=AsyncMock(return_value=None),
        locator=Mock(return_value=SimpleNamespace(wait_for=AsyncMock())),
        evaluate=AsyncMock(),
        screenshot=AsyncMock(return_value=screenshot.PNG_SIGNATURE + b"test"),
    )
    context = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock())
    browser = SimpleNamespace(version="test-chrome", new_context=AsyncMock(return_value=context), close=AsyncMock())
    chromium = SimpleNamespace(launch=AsyncMock(return_value=browser))
    manager = SimpleNamespace(start=AsyncMock(return_value=SimpleNamespace(chromium=chromium)), __aexit__=AsyncMock())
    monkeypatch.setattr(screenshot, "playwright_manager", lambda: manager)
    return SimpleNamespace(
        page=page, context=context, browser=browser, chromium=chromium, manager=manager, platform=request.param
    )


def assert_config_removed(api):
    if api.platform == "linux":
        assert not Path(api.chromium.launch.call_args.kwargs["env"]["XDG_CONFIG_HOME"]).exists()


def assert_launched(api):
    expected = dict(channel="chromium", headless=True, chromium_sandbox=True, timeout=30000)
    if api.platform == "linux":
        config_dir = api.chromium.launch.call_args.kwargs["env"]["XDG_CONFIG_HOME"]
        assert Path(config_dir).is_absolute()
        expected["env"] = {**os.environ, "XDG_CONFIG_HOME": config_dir}
        assert_config_removed(api)
    api.chromium.launch.assert_awaited_once_with(**expected)


def assert_closed(api):
    api.context.close.assert_awaited_once_with()
    api.browser.close.assert_awaited_once_with()
    api.manager.__aexit__.assert_awaited_once_with(None, None, None)
    assert_config_removed(api)


@pytest.mark.asyncio
async def test_capture_uses_isolated_sandboxed_chrome_and_readiness(screenshot, options, browser_api):
    options.wait_selector = "#ready"
    api = browser_api
    order = []
    api.page.goto.side_effect = lambda *a, **kw: order.append("navigate")
    api.page.locator.return_value.wait_for.side_effect = lambda **kw: order.append("selector")
    api.page.evaluate.side_effect = lambda *a: order.append("fonts_and_frames")

    async def png(**kwargs):
        order.append("screenshot")
        return screenshot.PNG_SIGNATURE + b"test"

    api.page.screenshot.side_effect = png
    result = await screenshot.capture(options)
    assert result == {
        "status": "ok",
        "stage": "complete",
        "output": str(options.output),
        "image_written": True,
        "cleanup_ok": True,
        "chrome_version": "test-chrome",
        "width": 1440,
        "height": 1000,
    }
    assert options.output.read_bytes().startswith(screenshot.PNG_SIGNATURE)
    assert_launched(api)
    api.browser.new_context.assert_awaited_once_with(viewport={"width": 1440, "height": 1000}, device_scale_factor=1)
    api.page.goto.assert_awaited_once_with(options.url, wait_until="load")
    api.page.set_default_timeout.assert_called_once_with(0)
    api.page.set_default_navigation_timeout.assert_called_once_with(0)
    api.page.locator.assert_called_once_with("#ready")
    api.page.locator.return_value.wait_for.assert_awaited_once_with(state="visible")
    api.page.evaluate.assert_awaited_once_with(screenshot.READY_SCRIPT)
    api.page.screenshot.assert_awaited_once_with(type="png", animations="disabled", full_page=False, scale="css")
    assert order == ["navigate", "selector", "fonts_and_frames", "screenshot"]
    assert_closed(api)


@pytest.mark.asyncio
@pytest.mark.parametrize("config_setting", [None, "", "custom"])
async def test_config_environment_is_browser_local(
    screenshot, options, browser_api, monkeypatch, tmp_path, config_setting
):
    original_config = tmp_path / "original-config"
    original_config.mkdir()
    marker = original_config / "keep.txt"
    marker.write_text("user configuration", encoding="utf-8")
    if config_setting is None:
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(original_config) if config_setting else "")
    for name in ("XDG_CACHE_HOME", "XDG_DATA_HOME", "PLAYWRIGHT_BROWSERS_PATH"):
        monkeypatch.setenv(name, str(tmp_path / name))
    before = dict(os.environ)
    create_config = Mock(wraps=screenshot.mkdtemp)
    monkeypatch.setattr(screenshot, "mkdtemp", create_config)
    directories = []
    order = []

    async def launch(**kwargs):
        assert dict(os.environ) == before
        order.append("launch")
        if browser_api.platform == "linux":
            directory = Path(kwargs["env"]["XDG_CONFIG_HOME"])
            assert directory.is_absolute() and directory.is_dir()
            assert directory != original_config
            assert kwargs["env"] == {**before, "XDG_CONFIG_HOME": str(directory)}
            (directory / "browser-state").write_text("temporary", encoding="utf-8")
            directories.append(directory)
        else:
            assert "env" not in kwargs
        return browser_api.browser

    def closing(name):
        def close(*args):
            order.append(name)
            if directories:
                assert directories[-1].is_dir()

        return close

    browser_api.chromium.launch.side_effect = launch
    browser_api.context.close.side_effect = closing("context")
    browser_api.browser.close.side_effect = closing("browser")
    browser_api.manager.__aexit__.side_effect = closing("driver")
    for index in range(2):
        options.output = tmp_path / f"capture-{index}.png"
        result = await screenshot.capture(options)
        assert result["status"] == "ok" and result["cleanup_ok"]
        assert dict(os.environ) == before
        assert all(not directory.exists() for directory in directories)
    assert order == ["launch", "context", "browser", "driver"] * 2
    assert marker.read_text(encoding="utf-8") == "user configuration"
    assert list(original_config.iterdir()) == [marker]
    if browser_api.platform == "linux":
        assert len(directories) == len(set(directories)) == create_config.call_count == 2
    else:
        create_config.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("browser_api", ["linux"], indirect=True)
async def test_config_creation_failure_closes_driver(screenshot, options, browser_api, monkeypatch):
    monkeypatch.setattr(screenshot, "mkdtemp", Mock(side_effect=PermissionError("config creation denied")))
    result = await screenshot.capture(options)
    assert result["status"] == "error" and result["stage"] == "prepare"
    assert "config creation denied" in result["error"] and "hint" not in result
    assert result["cleanup_ok"] and not result["image_written"]
    assert not options.output.exists()
    browser_api.chromium.launch.assert_not_awaited()
    browser_api.manager.__aexit__.assert_awaited_once_with(None, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("browser_api", ["linux"], indirect=True)
@pytest.mark.parametrize("work_failure", [False, True])
async def test_config_cleanup_failure_is_reported(screenshot, options, browser_api, monkeypatch, work_failure):
    remove = Mock(side_effect=PermissionError("config cleanup denied"))
    monkeypatch.setattr(screenshot, "shutil", SimpleNamespace(rmtree=remove))
    if work_failure:
        browser_api.page.goto.side_effect = RuntimeError("navigation failed")
    try:
        result = await screenshot.capture(options)
        directory = Path(browser_api.chromium.launch.call_args.kwargs["env"]["XDG_CONFIG_HOME"])
        assert directory.is_dir()
        assert result["status"] == "error" and not result["cleanup_ok"]
        assert result["image_written"] is (not work_failure)
        assert options.output.exists() is (not work_failure)
        assert result["cleanup_errors"] == ["config directory: PermissionError: config cleanup denied"]
        assert result["stage"] == ("navigate" if work_failure else "cleanup")
        if work_failure:
            assert result["error"] == "RuntimeError: navigation failed"
        remove.assert_called_once_with(str(directory))
        browser_api.context.close.assert_awaited_once()
        browser_api.browser.close.assert_awaited_once()
        browser_api.manager.__aexit__.assert_awaited_once()
    finally:
        if browser_api.chromium.launch.called:
            shutil.rmtree(browser_api.chromium.launch.call_args.kwargs["env"]["XDG_CONFIG_HOME"])


@pytest.mark.asyncio
@pytest.mark.parametrize("browser_api", ["linux"], indirect=True)
async def test_config_cleanup_timeout_is_not_success(screenshot, options, browser_api, monkeypatch):
    release = threading.Event()
    finished = threading.Event()

    def blocked_remove(directory):
        try:
            release.wait(timeout=5)
            shutil.rmtree(directory)
        finally:
            finished.set()

    monkeypatch.setattr(screenshot, "shutil", SimpleNamespace(rmtree=blocked_remove))
    monkeypatch.setattr(screenshot, "CLEANUP_SECONDS", 0.05)
    try:
        result = await asyncio.wait_for(screenshot.capture(options), timeout=1)
        assert result["status"] == "error" and result["stage"] == "cleanup"
        assert result["image_written"] and not result["cleanup_ok"]
        assert result["cleanup_errors"] == ["config directory: TimeoutError: "]
        assert not finished.is_set()
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 2)
    assert_closed(browser_api)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation,stage", [("goto", "navigate"), ("evaluate", "ready"), ("screenshot", "screenshot")])
async def test_failure_still_closes_all_resources(screenshot, options, browser_api, operation, stage):
    getattr(browser_api.page, operation).side_effect = RuntimeError("test failure")
    result = await screenshot.capture(options)
    assert result["status"] == "error" and result["stage"] == stage
    assert result["cleanup_ok"] and not result["image_written"]
    assert not options.output.exists()
    assert_closed(browser_api)


@pytest.mark.asyncio
async def test_navigation_http_error_is_not_a_successful_screenshot(screenshot, options, browser_api):
    browser_api.page.goto.return_value = SimpleNamespace(status=404)
    result = await screenshot.capture(options)
    assert result["stage"] == "navigate" and "404" in result["error"]
    browser_api.page.screenshot.assert_not_awaited()
    assert_closed(browser_api)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        "Executable doesn't exist",
        "Missing system library",
        "error while loading shared libraries: libatk-1.0.so.0: cannot open shared object file",
        "Sandbox denied",
        "chrome_crashpad_handler: --database is required",
    ],
)
async def test_launch_failure_cleans_driver_without_retry(screenshot, options, browser_api, monkeypatch, error):
    install = Mock(side_effect=AssertionError("capture must not install a browser"))
    monkeypatch.setattr(subprocess, "run", install)
    monkeypatch.setattr(subprocess, "Popen", install)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", install)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", install)
    browser_api.chromium.launch.side_effect = RuntimeError(error)
    result = await screenshot.capture(options)
    assert result["stage"] == "launch" and not result["image_written"]
    assert error in result["error"] and result["cleanup_ok"]
    assert "-m playwright install chromium --no-shell --no-remove" in result["hint"]
    assert "approval" in result["hint"] and "system libraries" in result["hint"]
    assert "supported Linux" in result["hint"]
    assert "--with-deps" not in result["hint"]
    assert "-m playwright install-deps chromium" in result["hint"]
    assert "manual command" in result["hint"]
    assert "Do not execute system installation through tools" in result["hint"]
    assert "user confirms completion" in result["hint"]
    assert "continue the original screenshot task" in result["hint"]
    assert "persistent absolute" in result["hint"] and "PLAYWRIGHT_BROWSERS_PATH" in result["hint"]
    assert "every check, install, and capture command" in result["hint"]
    assert_launched(browser_api)
    browser_api.browser.close.assert_not_awaited()
    browser_api.manager.__aexit__.assert_awaited_once()
    install.assert_not_called()


@pytest.mark.asyncio
async def test_partial_driver_start_is_cleaned(screenshot, options, browser_api):
    browser_api.manager.start.side_effect = RuntimeError("driver startup failed")
    result = await screenshot.capture(options)
    assert result["stage"] == "launch" and result["cleanup_ok"]
    browser_api.manager.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
async def test_work_deadline_is_separate_from_cleanup(screenshot, options, browser_api):
    options.timeout = 0.02

    async def never(*args):
        await asyncio.Event().wait()

    browser_api.page.evaluate.side_effect = never
    result = await screenshot.capture(options)
    assert result["stage"] == "ready" and "deadline" in result["error"]
    assert result["cleanup_ok"]
    assert_closed(browser_api)


@pytest.mark.asyncio
async def test_cancellation_closes_owned_resources(screenshot, options, browser_api):
    ready = asyncio.Event()

    async def block(*args):
        ready.set()
        await asyncio.Event().wait()

    browser_api.page.evaluate.side_effect = block
    task = asyncio.create_task(screenshot.capture(options))
    await asyncio.wait_for(ready.wait(), timeout=1)
    task.cancel()
    result = await task
    assert result["status"] == "error" and "Interrupted" in result["error"]
    assert result["cleanup_ok"] and not result["image_written"]
    assert_closed(browser_api)


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["context", "browser", "manager"])
async def test_written_image_with_close_failure_is_not_success(screenshot, options, browser_api, owner):
    closer = browser_api.manager.__aexit__ if owner == "manager" else getattr(browser_api, owner).close
    closer.side_effect = RuntimeError("close failed")
    result = await screenshot.capture(options)
    assert options.output.exists() and result["image_written"]
    assert result["status"] == "error" and result["stage"] == "cleanup"
    assert not result["cleanup_ok"] and "close failed" in result["cleanup_errors"][0]
    assert_closed(browser_api)


@pytest.mark.asyncio
async def test_stuck_context_reserves_time_for_browser_and_driver(screenshot, options, browser_api, monkeypatch):
    monkeypatch.setattr(screenshot, "CLEANUP_SECONDS", 0.06)

    async def stuck():
        await asyncio.Event().wait()

    browser_api.context.close.side_effect = stuck
    result = await asyncio.wait_for(screenshot.capture(options), timeout=1)
    assert result["stage"] == "cleanup" and not result["cleanup_ok"]
    assert "TimeoutError" in result["cleanup_errors"][0]
    assert_closed(browser_api)


@pytest.mark.asyncio
async def test_racing_output_is_not_overwritten(screenshot, options, browser_api):
    options.output.write_bytes(b"user work")
    result = await screenshot.capture(options)
    assert result["stage"] == "output" and not result["image_written"]
    assert options.output.read_bytes() == b"user work"
    assert_closed(browser_api)


def test_write_failure_removes_only_new_partial_image(screenshot, tmp_path):
    output = MagicMock()
    stream = output.open.return_value.__enter__.return_value
    stream.write.side_effect = OSError("disk full")
    with pytest.raises(OSError, match="disk full"):
        screenshot.write_png(output, screenshot.PNG_SIGNATURE)
    output.unlink.assert_called_once()
    real = tmp_path / "existing.png"
    real.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        screenshot.write_png(real, screenshot.PNG_SIGNATURE)
    assert real.read_bytes() == b"existing"


def test_invalid_png_never_creates_output(screenshot, tmp_path):
    output = tmp_path / "bad.png"
    with pytest.raises(ValueError, match="PNG"):
        screenshot.write_png(output, b"not a png")
    assert not output.exists()


@pytest.mark.parametrize("target", ["http://localhost:3000/", "https://127.0.0.1/a", "http://[::1]:8000/"])
def test_loopback_urls(screenshot, target):
    assert screenshot.local_target(target) == target


@pytest.mark.parametrize("filename", ["page with # spaces.html", "page%20name.html"])
def test_local_paths_and_file_urls_with_spaces(screenshot, tmp_path, filename):
    source = tmp_path / filename
    source.write_text("test")
    assert screenshot.local_target(str(source)) == source.as_uri()
    assert screenshot.local_target(source.as_uri()) == source.as_uri()


@pytest.mark.parametrize("filename", ["page.html", "page name.html", "page%20name.html"])
def test_windows_drive_file_urls(screenshot, monkeypatch, filename):
    expected = PureWindowsPath("C:/project") / filename

    # Model Windows filesystem lookup without requiring a Windows test host.
    class WindowsPath(PureWindowsPath):
        def expanduser(self):
            return self

        def is_file(self):
            return self == expected

        def resolve(self):
            return self

    monkeypatch.setattr(screenshot, "Path", WindowsPath)
    monkeypatch.setattr(screenshot, "url2pathname", nturl2path.url2pathname)
    assert screenshot.local_target(expected.as_uri()) == expected.as_uri()


@pytest.mark.parametrize(
    "target",
    [
        "https://example.com/",
        "http://localhost.example.com/",
        "http://127.0.0.1:99999/",
        "http://user:password@localhost/",
        "file://remote/tmp/a.html",
        "file:///missing.html",
        "data:text/html,test",
        "missing.html",
    ],
)
def test_unsupported_targets_fail_before_launch(screenshot, target):
    with pytest.raises(ValueError):
        screenshot.local_target(target)


@pytest.mark.parametrize(
    "extra",
    [
        ["--width", "0"],
        ["--height", "-1"],
        ["--timeout", "0"],
        ["--timeout", "nan"],
        ["--timeout", "inf"],
        ["--width", "bad"],
        ["--timeout", "bad"],
    ],
)
def test_invalid_numbers(screenshot, options, extra):
    with pytest.raises(ValueError):
        screenshot.arguments([options.target, "--output", str(options.output), *extra])


@pytest.mark.parametrize("kind", ["existing", "symlink", "directory", "missing_parent", "not_png"])
def test_output_preflight(screenshot, options, tmp_path, kind, create_symlink):
    output = options.output
    if kind == "existing":
        output.write_text("existing")
    elif kind == "symlink":
        create_symlink(output, tmp_path / "missing-target")
    elif kind == "directory":
        output.mkdir()
    elif kind == "missing_parent":
        output = tmp_path / "missing" / "out.png"
    else:
        output = tmp_path / "out.jpg"
    with pytest.raises(ValueError):
        screenshot.arguments([options.target, "--output", str(output)])


def test_portable_help_and_missing_dependency(screenshot, options, tmp_path):
    copied = tmp_path / "portable screenshot.py"
    shutil.copyfile(screenshot.__file__, copied)

    def run(*args):
        return subprocess.run(
            [sys.executable, "-I", "-S", str(copied), *args], cwd=tmp_path, capture_output=True, text=True, timeout=10
        )

    result = run("--help")
    assert result.returncode == 0 and "--wait-selector" in result.stdout
    result = run(options.target, "--output", str(options.output))
    data = json.loads(result.stdout)
    assert result.returncode == 1 and data["stage"] == "dependency"
    assert "required dependencies" in data["error"] and "uv sync" in data["error"] and data["cleanup_ok"]
    assert not data["image_written"] and not options.output.exists()


def test_main_returns_nonzero_for_cleanup_failure(screenshot, options, browser_api, capsys):
    browser_api.browser.close.side_effect = RuntimeError("close failed")
    assert screenshot.main([options.target, "--output", str(options.output)]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["image_written"] and not data["cleanup_ok"]


def test_main_argument_error_is_json(screenshot, capsys):
    assert screenshot.main([]) == 2
    data = json.loads(capsys.readouterr().out)
    assert data["stage"] == "arguments" and not data["image_written"]
