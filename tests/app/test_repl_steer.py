from __future__ import annotations

import asyncio

import pytest

from austere.app import repl as repl_module
from austere.app.attachments import AttachmentSpec
from austere.app.session import AgentSession
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import ImageBlock
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_text
from tests.helpers.repl_commands import CaptureMessagesLLM, RecordingReplUI, StopReplUI, _runtime


def _session(tmp_path, llm) -> AgentSession:
    runtime = _runtime(tmp_path)
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    return AgentSession(runtime)


@pytest.mark.asyncio
async def test_idle_steer_is_sent_as_a_new_message(tmp_path):
    session = _session(tmp_path, CaptureMessagesLLM())
    ui = RecordingReplUI()

    await repl_module._handle_command("/steer  check the logs ", session, ui)

    users = [
        item
        for item in session.runtime.history.items(kind=HistoryItemKind.MESSAGE)
        if item.content.role == "user" and not item.metadata.runtime_reminder
    ]
    assert [llm_text(item.content) for item in users] == ["check the logs"]
    assert users[0].metadata.steer is False
    assert any("no turn is running" in message for message in ui.info_messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["/clear", "/tmp/log.txt please check this file"])
async def test_steer_text_is_never_dispatched_as_a_command(tmp_path, text):
    # The input box queues a closed turn's steer as "/steer <text>"; the text
    # must reach the model even when it looks like a command.
    session = _session(tmp_path, CaptureMessagesLLM())
    run = session.runtime.run
    ui = RecordingReplUI()

    await repl_module._handle_command(f"/steer {text}", session, ui)

    assert session.runtime.run is run  # /clear did not replace the run
    users = [
        llm_text(item.content)
        for item in session.runtime.history.items(kind=HistoryItemKind.MESSAGE)
        if item.content.role == "user" and not item.metadata.runtime_reminder
    ]
    assert users == [text]
    assert ui.error_messages == []


@pytest.mark.asyncio
async def test_idle_steer_carries_pending_attachments(tmp_path):
    # Sent as a plain message, an idle /steer consumes the pending attachments
    # like any other message instead of leaving them to be discarded.
    llm = CaptureMessagesLLM()
    session = _session(tmp_path, llm)
    ui = RecordingReplUI()
    pending = [AttachmentSpec(data=b"png bytes", mime_type="image/png", name="clipboard-image-1.png")]

    await repl_module._handle_command("/steer look at [image #1]", session, ui, pending_attachments=pending)

    image_blocks = [block for block in llm.messages[-1].content if isinstance(block, ImageBlock)]
    assert [block.mime_type for block in image_blocks] == ["image/png"]
    assert pending == []
    assert ui.error_messages == []


@pytest.mark.asyncio
async def test_steer_without_text_prints_usage(tmp_path):
    session = _session(tmp_path, CaptureMessagesLLM())
    ui = RecordingReplUI()

    await repl_module._handle_command("/steer", session, ui)

    assert ui.error_messages == ["usage: /steer <text>"]
    assert len(session.runtime.history) == 0


class _BlockingSteerLLM:
    def __init__(self, session_ref: list[AgentSession], started: asyncio.Event):
        self.session_ref = session_ref
        self.started = started

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.session_ref[0].accept_steer("unsent idea")
        self.started.set()
        await asyncio.sleep(30)
        if False:
            yield StreamChunk(delta_type="done")


class _RestoringStopUI(StopReplUI):
    def __init__(self, started: asyncio.Event):
        super().__init__(started)
        self.restored: list[tuple[str, ...]] = []

    def restore_steers(self, texts):
        self.restored.append(tuple(texts))


@pytest.mark.asyncio
@pytest.mark.parametrize("restoring", [True, False])
async def test_stop_puts_unsent_steer_back(tmp_path, restoring):
    started = asyncio.Event()
    ref: list[AgentSession] = []
    session = _session(tmp_path, _BlockingSteerLLM(ref, started))
    ref.append(session)
    ui = _RestoringStopUI(started) if restoring else StopReplUI(started)

    result = await repl_module._run_with_stop(session, ui, lambda: session.submit_message("go"))

    assert result.status == "stopped"
    if restoring:
        assert ui.restored == [("unsent idea",)]
    else:
        assert "unsent /steer: unsent idea" in ui.info_messages
    assert session.take_returned_steers() == ()
