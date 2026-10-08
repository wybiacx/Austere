"""Opt-in Linux XDG regression: use a prepared, absolute PLAYWRIGHT_BROWSERS_PATH."""

import json
import os
import shlex
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell.sandbox import SandboxSpec, select_backend
from tests.helpers.shell_sandbox import requires_sandbox

pytestmark = [
    pytest.mark.skipif(os.environ.get("AUSTERE_TEST_CHROME") != "1", reason="real Chromium requires explicit opt-in"),
    pytest.mark.skipif(sys.platform != "linux", reason="Linux XDG configuration regression"),
    requires_sandbox,
]

CAPTURE = """
import errno
import importlib.util
import os
import sys
from pathlib import Path

script, source, output, outcome = sys.argv[1:]
original_config = Path.home() / '.config'
probe = original_config / 'write-probe'
try:
    probe.write_text('must not be writable', encoding='utf-8')
except OSError as exc:
    assert exc.errno in (errno.EROFS, errno.EACCES), exc
else:
    probe.unlink()
    raise AssertionError('test HOME config must actually be read-only')

spec = importlib.util.spec_from_file_location('screenshot', script)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
create = module.mkdtemp
directories = []
before = dict(os.environ)

def track_config(**kwargs):
    directory = Path(create(**kwargs))
    assert directory.is_absolute() and directory.is_dir()
    assert directory.parent == Path(os.environ['TMPDIR'])
    assert not Path(os.environ['PLAYWRIGHT_BROWSERS_PATH']).is_relative_to(directory)
    directories.append(directory)
    return str(directory)

module.mkdtemp = track_config
args = [source, '--output', output, '--width', '640', '--height', '480']
if outcome == 'timeout':
    args += ['--wait-selector', '#never-ready', '--timeout', '3']
code = module.main(args)
assert len(directories) == 1 and not directories[0].exists()
assert dict(os.environ) == before
assert (original_config / 'keep.txt').read_text(encoding='utf-8') == 'user configuration'
sys.exit(code)
"""


@pytest.fixture
def browser_runtime():
    # Chromium's Unix socket path cannot fit under pytest's nested temporary paths.
    with TemporaryDirectory(prefix="cs-", dir="/tmp") as directory:
        yield Path(directory)


@pytest.mark.parametrize("config_setting", [None, "explicit"])
@pytest.mark.parametrize("outcome", ["success", "timeout"])
def test_capture_with_readonly_config(screenshot, tmp_path, browser_runtime, config_setting, outcome):
    cache = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    assert cache and Path(cache).is_absolute(), "set an absolute PLAYWRIGHT_BROWSERS_PATH before opting in"
    home = tmp_path / "home"
    config = home / ".config"
    config.mkdir(parents=True)
    marker = config / "keep.txt"
    marker.write_text("user configuration", encoding="utf-8")
    source = tmp_path / "local page.html"
    source.write_text("<h1>Linux screenshot</h1>", encoding="utf-8")
    output = tmp_path / "screenshot.png"
    env = bash_server._build_env(str(tmp_path), sandbox=True, runtime_dir=str(browser_runtime))
    env.update(HOME=str(home), PLAYWRIGHT_BROWSERS_PATH=cache)
    if config_setting is None:
        env.pop("XDG_CONFIG_HOME", None)
    else:
        env["XDG_CONFIG_HOME"] = str(config)
    backend = select_backend()
    assert backend is not None
    command = shlex.join([sys.executable, "-c", CAPTURE, screenshot.__file__, str(source), str(output), outcome])
    wrapped = backend.wrap_command(
        command, SandboxSpec(writable_roots=(str(tmp_path),), readonly_subpaths=(str(home),))
    )
    completed = subprocess.run(
        ["bash", "-c", wrapped], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=45
    )
    assert completed.returncode == (0 if outcome == "success" else 1), completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["cleanup_ok"], result
    if outcome == "success":
        assert result["status"] == "ok" and result["image_written"], result
        png = output.read_bytes()
        assert png.startswith(screenshot.PNG_SIGNATURE)
        assert struct.unpack(">II", png[16:24]) == (640, 480)
    else:
        assert result["stage"] == "ready" and "deadline" in result["error"], result
        assert not result["image_written"] and not output.exists()
    assert list(config.iterdir()) == [marker]
    assert marker.read_text(encoding="utf-8") == "user configuration"
