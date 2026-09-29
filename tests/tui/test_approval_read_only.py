from __future__ import annotations

import pytest

from austere.core.runtime.event import EventKind
from austere.tui import adapter as v2_adapter
from austere.tui.stream import flush_event_stream_v2, on_event_v2
from tests.helpers.tui_approval import _frontend, _invocation, _TtyStdin
from tests.helpers.tui_events import _event

_READS = [
    ("read_file", {"file_path": "/outside/shot.png"}),
    ("file_info", {"file_path": "/outside/file.txt"}),
    ("list_directory", {"path": "/outside"}),
    ("find_files", {"path": "/outside", "include": "*.py"}),
    ("grep", {"path": "/outside", "pattern": "needle"}),
    ("rg", {"path": "/outside", "pattern": "needle"}),
    ("git_status", {"repo_path": "/outside/repo"}),
    ("git_log", {"repo_path": "/outside/repo", "ref": "main"}),
    ("git_diff", {"repo_path": "/outside/repo", "stat": True}),
    ("git_show", {"repo_path": "/outside/repo", "ref": "HEAD"}),
    ("git_refs", {"repo_path": "/outside/repo"}),
]
_IMAGE = {"image": {"mime_type": "image/png", "width": 2557, "height": 1437, "size_bytes": 2097152}}


def _emit(kind, name="read_file", arguments=None, **payload):
    on_event_v2(_event(kind, node_id="tools", name=name, arguments=arguments or {}, **payload))


def _request(name, args):
    _emit(EventKind.TOOL_CALL_STARTED, name, args)
    _emit(EventKind.POLICY_DECIDED, name, args, decision="require_approval", auto_approved=False)
    _emit(EventKind.APPROVAL_REQUIRED, name, args)


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "args"), _READS)
@pytest.mark.parametrize("choice", ["approve", "cancel_to_human"])
async def test_read_only_approval_commits_one_decision_record(recording_console, monkeypatch, name, args, choice):
    async def select(self, title, choices, **kw):
        assert kw["header"] is not None
        return choice

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    _request(name, args)
    assert recording_console.export_text(clear=False) == ""
    await _frontend().request_tool_approval(_invocation(name, args))
    if choice == "approve":
        assert recording_console.export_text(clear=False) == ""
        _emit(EventKind.TOOL_CALL_COMPLETED, name, args, status="ok", text="ok")
    else:
        _emit(EventKind.TOOL_DENIED, name, args, text="User denied execution. Reason: user canceled")
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert "approval ·" not in out
    assert "accepted" not in out
    assert out.strip()
    target = args.get("file_path") or args.get("path") or args["repo_path"]
    assert out.count(target) == 1
    if choice != "approve":
        assert out.count("canceled") == 1
        assert "denied" not in out


@pytest.mark.asyncio
async def test_approved_image_has_only_its_result_line(recording_console, monkeypatch):
    async def select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    args = {"file_path": "/outside/shot.png"}
    _request("read_file", args)
    await _frontend().request_tool_approval(_invocation("read_file", args))
    _emit(EventKind.TOOL_CALL_COMPLETED, arguments=args, status="ok", display_metadata=_IMAGE)
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert out.count("Read · /outside/shot.png") == 1
    assert "approval ·" not in out
    assert "2557x1437" in out
    assert "2.0 MB" in out


def test_auto_approved_reads_keep_batch_until_completion(recording_console):
    for path in ("/outside/one.txt", "/outside/two.txt"):
        args = {"file_path": path}
        _emit(EventKind.TOOL_CALL_STARTED, arguments=args)
        _emit(EventKind.POLICY_DECIDED, arguments=args, decision="require_approval", auto_approved=True)
        _emit(EventKind.TOOL_CALL_COMPLETED, arguments=args, status="ok")
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert "Read 2 files" in out
    assert "/outside" not in out


