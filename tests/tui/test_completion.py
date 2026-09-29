from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from austere.tui.controls.completion import V2CommandCompleter


def test_delayed_automatic_completion_does_not_open_menu_after_submission():
    # Buffer's async completer reads the document when it runs, not when the
    # keystroke scheduled it; a fast submit can have reset the buffer by then.
    assert list(V2CommandCompleter().get_completions(Document(""), CompleteEvent(text_inserted=True))) == []


def test_explicit_completion_on_empty_input_still_lists_commands():
    options = list(V2CommandCompleter().get_completions(Document(""), CompleteEvent(completion_requested=True)))
    assert "/help" in [option.text for option in options]
