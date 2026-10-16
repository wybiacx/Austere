from __future__ import annotations

import pytest
from prompt_toolkit.formatted_text import to_plain_text

from austere.core.runtime.event import EventKind
from austere.tui import adapter as v2_adapter
from austere.tui.stream import flush_event_stream_v2, get_event_stream_state, on_event_v2
from austere.tui.stream.read_batch import _READ_ONLY_BATCH_TOOLS
from austere.tui.theme import GLYPHS
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import render_block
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
    ("skill", {"name": "code-review"}),
    ("write_plan", {"name": "plan-fix.md", "content": "Draft plan"}),
    ("update_plan", {"old_string": "Before revision", "new_string": "After revision"}),
]
_SUMMARIES = {
    "read_file": "Read 1 file",
    "file_info": "Inspected 1 file",
    "list_directory": "Listed 1 dir",
    "find_files": "Found 1 glob",
    "grep": "Searched 1 pattern",
    "rg": "Searched 1 pattern",
    "git_status": "Ran GitStatus 1 command",
    "git_log": "Ran GitLog 1 command",
    "git_diff": "Ran GitDiff 1 command",
    "git_show": "Ran GitShow 1 command",
    "git_refs": "Ran GitRefs 1 command",
    "skill": "Loaded 1 skill",
    "write_plan": "Wrote plan 1 time",
    "update_plan": "Updated plan 1 time",
}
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
    rule = GLYPHS["section_rule"] * recording_console.width

    async def select(self, title, choices, **kw):
        assert kw["header"] is not None
        lines = to_plain_text(kw["header"]).splitlines()
        assert lines[0] == rule
        assert lines.count(rule) == 1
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
    assert rule not in out
    assert out.strip()
    target = (
        args.get("file_path") or args.get("path") or args.get("repo_path") or args.get("name") or "austere://plans/"
    )
    if choice == "approve":
        assert out.strip() == _SUMMARIES[name]
        assert target not in out
    else:
        assert out.count(target) == 1
        assert out.count("canceled") == 1
        assert "denied" not in out


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "args"), _READS)
@pytest.mark.parametrize("tty", [True, False])
async def test_read_only_top_rule_without_active_batch(recording_console, monkeypatch, name, args, tty):
    recording_console.width = 36
    recording_console.height = 240
    captured = {}

    async def select(self, title, choices, **kw):
        captured.update(kw)
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: tty)
    assert not get_event_stream_state().read_only_batch
    await _frontend().request_tool_approval(_invocation(name, args))
    if tty:
        assert captured["header"] is not None
        text = to_plain_text(captured["header"])
    else:
        assert captured["header"] is None
        text = recording_console.export_text().lstrip("\n")
    rule = GLYPHS["section_rule"] * recording_console.width
    assert text.splitlines()[0] == rule
    assert text.splitlines().count(rule) == 1


def test_approval_cases_cover_every_batch_tool():
    assert {name for name, _ in _READS} == set(_SUMMARIES) == _READ_ONLY_BATCH_TOOLS


def _transcript_text(store):
    return "\n".join(
        "".join(text for _style, text in row)
        for block in store.blocks
        for row in render_block(block.for_display(store.expanded), 140)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "args"), _READS)
async def test_repeated_approved_calls_keep_batch_identity_and_details(recording_console, monkeypatch, name, args):
    store = recording_console.transcript = TranscriptStore()

    async def select(self, *a, **kw):
        assert get_event_stream_state().read_batch_block_id == identity
        assert get_event_stream_state().deferred_call_block is None
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    for _ in range(2):
        _emit(EventKind.TOOL_CALL_STARTED, name, args)
        identity = get_event_stream_state().read_batch_block_id
        _emit(EventKind.APPROVAL_REQUIRED, name, args)
        _emit(EventKind.APPROVAL_REQUIRED, name, args)
        await _frontend().request_tool_approval(_invocation(name, args))
        assert get_event_stream_state().read_batch_block_id == identity
        _emit(EventKind.TOOL_CALL_COMPLETED, name, args, status="ok")
        assert get_event_stream_state().read_batch_block_id == identity
    assert len(get_event_stream_state().read_only_batch) == 2
    # RUN_PAUSED seals the batch; the final stream flush also appends a spacer.
    _emit(EventKind.RUN_PAUSED)
    assert len(store.blocks) == 1
    assert store.blocks[0].id == identity
    assert "approval" not in _transcript_text(store)
    store.set_expanded(True)
    target = (
        args.get("file_path") or args.get("path") or args.get("repo_path") or args.get("name") or args["old_string"]
    )
    assert _transcript_text(store).count(target) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("retained", [False, True])
