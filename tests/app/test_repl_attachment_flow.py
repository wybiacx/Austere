from __future__ import annotations

import pytest

from austere.app import repl as repl_module
from austere.app.attachments import (
    AttachmentSpec,
    PromptSubmission,
)
from austere.app.session import AgentSession, SessionCommandResult
from austere.core.llm import SingleModelRouter
from austere.core.llm.messages import ImageBlock
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.repl_commands import (
    CaptureMessagesLLM,
    PromptingReplUI,
    RecordingReplUI,
    SubmissionReplUI,
    _handle_command,
    _runtime,
    _session,
)


@pytest.mark.asyncio
async def test_plan_command_consumes_pending_attachment(monkeypatch, tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    pending = []
    captured = {}

    async def fake_submit_plan(self, task, *, attachments=None):
        self.runtime.begin_plan_turn(task, attachments=attachments)
        captured["attachments"] = attachments
        return SessionCommandResult("ok", run=self.runtime.run)

    monkeypatch.setattr(AgentSession, "submit_plan", fake_submit_plan)
    await _handle_command(f"/attach {image_path}", runtime, frontend, pending_attachments=pending)
    await _handle_command("/plan describe it", runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert captured["attachments"]
    assert captured["attachments"][0].path == image_path


@pytest.mark.asyncio
async def test_repl_sends_pending_attachment_with_next_prompt(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CaptureMessagesLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    frontend = PromptingReplUI([f"/attach {image_path}", "describe it", "/exit"])

    await repl_module.repl_v2(_session(runtime), frontend)

    image_blocks = [block for block in llm.messages[-1].content if isinstance(block, ImageBlock)]
    assert image_blocks[0].source == "base64"
    assert image_blocks[0].mime_type == "image/png"


@pytest.mark.asyncio
async def test_repl_submission_attachments_ride_their_own_message(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CaptureMessagesLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    spec = AttachmentSpec(data=b"png bytes", mime_type="image/png", name="clipboard-image-1.png")
    frontend = SubmissionReplUI(
        [
            PromptSubmission(text="describe [image #1]", attachments=(spec,)),
            PromptSubmission(text="/exit"),
        ]
    )

    await repl_module.repl_v2(_session(runtime), frontend)

    image_blocks = [block for block in llm.messages[-1].content if isinstance(block, ImageBlock)]
    assert image_blocks[0].source == "base64"
    assert image_blocks[0].mime_type == "image/png"
    assert not frontend.error_messages


@pytest.mark.asyncio
async def test_repl_restored_steer_draft_sends_its_pasted_image(tmp_path):
    # A stopped turn's unsent steer is put back as "/steer …" in front of the
    # draft; submitting that idle must still send the draft's pasted image.
    runtime = _runtime(tmp_path)
    llm = CaptureMessagesLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    spec = AttachmentSpec(data=b"png bytes", mime_type="image/png", name="clipboard-image-1.png")
    frontend = SubmissionReplUI(
        [
            PromptSubmission(text="/steer first\nlook at [image #1]", attachments=(spec,)),
            PromptSubmission(text="/exit"),
        ]
    )

    await repl_module.repl_v2(_session(runtime), frontend)

    image_blocks = [block for block in llm.messages[-1].content if isinstance(block, ImageBlock)]
    assert [block.mime_type for block in image_blocks] == ["image/png"]
    assert not any("discarded" in message for message in frontend.info_messages)
    assert not frontend.error_messages


@pytest.mark.asyncio
async def test_repl_submission_attachments_do_not_leak_through_commands(tmp_path):
    # A paste bound to a command that sends no message (/approval, /help, a
    # typo, …) must be discarded with a notice — never silently forwarded to
    # the NEXT message.
    runtime = _runtime(tmp_path)
    llm = CaptureMessagesLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    spec = AttachmentSpec(data=b"png bytes", mime_type="image/png", name="clipboard-image-1.png")
    frontend = SubmissionReplUI(
        [
            PromptSubmission(text="/approval", attachments=(spec,)),
            PromptSubmission(text="describe it"),
            PromptSubmission(text="/exit"),
        ]
    )

    await repl_module.repl_v2(_session(runtime), frontend)

    image_blocks = [block for block in llm.messages[-1].content if isinstance(block, ImageBlock)]
    assert image_blocks == []
    assert any("discarded 1 pasted attachment" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_repl_ingest_failure_discards_pasted_attachment(tmp_path):
    # A pasted file reference deleted before submit fails ingestion BEFORE the
    # user message enters history. The pasted spec must be reclaimed: the next
    # message goes out clean instead of silently carrying (or re-failing on)
    # the previous submission's attachment.
    runtime = _runtime(tmp_path)
    llm = CaptureMessagesLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    spec = AttachmentSpec(path=image_path, kind="image", mime_type="image/png")
    image_path.unlink()  # gone by the time begin_turn ingests it
    frontend = SubmissionReplUI(
        [
            PromptSubmission(text="describe [image #1]", attachments=(spec,)),
            PromptSubmission(text="plain follow-up"),
            PromptSubmission(text="/exit"),
        ]
    )

    await repl_module.repl_v2(_session(runtime), frontend)

    assert any("attachment not found" in message for message in frontend.error_messages)
    assert any("discarded 1 pasted attachment" in message for message in frontend.info_messages)
    # The follow-up went through and carried no image anywhere in its context.
    assert llm.messages
    assert all(not isinstance(block, ImageBlock) for message in llm.messages for block in message.content)


@pytest.mark.asyncio
async def test_repl_attach_queue_retained_after_ingest_failure(tmp_path):
    # Contrast: /attach specs belong to no submission — they keep the old
    # retry-until-sent semantics, failing again on the next attempt instead of
    # being reclaimed.
    runtime = _runtime(tmp_path)
    llm = CaptureMessagesLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")

    class DeletingReplUI(PromptingReplUI):
        async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str:
            text = await super().read_prompt(label, allow_rollback_shortcut=allow_rollback_shortcut)
            if text == "first try":
                image_path.unlink(missing_ok=True)
            return text

    frontend = DeletingReplUI([f"/attach {image_path}", "first try", "second try", "/exit"])

    await repl_module.repl_v2(_session(runtime), frontend)

    assert sum("attachment not found" in message for message in frontend.error_messages) == 2
    assert not any("discarded" in message for message in frontend.info_messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_try", ["first try", "/plan first try", "/steer first try"])
async def test_repl_attach_queue_retained_when_turn_opening_grew_history(tmp_path, first_try):
    # The previous turn left unfinished tool calls: opening the next turn
    # appends their canceled observations BEFORE the attachment ingest fails.
    # History grew, but the user message never landed — the /attach queue must
    # survive and fail again on the retry instead of being silently dropped.
    runtime = _runtime(tmp_path)
    runtime.models.router = SingleModelRouter(CaptureMessagesLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    runtime.run.state.pending_tool_calls = [ToolCall(id="c1", name="read_file", arguments="{}")]
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")

    class DeletingReplUI(PromptingReplUI):
        async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str:
            text = await super().read_prompt(label, allow_rollback_shortcut=allow_rollback_shortcut)
            if text == first_try:
                image_path.unlink(missing_ok=True)
            return text

    frontend = DeletingReplUI([f"/attach {image_path}", first_try, "second try", "/exit"])

    await repl_module.repl_v2(_session(runtime), frontend)

    assert sum("attachment not found" in message for message in frontend.error_messages) == 2


@pytest.mark.asyncio
async def test_repl_attach_pending_survives_intervening_command(tmp_path):
    # /attach keeps its old semantics: the queued spec belongs to no specific
    # submission, so the reclaim must not touch it across command detours.
    runtime = _runtime(tmp_path)
    llm = CaptureMessagesLLM()
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    frontend = PromptingReplUI([f"/attach {image_path}", "/approval", "describe it", "/exit"])

    await repl_module.repl_v2(_session(runtime), frontend)

    image_blocks = [block for block in llm.messages[-1].content if isinstance(block, ImageBlock)]
    assert image_blocks and image_blocks[0].source == "base64"
    assert not any("discarded" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_repl_submission_attachments_reach_plan_command(monkeypatch, tmp_path):
    runtime = _runtime(tmp_path)
    captured: dict[str, object] = {}

    async def fake_submit_plan(self, task, *, attachments=None):
        self.runtime.begin_plan_turn(task, attachments=attachments)
        captured["attachments"] = attachments
        return SessionCommandResult("ok", run=self.runtime.run)

    monkeypatch.setattr(AgentSession, "submit_plan", fake_submit_plan)
    spec = AttachmentSpec(data=b"png bytes", mime_type="image/png", name="clipboard-image-1.png")
    frontend = SubmissionReplUI(
        [
            PromptSubmission(text="/plan describe [image #1]", attachments=(spec,)),
            PromptSubmission(text="/exit"),
        ]
    )

    await repl_module.repl_v2(_session(runtime), frontend)

    assert captured["attachments"] == (spec,)
