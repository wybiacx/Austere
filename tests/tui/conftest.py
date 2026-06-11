"""Shared fixtures for austere/tui tests — recording Rich Console + display reset."""

from __future__ import annotations

from io import StringIO

import pytest

from austere.tui import console as v2_console
from austere.tui import display as v2_display


@pytest.fixture
def recording_console() -> v2_console.AustereConsole:
    """Install a recording Console as the v2 singleton; reset on teardown."""
    console = v2_console.create_console(
        file=StringIO(),
        width=100,
        force_terminal=False,
        record=True,
        highlight=False,
    )
    v2_console.set_console(console)
    yield console
    v2_console.reset_console()


@pytest.fixture(autouse=True)
def reset_v2_display():
    """Make sure DisplayManager singleton is fresh for every test."""
    v2_display.reset_display()
    yield
    v2_display.reset_display()
