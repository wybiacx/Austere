"""单行提示的渲染：app 的结构化提示、日志 warning 与 CLI 致命错误（D56）。"""

from __future__ import annotations

from austere.app.notices import notice
from austere.tui.screens import print_fatal, print_notice, print_warning


def _lines(recording_console) -> list[str]:
    return [line.rstrip() for line in recording_console.export_text().splitlines() if line.strip()]


def test_info_notice_renders_catalog_wording_without_prefix(recording_console):
    print_notice(notice("attach.attached", name="image.png"))

    assert _lines(recording_console) == ["attached: image.png"]


def test_error_notice_uses_the_error_prefix(recording_console):
    print_notice(notice("command.unknown", command="/nope"))

    assert _lines(recording_console) == ["error  unknown command: /nope. type /help for available commands."]


def test_hint_notice_renders_like_info(recording_console):
    print_notice(notice("turn.resume_failed_node"))

    assert _lines(recording_console) == ["Use /resume to retry from the failed node."]


def test_warning_uses_the_warning_prefix(recording_console):
    print_warning("checkpoint write failed")

    assert _lines(recording_console) == ["warning  checkpoint write failed"]


def test_fatal_goes_to_stderr_in_the_error_grammar(capsys):
    print_fatal("prompts.active 'unknown' is not a preset")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "error  prompts.active 'unknown' is not a preset"
