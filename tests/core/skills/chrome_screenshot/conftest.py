import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "austere/core/skills/builtin/chrome-screenshot/scripts/screenshot.py"


@pytest.fixture
def screenshot():
    spec = importlib.util.spec_from_file_location("chrome_screenshot", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def options(screenshot, tmp_path):
    source = tmp_path / "local page.html"
    source.write_text("<h1>Local screenshot</h1>", encoding="utf-8")
    return screenshot.arguments([str(source), "--output", str(tmp_path / "shot.png")])