@pytest.mark.parametrize("prior", [False, True])
async def test_canceled_read_keeps_one_record_after_prior_success(recording_console, monkeypatch, retained, prior):
    from austere.tui.display import get_display

    store = recording_console.transcript = TranscriptStore() if retained else None

    async def select(self, *a, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    if prior:
        _emit(EventKind.TOOL_CALL_STARTED, arguments={"file_path": "inside.txt"})
        _emit(EventKind.TOOL_CALL_COMPLETED, arguments={"file_path": "inside.txt"}, status="ok")
    args = {"path": "/outside", "pattern": "needle"}
    _request("rg", args)
    identity = get_event_stream_state().read_batch_block_id
    await _frontend().request_tool_approval(_invocation("rg", args))
    _emit(EventKind.TOOL_DENIED, "rg", args, text="User denied execution. Reason: user canceled tool approval")
    flush_event_stream_v2()
    out = _transcript_text(store) if retained else recording_console.export_text()
    assert out.count("/outside") == out.count("canceled") == 1
    assert "denied" not in out and "Searched" not in out
    if prior:
        assert out.index("Read 1 file") < out.index("/outside")
    if retained:
        assert identity in store.positions
    state = get_event_stream_state()
    assert not state.read_only_batch and not state.suppressed_denied_traces
    assert state.deferred_call_block is None
    assert get_display().read_batch_view() is None


@pytest.mark.asyncio
async def test_approved_image_joins_the_batch_as_an_image(recording_console, monkeypatch):
    # D57: an approved image read is counted in the batch like any approved
    # read (D35), as its own `image` chip; its path and format live in Ctrl+O.
    store = recording_console.transcript = TranscriptStore()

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
    summary = _transcript_text(store)
    assert "Read 1 image" in summary
    assert "approval ·" not in summary
    assert "shot.png" not in summary

    store.set_expanded(True)
    expanded = _transcript_text(store)
    assert expanded.count("/outside/shot.png · image/png 2557x1437, 2.0 MB") == 1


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
    from austere.app.replay import ReplayEvent, ReplayView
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


def test_semantic_replay_cancel_without_approval_request_reads_like_live(recording_console):
    # A restored run keeps no APPROVAL_REQUIRED: the cancel reason on the
    # denial alone rebuilds the live record — one target, one `canceled`, no
    # separate denial line (D51).
    from austere.app.replay import ReplayEvent, ReplayView
    from austere.tui.stream import print_run_replay

    args = {"file_path": "/outside/file.txt"}
    text = "User denied execution. Reason: user canceled tool approval"
    entries = tuple(
        ReplayEvent(_event(kind, node_id="tools", name="read_file", arguments=args, **payload))
        for kind, payload in ((EventKind.TOOL_CALL_STARTED, {}), (EventKind.TOOL_DENIED, {"text": text}))
    )
    print_run_replay(ReplayView(entries=entries, event_backed=True))
    out = recording_console.export_text()
    assert out.count("/outside/file.txt") == 1
    assert out.count("canceled") == 1
    assert "denied" not in out


def test_repeated_approval_request_is_idempotent_and_images_count_once_each(recording_console):
    args = {"file_path": "/outside/shot.png"}
    for _ in range(2):
        _request("read_file", args)
        _emit(EventKind.APPROVAL_REQUIRED, arguments=args)
        _emit(EventKind.TOOL_CALL_COMPLETED, arguments=args, status="ok", display_metadata=_IMAGE)
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert out.strip() == "Read 2 images"
    assert "interrupted" not in out
    assert "approval ·" not in out


@pytest.mark.parametrize("requested", [False, True])
@pytest.mark.parametrize("status", ["error", "timeout"])
def test_failed_read_keeps_target_error_and_clears_held_state(recording_console, requested, status):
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


@pytest.mark.parametrize(
    "boundary", [None, EventKind.RUN_PAUSED, EventKind.RUN_COMPLETED, EventKind.TURN_FINISHED, EventKind.NODE_FAILED]
)
@pytest.mark.parametrize("retained", [False, True])
def test_pending_approval_interruption_and_reset_do_not_leak(recording_console, boundary, retained):
    from austere.tui.stream import reset_event_stream_v2

    if retained:
        store = recording_console.transcript = TranscriptStore()
    args = {"file_path": "/outside/file.txt"}
    _request("read_file", args)
    identity = get_event_stream_state().read_batch_block_id
    if boundary is not None:
        _emit(boundary, error="node stopped")
    flush_event_stream_v2()
    out = _transcript_text(store) if retained else recording_console.export_text()
    assert out.count("/outside/file.txt") == 1
    assert "interrupted" in out
    assert "Read 1 file" not in out
    assert not get_event_stream_state().read_only_batch
    if retained:
        assert identity in store.positions
        recording_console.transcript = None
    reset_event_stream_v2()
    ordinary = {"file_path": "inside.txt"}
    _emit(EventKind.TOOL_CALL_STARTED, arguments=ordinary)
    _emit(EventKind.TOOL_CALL_COMPLETED, arguments=ordinary, status="ok")
    flush_event_stream_v2()
    out = recording_console.export_text()
    assert "Read 1 file" in out
    assert "/outside" not in out


def test_approval_keeps_adjacent_reads_in_one_batch(recording_console):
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
    assert out.strip() == "Read 3 files"
    assert "/outside" not in out


@pytest.mark.parametrize("mode", ["live", "event_replay", "semantic_replay"])
def test_mixed_approved_tools_keep_one_batch(recording_console, mode):
    from austere.app.replay import ReplayEvent, ReplayView
    from austere.tui.stream import print_run_replay

    recording_console.width = 140
    calls = [
        ("skill", {"name": "code-review"}, False),
        ("read_file", {"file_path": "inside.txt"}, False),
        ("write_plan", {"name": "plan-fix.md", "content": "Draft plan"}, False),
        ("rg", {"path": "/outside", "pattern": "needle"}, True),
        ("update_plan", {"old_string": "Before revision", "new_string": "After revision"}, True),
        ("git_log", {"repo_path": "/outside/repo"}, True),
        ("read_file", {"file_path": "/outside/file.txt"}, True),
    ]
    events = []
    for name, args, requested in calls:
        events.append(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name=name, arguments=args))
        if requested:
            events.append(_event(EventKind.APPROVAL_REQUIRED, node_id="tools", name=name, arguments=args))
        events.append(_event(EventKind.TOOL_CALL_COMPLETED, node_id="tools", name=name, arguments=args, status="ok"))
    if mode == "semantic_replay":
        from austere.app.replay import build_replay_view
        from austere.core.context.history_metadata import node_metadata
        from austere.core.context.history_store import HistoryStore
        from austere.core.runtime.run import Run
        from austere.core.tools.contracts.observation import ToolObservation
        from austere.core.tools.contracts.result import ToolResult

        history = HistoryStore()
        for index, (name, args, _) in enumerate(calls):
            history.append_tool_observation(
                ToolObservation(str(index), name, args, ToolResult(status="ok")),
                metadata=node_metadata("r", "tools", "s"),
            )
        print_run_replay(build_replay_view(Run(id="r", history=history)))
    elif mode == "event_replay":
        print_run_replay(ReplayView(entries=tuple(ReplayEvent(event) for event in events), event_backed=True))
    else:
        for event in events:
            on_event_v2(event)
        flush_event_stream_v2()
    assert recording_console.export_text().strip() == (
        "Loaded 1 skill · Read 2 files · Wrote plan 1 time · Searched 1 pattern · "
        "Updated plan 1 time · Ran GitLog 1 command"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("columns", [80, 36])
@pytest.mark.parametrize("approve", [True, False])
@pytest.mark.parametrize(
    "name,args,summary",
    [
        ("read_file", {"file_path": "/outside/file.txt"}, "Read 2 files"),
        ("rg", {"path": "/outside", "pattern": "needle"}, "Read 1 file · Searched 1 pattern"),
        ("git_status", {"repo_path": "/outside/repo"}, "Read 1 file · Ran GitStatus 1 command"),
        ("write_plan", {"name": "plan-fix.md", "content": "Draft body"}, "Read 1 file · Wrote plan 1 time"),
        (
            "update_plan",
            {"old_string": "Before revision", "new_string": "After revision"},
            "Read 1 file · Updated plan 1 time",
        ),
    ],
)
async def test_real_modal_preserves_batch_and_draft(
    recording_console, monkeypatch, columns, approve, name, args, summary
):
    import asyncio

    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input

    from austere.tui.controls.input_app import ReplInputController
    from tests.helpers.tui_snapshot.harness import SizedDummyOutput, render_app_grid

    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedDummyOutput(columns, 24)):
        frontend = _frontend()
        controller = ReplInputController(
            status_row=lambda: [],
            exec_region=lambda: [],
            cycle_approval_mode=lambda: None,
            transcript=frontend.presentation.store,
        )
        frontend._controller = controller
        store = recording_console.transcript = controller.transcript
        controller._buffer.text = "draft stays"
        rendered = asyncio.Event()
        controller._app.after_render += lambda _app: rendered.set()
        controller.start()
        await asyncio.wait_for(rendered.wait(), 2)
        try:
            inside = {"file_path": "inside.py"}
            _emit(EventKind.TOOL_CALL_STARTED, arguments=inside)
            _emit(EventKind.TOOL_CALL_COMPLETED, arguments=inside, status="ok")
            identity = get_event_stream_state().read_batch_block_id
            _request(name, args)
            task = asyncio.create_task(frontend.request_tool_approval(_invocation(name, args)))
            await asyncio.sleep(0)
            assert controller.modal.active
            assert get_event_stream_state().read_batch_block_id == identity
            grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=24))
            target = args.get("name") or args.get("old_string") or "/outside"
            assert target in grid
            pipe.send_text("\r" if approve else "2")
            result = await asyncio.wait_for(task, 2)
            assert result.approved is approve
            assert not controller.modal.active
            assert controller._buffer.text == "draft stays"
            assert controller._app.is_running
            _emit(
                EventKind.TOOL_CALL_COMPLETED if approve else EventKind.TOOL_DENIED,
                name,
                args,
                status="ok" if approve else "denied",
                text="" if approve else "User denied execution. Reason: user canceled tool approval",
            )
            _emit(EventKind.RUN_PAUSED)
            assert identity in store.positions
            text = _transcript_text(store)
            if approve:
                assert text.strip() == summary
                assert target not in text
            else:
                assert text.count("canceled") == 1
                assert "Read 1 file" in text
            grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=24))
            assert "draft stays" in grid
        finally:
            await controller.stop()
            recording_console.transcript = None


def test_semantic_replay_keeps_image_without_reconstructing_approval(recording_console):
    from austere.app.replay import build_replay_view
    from austere.core.context.history_metadata import node_metadata
    from austere.core.context.history_store import HistoryStore
    from austere.core.runtime.run import Run
    from austere.core.tools.contracts.observation import ToolObservation
    from austere.core.tools.contracts.result import ToolResult
    from austere.tui.stream import print_run_replay

    store = recording_console.transcript = TranscriptStore()
    history = HistoryStore()
    history.append_tool_observation(
        ToolObservation(
            "c", "read_file", {"file_path": "/outside/shot.png"}, ToolResult(status="ok", display_metadata=_IMAGE)
        ),
        metadata=node_metadata("r", "tools", "s"),
    )
    print_run_replay(build_replay_view(Run(id="r", history=history)))
    summary = _transcript_text(store)
    assert "Read 1 image" in summary
    assert "approval" not in summary

    store.set_expanded(True)
    expanded = _transcript_text(store)
    assert expanded.count("/outside/shot.png · image/png 2557x1437, 2.0 MB") == 1
    assert "approval" not in expanded
