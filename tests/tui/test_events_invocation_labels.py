from __future__ import annotations

from austere.core.runtime.event import EventKind
from austere.tui.stream import on_event_v2
from austere.tui.stream import paths as paths_module
from austere.tui.stream import read_batch as read_batch_module
from austere.tui.stream.state import _ReadOnlyToolCall
from tests.helpers.tui_events import _event


def test_tool_invocation_unknown_names_target_file(recording_console):
    # A crashed auto-approved write drops its call block; the unknown-after-crash
    # line must still name which file may be partially written.
    on_event_v2(
        _event(
            EventKind.TOOL_INVOCATION_UNKNOWN,
            node_id="tools",
            name="write_file",
            arguments={"file_path": "/ws/important.py", "content": "x" * 999},
            risk="writes_fs",
            reason="tool may have executed, but the result was not persisted before the crash",
        )
    )
    out = recording_console.export_text()
    assert "Write · /ws/important.py · unknown after crash · writes_fs" in out
    assert "retried" in out
    # The full content is not dumped into the audit line.
    assert "xxxx" not in out


def test_tool_invocation_unknown_names_command_for_shell(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_INVOCATION_UNKNOWN,
            node_id="tools",
            name="bash",
            arguments={"command": "rm -rf build && make"},
            risk="runs_code",
            reason="tool may have executed, but the result was not persisted before the crash",
        )
    )
    out = recording_console.export_text()
    assert "Bash · rm -rf build && make · unknown after crash · runs_code" in out


def test_tool_invocation_unknown_without_arguments_stays_bare(recording_console):
    # Legacy events with no arguments still render (no identifier segment).
    on_event_v2(
        _event(
            EventKind.TOOL_INVOCATION_UNKNOWN,
            node_id="tools",
            name="write_file",
            risk="writes_fs",
            reason="tool result is unknown",
        )
    )
    out = recording_console.export_text()
    assert "Write · unknown after crash · writes_fs" in out


def test_read_only_current_line_prefers_display_arguments():
    # The live overlay's detail line prefers display_arguments (e.g. an
    # austere:// resource URI) over the raw on-disk path.
    entry = _ReadOnlyToolCall(
        name="read_file",
        arguments={"file_path": "/tmp/runs/run_1/tool_outputs/bash-output.txt"},
        display_arguments={"file_path": "austere://tool-output/bash-output.txt"},
    )
    line = read_batch_module._read_only_current_line(entry)
    assert "austere://tool-output/" in line
    assert "bash-output.txt" in line
    assert "/tmp/runs/run_1/tool_outputs" not in line


def test_read_only_current_line_relativizes_root_under_cwd(monkeypatch):
    # The overlay detail line relativizes an absolute root against cwd.
    monkeypatch.setattr("austere.tui.stream.paths.os.getcwd", lambda: "/repo")
    entry = _ReadOnlyToolCall(name="read_file", arguments={"file_path": "/repo/src/a.py"}, display_arguments={})
    line = read_batch_module._read_only_current_line(entry)
    assert line == "Reading · src/ · a.py"
    assert "/repo" not in line


def test_shorten_display_path_does_not_match_sibling_prefix(monkeypatch):
    monkeypatch.setattr("austere.tui.stream.paths.os.getcwd", lambda: "/repo")

    assert paths_module._shorten_display_path("/repo2/src/a.py") == "/repo2/src/a.py"


def test_shorten_display_path_relativizes_windows_drive_paths(monkeypatch):
    monkeypatch.setattr("austere.tui.stream.paths.os.sep", "\\")
    monkeypatch.setattr("austere.tui.stream.paths.os.altsep", "/")
    monkeypatch.setattr("austere.tui.stream.paths.os.getcwd", lambda: r"C:\repo")

    assert paths_module._shorten_display_path(r"C:\repo\src\a.py") == "src/a.py"


def test_shorten_display_path_relativizes_mixed_windows_separators(monkeypatch):
    monkeypatch.setattr("austere.tui.stream.paths.os.sep", "\\")
    monkeypatch.setattr("austere.tui.stream.paths.os.altsep", "/")
    monkeypatch.setattr("austere.tui.stream.paths.os.getcwd", lambda: r"C:\repo")

    assert paths_module._shorten_display_path("C:/repo/src/a.py") == "src/a.py"


def test_shorten_display_path_relativizes_home(monkeypatch):
    monkeypatch.setattr("austere.tui.stream.paths.os.getcwd", lambda: "/work")
    monkeypatch.setattr(
        "austere.tui.stream.paths.os_path.expanduser",
        lambda value: "/home/me" if value == "~" else value,
    )

    assert paths_module._shorten_display_path("/home/me/src/a.py") == "~/src/a.py"
    assert paths_module._shorten_display_path("/home/me") == "~"


def test_read_only_current_line_normalizes_windows_display_separators(monkeypatch):
    monkeypatch.setattr("austere.tui.stream.paths.os.sep", "\\")
    monkeypatch.setattr("austere.tui.stream.paths.os.altsep", "/")
    monkeypatch.setattr("austere.tui.stream.paths.os.getcwd", lambda: r"C:\repo")
    entry = _ReadOnlyToolCall(
        name="read_file", arguments={"file_path": r"C:\repo\austere\tui\events.py"}, display_arguments={}
    )
    line = read_batch_module._read_only_current_line(entry)
    assert line == "Reading · austere/tui/ · events.py"
    assert "\\" not in line


def test_relative_display_suffix_uses_platform_separators(monkeypatch):
    monkeypatch.setattr("austere.tui.stream.paths.os.sep", "/")
    monkeypatch.setattr("austere.tui.stream.paths.os.altsep", None)

    assert paths_module._relative_display_suffix(r"/repo\secret", "/repo") is None


def test_shorten_display_path_preserves_root_cwd(monkeypatch):
    monkeypatch.setattr("austere.tui.stream.paths.os.getcwd", lambda: "/")

    assert paths_module._shorten_display_path("/") == "."


def test_split_display_path_keeps_root_parent():
    assert paths_module._split_display_path("/") == ("/", "")
    assert paths_module._split_display_path("/foo") == ("/", "foo")
    assert paths_module._split_display_path("/a/b") == ("/a", "b")
    assert paths_module._split_display_path("foo") == ("", "foo")
