from __future__ import annotations

from types import SimpleNamespace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from austere.app.attachments import AttachmentSpec, PromptSubmission
from austere.core.runtime.event import Event, EventKind
from austere.tui import messages
from austere.tui.controls.completion import _V2_COMMANDS
from austere.tui.controls.input_app import ReplInputController
from austere.tui.screens.banner import _COMMAND_ROWS
from austere.tui.stream import on_event_v2


def _controller(*, active: bool, status: str = "accepted"):
    steered: list[str] = []
    notices: list[tuple[str, bool]] = []

    def steer(text: str):
        steered.append(text)
        return SimpleNamespace(status=status, steer_id=f"id-{len(steered)}")

    with create_app_session(input=DummyInput(), output=DummyOutput()):
        controller = ReplInputController(
            status_row=lambda: [],
            exec_region=lambda: [],
            cycle_approval_mode=lambda: None,
            is_turn_active=lambda: active,
            notify=lambda message, error: notices.append((message, error)),
            steer=steer,
        )
    return controller, steered, notices


def _enter(controller: ReplInputController, text: str) -> bool:
    controller._buffer.text = text
    return controller._accept(controller._buffer)


def _pending_text(controller: ReplInputController) -> str:
    return "".join(text for _style, text in controller._pending_fragments())


def test_steer_during_a_turn_bypasses_the_queue():
    controller, steered, _notices = _controller(active=True)

    assert _enter(controller, "/Steer   also check the tests ") is False

    assert steered == ["also check the tests"]
    assert controller.pending() == []
    assert controller._steers == [("id-1", "also check the tests")]
    assert "also check the tests" in _pending_text(controller)
    controller.steer_landed("id-1")
    assert controller._steers == []


@pytest.mark.parametrize("text", ["late idea", "/tmp/log.txt please check this file", "/clear"])
def test_steer_after_the_turn_closed_becomes_the_next_message(text):
    controller, steered, notices = _controller(active=True, status="closed")

    _enter(controller, f"/steer {text}")

    assert steered == [text]
    # Still wrapped: the REPL's /steer branch sends it as a plain message, so
    # text starting with "/" is never dispatched as a command.
    assert controller.pending() == [f"/steer {text}"]
    assert controller._steers == []
    assert notices == [(messages.text("adapter.steer.closed"), False)]


@pytest.mark.parametrize("separator", ["\n", "\t", "  \n  "])
def test_steer_argument_may_follow_any_whitespace(separator):
    controller, steered, _notices = _controller(active=True)

    _enter(controller, f"/steer{separator}also cover the edge cases\nand the docs")

    assert steered == ["also cover the edge cases\nand the docs"]
    assert controller.pending() == []


def test_steer_prefix_must_be_the_whole_command_word():
    controller, steered, _notices = _controller(active=True)

    _enter(controller, "/steering wheel")

    assert steered == []
    assert controller.pending() == ["/steering wheel"]


def test_idle_steer_is_queued_as_a_command():
    controller, steered, _notices = _controller(active=False)

    _enter(controller, "/steer do it")

    assert steered == []
    assert controller.pending() == ["/steer do it"]


def test_steer_rejects_attachments_and_keeps_the_draft():
    controller, steered, notices = _controller(active=True)
    controller._draft_attachments["[image #1]"] = AttachmentSpec(path="/tmp/x.png")

    assert _enter(controller, "/steer look at [image #1]") is True

    assert steered == []
    assert controller._draft_attachments
    assert notices == [(messages.text("adapter.steer.attachments"), True)]


def test_steer_without_text_shows_usage():
    controller, steered, notices = _controller(active=True)

    _enter(controller, "/steer   ")

    assert steered == []
    assert controller.pending() == []
    assert notices == [(messages.text("adapter.steer.usage"), True)]


def test_restore_puts_unsent_steer_before_the_current_draft():
    controller, _steered, _notices = _controller(active=True)
    _enter(controller, "/steer first")
    controller._buffer.text = "half typed"

    controller.restore_steers(["first", "second"])

    assert controller._buffer.text == "/steer first\nsecond\nhalf typed"
    assert controller._steers == []
    # Restoring is a draft edit, not a submission.
    assert controller.pending() == []
    assert not controller._item_event.is_set()
    controller._buffer.text = ""
    controller.restore_steers(["only"])
    assert controller._buffer.text == "/steer only"


def test_restored_steer_keeps_the_drafts_pasted_image_bound_when_idle():
    controller, steered, _notices = _controller(active=False)
    spec = AttachmentSpec(path="/tmp/x.png")
    controller._draft_attachments["[image #1]"] = spec
    controller._buffer.text = "look at [image #1]"

    controller.restore_steers(["first"])
    assert controller._accept(controller._buffer) is False

    assert steered == []
    # The REPL's /steer branch sends this as one plain message with the image.
    assert controller._pending == [PromptSubmission(text="/steer first\nlook at [image #1]", attachments=(spec,))]


@pytest.mark.parametrize("active", [False, True])
def test_restored_steer_starting_with_slash_is_never_a_command(active):
    from austere.app.repl import _is_repl_command

    controller, steered, _notices = _controller(active=active)
    controller.restore_steers(["/clear the earlier conclusions; analyse again"])

    assert controller._accept(controller._buffer) is False

    if active:
        # A turn is running again: the restored text becomes its steer.
        assert steered == ["/clear the earlier conclusions; analyse again"]
        assert controller.pending() == []
    else:
        # Idle: queued still wrapped, so the REPL's /steer branch sends the
        # text as a plain message instead of dispatching /clear.
        [queued] = controller.pending()
        assert queued == "/steer /clear the earlier conclusions; analyse again"
        assert _is_repl_command(queued) and queued.split()[0] == "/steer"


def test_live_steer_event_renders_a_labeled_user_message(recording_console):
    on_event_v2(
        Event(
            run_id="r",
            step_id="",
            node_id="",
            kind=EventKind.USER_STEERED,
            payload={"steer_id": "x", "text": "also profile it"},
        )
    )

    out = recording_console.export_text()
    assert "steer also profile it" in out
    # Malformed payloads render nothing instead of crashing.
    on_event_v2(Event(run_id="r", step_id="", node_id="", kind=EventKind.USER_STEERED, payload={}))
    assert recording_console.export_text() == ""


def test_help_and_completion_list_steer():
    assert "/steer" in _V2_COMMANDS
    assert ("/steer <text>", "steer") in _COMMAND_ROWS
    assert messages.text("screens.help.steer")


def test_prompt_submission_is_unchanged_for_plain_input():
    controller, steered, _notices = _controller(active=True)

    _enter(controller, "steer the ship")

    assert steered == []
    assert controller._pending == [PromptSubmission(text="steer the ship")]