@pytest.mark.parametrize(
    "text, expected",
    [
        ("User denied execution. Reason: user canceled tool approval", "canceled"),
        ("User denied execution. Reason: no interaction port", "no interaction port"),
        ("User denied execution of tool 'read_file'.", "User denied execution of tool 'read_file'."),
    ],
)
def test_event_replay_denial_keeps_one_target_and_real_reason(recording_console, text, expected):
    from austere.app.views import ReplayEvent, ReplayView
    from austere.tui.stream import print_run_replay

    args = {"file_path": "/outside/file.txt"}
    entries = tuple(
        ReplayEvent(_event(kind, node_id="tools", name="read_file", arguments=args, **payload))
        for kind, payload in (
            (EventKind.TOOL_CALL_STARTED, {}),
            (EventKind.APPROVAL_REQUIRED, {}),
            (EventKind.TOOL_DENIED, {"text": text}),
        )
    )
    print_run_replay(ReplayView(entries=entries, event_backed=True))
    out = recording_console.export_text()
    assert out.count("/outside/file.txt") == 1
    assert expected in out
    assert "approval ·" not in out
    if expected != "canceled":
        assert "canceled" not in out
        assert "policy denied" not in out
        assert "· denied ·" in out


def test_repeated_approval_request_is_idempotent_and_image_replaces_call(recording_console):
    args = {"file_path": "/outside/shot.png"}
    for _ in range(2):
        _request("read_file", args)
        _emit(EventKind.APPROVAL_REQUIRED, arguments=args)
        _emit(EventKind.TOOL_CALL_COMPLETED, arguments=args, status="ok", display_metadata=_IMAGE)
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert out.count("Read · /outside/shot.png") == 2
    assert "interrupted" not in out
    assert "approval ·" not in out


@pytest.mark.parametrize("requested", [False, True])
@pytest.mark.parametrize("status", ["error", "timeout"])
def test_failed_read_keeps_target_error_and_clears_held_state(recording_console, requested, status):
    from austere.tui.stream import get_event_stream_state

    args = {"file_path": "/outside/file.txt"}
    _emit(EventKind.TOOL_CALL_STARTED, arguments=args)
    _emit(EventKind.POLICY_DECIDED, arguments=args, decision="require_approval", auto_approved=False)
    if requested:
        _emit(EventKind.APPROVAL_REQUIRED, arguments=args)
    _emit(EventKind.TOOL_CALL_COMPLETED, arguments=args, status=status, text="read failed")
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert out.count("/outside/file.txt") == 1
    assert "read failed" in out
    assert "interrupted" not in out
    assert get_event_stream_state().deferred_call_block is None
    assert not get_event_stream_state().read_only_batch


def test_held_approval_interruption_and_reset_do_not_leak(recording_console):
    from austere.tui.stream import reset_event_stream_v2

    args = {"file_path": "/outside/file.txt"}
    _request("read_file", args)
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert out.count("/outside/file.txt") == 1
    assert "interrupted" in out
    reset_event_stream_v2()
    ordinary = {"file_path": "inside.txt"}
    _emit(EventKind.TOOL_CALL_STARTED, arguments=ordinary)
    _emit(EventKind.TOOL_CALL_COMPLETED, arguments=ordinary, status="ok")
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert "Read 1 file" in out
    assert "/outside" not in out


def test_approval_splits_only_completed_batches_in_order(recording_console):
    args = {"file_path": "inside.txt"}
    _emit(EventKind.TOOL_CALL_STARTED, arguments=args)
    _emit(EventKind.TOOL_CALL_COMPLETED, arguments=args, status="ok")
    outside = {"file_path": "/outside/file.txt"}
    _request("read_file", outside)
    _emit(EventKind.TOOL_CALL_COMPLETED, arguments=outside, status="ok")
    _emit(EventKind.TOOL_CALL_STARTED, arguments=args)
    _emit(EventKind.TOOL_CALL_COMPLETED, arguments=args, status="ok")
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert out.count("Read 1 file") == 2
    assert out.index("Read 1 file") < out.index("/outside/file.txt") < out.rindex("Read 1 file")


def test_semantic_replay_keeps_image_without_reconstructing_approval(recording_console):
    from austere.app.views import build_replay_view
    from austere.core.context.history_metadata import node_metadata
    from austere.core.context.history_store import HistoryStore
    from austere.core.runtime.run import Run
    from austere.core.tools.contracts.observation import ToolObservation
    from austere.core.tools.contracts.result import ToolResult
    from austere.tui.stream import print_run_replay

    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            "c", "read_file", {"file_path": "/outside/shot.png"}, ToolResult(status="ok", display_metadata=_IMAGE)
        ),
        metadata=node_metadata("r", "tools", "s"),
    )
    print_run_replay(build_replay_view(Run(id="r", history=history)))
    out = recording_console.export_text()
    assert out.count("/outside/shot.png") == 1
    assert "2557x1437" in out
    assert "approval" not in out
