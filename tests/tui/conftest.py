"""Shared fixtures for austere/tui tests — recording Rich Console + display reset."""

from __future__ import annotations

import os
from io import StringIO

import pytest

from austere.tui import console as v2_console
from austere.tui import display as v2_display
from austere.tui.stream import reset_event_stream_v2


def pytest_collection_modifyitems(config, items):
    """Skip TUI input tests that require a real Windows console when none is available."""
    if os.name != "nt":
        return
    try:
        from prompt_toolkit.output.win32 import Win32Output

        Win32Output()
    except Exception:
        # These tests create a ReplInputController, which needs a real console.
        _console_tests = {
            "test_controller_binds_expected_keys",
            "test_escape_retracts_last_pending_before_stopping",
            "test_escape_retract_redraw_depends_on_terminal_output",
            "test_accept_handler_queues_and_clears",
            "test_accept_handler_ignores_blank_input",
            "test_next_submission_returns_queued_text",
            "test_next_submission_drains_in_order_and_clears_pending",
            "test_next_submission_reraises_interrupt",
            "test_pending_fragments_render_indented_marker",
            "test_signal_interrupt_keeps_active_set",
            "test_ctrl_c_during_turn_requests_stop_instead_of_interrupt",
            "test_ctrl_d_during_turn_keeps_eof_semantics",
            "test_esc_after_begin_turn_is_honored",
            "test_idle_esc_is_discarded_at_turn_start",
        }
        skip_input = pytest.mark.skip(reason="TUI input tests require a real Windows console")
        for item in items:
            # originalname drops the parametrize id, so parametrized entries still match.
            if item.originalname in _console_tests:
                item.add_marker(skip_input)


@pytest.fixture(autouse=True)
def terminal_environment(monkeypatch):
    # Individual capability tests may override this, but ordinary TUI tests must
    # not inherit the invoking shell's terminal (e.g. TERM=dumb in CI).
    monkeypatch.setenv("TERM", "xterm-256color")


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
    """Make sure event/display state is fresh for every test.

    `reset_event_stream_v2` is the TURN-boundary reset: it deliberately carries
    the transcript tail across, because scrollback outlives a turn. A test does
    not — each one gets its own recording console — so the tail must be cleared
    here too, or one test's blank-less ending becomes the next one's stray
    leading blank.
    """
    reset_event_stream_v2()
    v2_display.reset_display()
    yield
    reset_event_stream_v2()
    v2_display.reset_display()


@pytest.fixture(autouse=True)
def default_theme():
    """`apply_theme` mutates the shared palette; never let a switch outlive its test."""
    from austere.tui.theme import DEFAULT_THEME, apply_theme

    yield
    apply_theme(DEFAULT_THEME)


@pytest.fixture(autouse=True)
def in_memory_input_history(monkeypatch):
    """Keep tests away from the real ~/.austere/input_history file."""
    from prompt_toolkit.history import InMemoryHistory

    monkeypatch.setattr("austere.tui.controls.history.create_input_history", lambda path=None: InMemoryHistory())
    monkeypatch.setattr("austere.tui.controls.input_app.create_input_history", lambda path=None: InMemoryHistory())
    monkeypatch.setattr("austere.tui.adapter.create_input_history", lambda path=None: InMemoryHistory())
