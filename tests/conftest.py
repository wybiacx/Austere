from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_home(monkeypatch, tmp_path_factory):
    # Keep tests from writing default run, settings, or memory data into the real ~/.austere.
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
