"""Turn completion words are chosen per turn, the same live and in replay (D50)."""

from __future__ import annotations

import pytest

from austere.core.runtime.event import Event, EventKind
from austere.core.tools.flow.policy import PolicySet
from austere.tui import messages
from austere.tui.adapter import TerminalAdapter
from austere.tui.stream import get_event_stream_state, on_event_v2
from austere.tui.stream.turn import _DONE_WORD_KEYS, _choose_done_word, done_word_key


@pytest.fixture
def stream_state():
    state = get_event_stream_state()
    saved = state.last_done_word
    state.last_done_word = None
    try:
        yield state
    finally:
        state.last_done_word = saved


def _turn_finished(ts: float, run_id: str = "run-1") -> Event:
    return Event(
        run_id=run_id,
        step_id="",
        node_id="",
        kind=EventKind.TURN_FINISHED,
        payload={"duration_ms": 12_000, "outcome": "ok"},
        ts=ts,
    )


def _words() -> list[str]:
    return [messages.text(key) for key in _DONE_WORD_KEYS]


def _marker_word(text: str) -> str:
    line = next(line for line in text.splitlines() if line.startswith("✓"))
    return line.removeprefix("✓ ").split(" · ")[0]


def test_the_same_turn_always_gets_the_same_word(stream_state):
    key = done_word_key(_turn_finished(1_700_000_000.123456))
    first = _choose_done_word(key)
    stream_state.last_done_word = None
    assert _choose_done_word(key) == first
    assert first in _words()


def test_a_word_never_repeats_the_one_just_shown(stream_state):
    key = done_word_key(_turn_finished(42.0))
    word = _choose_done_word(key)
    stream_state.last_done_word = word
    assert _choose_done_word(key) != word


def test_live_and_replay_draw_the_same_word_for_one_turn(recording_console, stream_state):
    event = _turn_finished(1_700_000_123.5)

    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(event)
    frontend._end_turn()
    live = _marker_word(recording_console.export_text(clear=True))

    stream_state.last_done_word = None
    on_event_v2(event)
    replayed = _marker_word(recording_console.export_text())

    assert live == replayed


def test_replay_draws_the_background_clause_the_session_recorded(recording_console, stream_state):
    # D51: the counts ride the persisted event, so the resumed marker says what
    # the live one said instead of claiming the work was done.
    event = _turn_finished(1_700_000_300.0)
    event.payload.update(background_explorations=1, background_commands=2)
    on_event_v2(event)
    line = next(line for line in recording_console.export_text().splitlines() if "12s" in line)
    assert line.startswith("◐ ")
    assert "1 exploration · 2 commands in background" in line


def test_an_older_recording_without_counts_draws_no_clause(recording_console, stream_state):
    on_event_v2(_turn_finished(1_700_000_400.0))
    line = next(line for line in recording_console.export_text().splitlines() if "12s" in line)
    assert line.startswith("✓ ") and "background" not in line
