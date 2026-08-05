from __future__ import annotations

import asyncio
import hashlib
import time

import pytest

from austere.app import repl as repl_module
from austere.app.attachments import (
    MAX_IMAGE_ATTACHMENT_BYTES,
    AttachmentSpec,
    PromptSubmission,
    ingest_user_attachments,
)
from austere.app.repl import (
    _format_repl_error,
    _parse_attach_path_arg,
)
from austere.app.repl import (
    _handle_command as _session_handle_command,
)
from austere.app.repl import (
    _print_exit_resume_hint as _session_print_exit_resume_hint,
)
from austere.app.repl import (
    _refresh_context_status as _session_refresh_context_status,
)
from austere.app.runners import run_manual_compact_v2 as _run_manual_compact_v2
from austere.app.runtime import MANUAL_COMPACT_GRAPH, RESUME_GRAPH_KEY, AgentRuntimeV2
from austere.app.session import AgentSession, SessionCommandResult, StopSignal
from austere.app.views import CheckpointsView, RollbackScope, RunsView
from austere.core.context.builders.adaptive import COMPACT_SYSTEM_PROMPT
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import ImageBlock, LLMMessage
from austere.core.llm.retry import LLMRetryExhaustedError
from austere.core.persistence import FileMutationOperation, WorkspaceMutation
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import HumanStateKey, is_waiting_for_human
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_from_dict, llm_text


def _runtime(tmp_path) -> AgentRuntimeV2:
    return AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )


def _message_texts(history: HistoryStore) -> list[str]:
    return [llm_text(item.content) for item in history.items(kind=HistoryItemKind.MESSAGE)]


class CompactOnlyLLM:
    def __init__(self, summary: str = "manual summary"):
        self.summary = summary
        self.modes: list[str] = []
        self.transcripts: list[str] = []

    async def generate_stream(self, messages, tools=None):
        if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
            self.modes.append("compact")
            self.transcripts.append("\n".join(str(llm_text(message) or "") for message in messages))
            yield StreamChunk(delta_type="text", text=f"<summary>{self.summary}</summary>")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})
            return
        self.modes.append("llm")
        yield StreamChunk(delta_type="text", text="unexpected")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 5})


class BlockingCompactLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
            self.started.set()
            await asyncio.sleep(30)
            yield StreamChunk(delta_type="text", text="<summary>unreachable</summary>")


class BlockingReactLLM:
    def __init__(self):
        self.started = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        self.started.set()
        await asyncio.sleep(30)
        yield StreamChunk(delta_type="text", text="unreachable")


class CaptureMessagesLLM:
    def __init__(self):
        self.messages: list[LLMMessage] = []

    async def generate_stream(self, messages, tools=None):
        self.messages = list(messages)
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 5})


def _install_compact_llm(runtime: AgentRuntimeV2, llm: CompactOnlyLLM) -> None:
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())


def _session(runtime: AgentRuntimeV2) -> AgentSession:
    return AgentSession(runtime)


async def _handle_command(user_input: str, runtime: AgentRuntimeV2, frontend, **kwargs):
    return await _session_handle_command(user_input, _session(runtime), frontend, **kwargs)


def _print_exit_resume_hint(runtime: AgentRuntimeV2, frontend) -> None:
    _session_print_exit_resume_hint(_session(runtime), frontend)


def _refresh_context_status(runtime: AgentRuntimeV2, frontend) -> None:
    _session_refresh_context_status(_session(runtime), frontend)


async def run_manual_compact_v2(runtime: AgentRuntimeV2, _frontend=None):
    return await _run_manual_compact_v2(runtime)


class StopReplUI:
    def __init__(self, started: asyncio.Event):
        self.started = started
        self.info_messages: list[str] = []

    async def wait_for_stop_signal(self) -> StopSignal:
        await self.started.wait()
        return StopSignal(reason="test stop signal")

    def print_info(self, message: str) -> None:
        self.info_messages.append(message)

    def print_blank(self) -> None:
        return None

    def print_run_replay(self, view) -> None:
        return None


class CleanupReplUI:
    def __init__(self):
        self.cleaned_up = asyncio.Event()

    async def wait_for_stop_signal(self) -> None:
        try:
            await asyncio.sleep(30)
        finally:
            self.cleaned_up.set()


class FailingStopReplUI:
    async def wait_for_stop_signal(self) -> None:
        raise RuntimeError("stop listener failed")


class RecordingReplUI:
    def __init__(self):
        self.info_messages: list[str] = []
        self.error_messages: list[str] = []
        self.status: dict[str, object] = {}

    def print_info(self, message: str) -> None:
        self.info_messages.append(message)

    def print_error(self, message: str) -> None:
        self.error_messages.append(message)

    def print_blank(self) -> None:
        return None

    def print_run_replay(self, view) -> None:
        return None

    def set_status(self, **kwargs) -> None:
        self.status.update(kwargs)

    def apply_status(self, status) -> None:
        self.status.update(
            {
                "context_tokens": status.context_tokens,
                "context_limit_tokens": status.context_limit_tokens,
                "context_overflow_tokens": status.context_overflow_tokens,
                "task_panel": status.tasks,
            }
        )

    async def wait_for_stop_signal(self) -> StopSignal:
        await asyncio.Future()

    async def read_submission(self, *, allow_rollback_shortcut: bool = False) -> PromptSubmission:
        # Default bridge mirroring TerminalAdapter's fallback path: subclasses
        # implementing read_prompt get plain-text submissions for free.
        return PromptSubmission(text=await self.read_prompt(allow_rollback_shortcut=allow_rollback_shortcut))


class SelectingReplUI(RecordingReplUI):
    def __init__(self, selected_run_id: str | None):
        super().__init__()
        self.selected_run_id = selected_run_id
        self.selection_view: RunsView | None = None

    async def select_run(self, view: RunsView) -> str | None:
        self.selection_view = view
        return self.selected_run_id


class RollbackSelectingReplUI(RecordingReplUI):
    def __init__(self, *, selected_checkpoint_id: str | None = None, scope: RollbackScope | None = "conversation"):
        super().__init__()
        self.selected_checkpoint_id = selected_checkpoint_id
        self.scope = scope
        self.checkpoint_view: CheckpointsView | None = None
        self.scope_requests = 0

    async def select_checkpoint(self, view: CheckpointsView) -> str | None:
        self.checkpoint_view = view
        if self.selected_checkpoint_id is not None:
            return self.selected_checkpoint_id
        return view.checkpoints[0].checkpoint_id if view.checkpoints else None

    async def select_rollback_scope(self) -> RollbackScope | None:
        self.scope_requests += 1
        return self.scope

    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str:
        raise AssertionError(f"rollback should not prompt for raw input: {label}")


class PrefillRollbackReplUI(RollbackSelectingReplUI):
    """A rollback UI with the optional input-line surface (like the TUI)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.prefills: list[str] = []

    def prefill_input(self, text: str) -> None:
        self.prefills.append(text)


def test_format_repl_error_adds_resume_hint_for_llm_retry_exhaustion():
    message = _format_repl_error(LLMRetryExhaustedError("LLM request failed after 6 attempts."))

    assert "LLM request failed after 6 attempts." in message
    assert "Use /resume to retry from the failed node." in message


def test_format_repl_error_leaves_regular_errors_unchanged():
    assert _format_repl_error(RuntimeError("boom")) == "boom"


class PromptingReplUI(RecordingReplUI):
    def __init__(self, answers: list[str]):
        super().__init__()
        self.answers = list(answers)

    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str:
        return self.answers.pop(0) if self.answers else ""


class StopPromptingReplUI(PromptingReplUI):
    def __init__(self, answers: list[str], started: asyncio.Event):
        super().__init__(answers)
        self.started = started

    async def wait_for_stop_signal(self) -> StopSignal:
        await self.started.wait()
        return StopSignal(reason="test stop signal")


class SinglePromptReplUI(RecordingReplUI):
    def __init__(self, answer: str):
        super().__init__()
        self.answer = answer
        self.rollback_shortcut_flags: list[bool] = []

    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str:
        self.rollback_shortcut_flags.append(allow_rollback_shortcut)
        return self.answer


class SubmissionReplUI(RecordingReplUI):
    """Feeds whole submissions (text + attachments), like the Ctrl+V paste path."""

    def __init__(self, submissions: list[PromptSubmission]):
        super().__init__()
        self.submissions = list(submissions)

    async def read_submission(self, *, allow_rollback_shortcut: bool = False) -> PromptSubmission:
        return self.submissions.pop(0) if self.submissions else PromptSubmission(text="/exit")


def _record_created_file_mutation(tmp_path, runtime: AgentRuntimeV2, checkpoint_id: str, content: str):
    target = tmp_path / "created.txt"
    data = content.encode("utf-8")
    target.write_bytes(data)
    runtime.run_store.record_workspace_mutation(
        WorkspaceMutation(
            mutation_id=f"mutation_{checkpoint_id}",
            run_id=runtime.run.id,
            checkpoint_id=checkpoint_id,
            step_id="step_1",
            invocation_id=f"{runtime.run.id}:step_1:call_1:1",
            tool_name="write_file",
            operations=(
                FileMutationOperation(
                    path=str(target),
                    operation_type="create",
                    existed_before=False,
                    before_hash="",
                    after_hash=hashlib.sha256(data).hexdigest(),
                    before_content=None,
                ),
            ),
        )
    )
    return target


def test_print_exit_resume_hint_includes_runtime_resume_command_base(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.id = "run-hint"
    runtime.resume_command_base = ("austere", "--run-store", "sqlite", "--run-store-path", str(tmp_path / "runs"))
    frontend = RecordingReplUI()

    _print_exit_resume_hint(runtime, frontend)

    expected_resume = f"austere --run-store sqlite --run-store-path {tmp_path / 'runs'} --resume run-hint"
    assert frontend.info_messages == [
        "Goodbye. You can resume this run with:",
        expected_resume,
    ]


def test_refresh_context_status_uses_stats_view_values(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.steps.append(
        Step(
            id="step_1",
            node_id="llm",
            inputs=ContextWindow(
                estimated_tokens=75,
                truncation_report=TruncationReport(original_tokens=90, final_tokens=75, overflow_tokens=15),
            ),
            output=StepOutput(text="ok"),
            usage=None,
        )
    )
    frontend = RecordingReplUI()

    _refresh_context_status(runtime, frontend)

    assert frontend.status == {
        "context_tokens": 75,
        "context_limit_tokens": 180000,
        "context_overflow_tokens": 15,
        "task_panel": (),
    }


@pytest.mark.asyncio
async def test_repl_top_level_prompt_enables_rollback_shortcut(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = SinglePromptReplUI("/exit")

    await repl_module.repl_v2(_session(runtime), frontend)

    assert frontend.rollback_shortcut_flags == [True]


@pytest.mark.asyncio
async def test_bare_exit_command_exits(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()

    result = await _handle_command("exit", runtime, frontend)

    assert result == "exit"
    assert frontend.info_messages[0] == "Goodbye. You can resume this run with:"


@pytest.mark.asyncio
async def test_attach_command_adds_pending_attachment_and_clear_removes_it(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    pending = []

    await _handle_command(f"/attach {image_path}", runtime, frontend, pending_attachments=pending)
    await _handle_command("/clear", runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert frontend.info_messages[0] == "attached: image.png"
    assert frontend.info_messages[1] == "conversation cleared."


@pytest.mark.asyncio
async def test_attach_command_accepts_double_quoted_path_with_spaces(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    image_dir = tmp_path / "image dir"
    image_dir.mkdir()
    image_path = image_dir / "image file.png"
    image_path.write_bytes(b"png bytes")
    pending = []

    await _handle_command(f'/attach "{image_path}"', runtime, frontend, pending_attachments=pending)

    assert len(pending) == 1
    assert pending[0].path == image_path
    assert frontend.info_messages[0] == "attached: image file.png"
    assert frontend.error_messages == []


@pytest.mark.asyncio
async def test_attach_command_accepts_single_quoted_path_with_spaces(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    image_dir = tmp_path / "image dir"
    image_dir.mkdir()
    image_path = image_dir / "single quoted.png"
    image_path.write_bytes(b"png bytes")
    pending = []

    await _handle_command(f"/attach '{image_path}'", runtime, frontend, pending_attachments=pending)

    assert len(pending) == 1
    assert pending[0].path == image_path
    assert frontend.info_messages[0] == "attached: single quoted.png"
    assert frontend.error_messages == []


@pytest.mark.asyncio
async def test_attach_command_reports_usage_when_path_missing(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    pending = []

    await _handle_command("/attach", runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert "usage: /attach <path>" in frontend.info_messages
    assert frontend.error_messages == []


@pytest.mark.asyncio
async def test_attach_command_rejects_unmatched_quote(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    pending = []

    await _handle_command('/attach "unterminated image.png', runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert frontend.error_messages == ["No closing quotation"]
    assert frontend.info_messages == []


def test_parse_attach_path_arg_preserves_windows_backslashes():
    assert _parse_attach_path_arg(r"/attach C:\Users\me\image.png") == r"C:\Users\me\image.png"
    assert (
        _parse_attach_path_arg(r'/attach "C:\Users\me\My Images\image file.png"')
        == r"C:\Users\me\My Images\image file.png"
    )


@pytest.mark.asyncio
async def test_attach_command_rejects_non_image_without_pending_attachment(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    document_path = tmp_path / "doc.txt"
    document_path.write_text("hello", encoding="utf-8")
    pending = []

    await _handle_command(f"/attach {document_path}", runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert frontend.error_messages == ["file attachments are not supported yet; only image attachments are supported"]


@pytest.mark.asyncio
async def test_attach_command_rejects_oversized_image_without_pending_attachment(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()
    image_path = tmp_path / "large.png"
    image_path.write_bytes(b"x" * (MAX_IMAGE_ATTACHMENT_BYTES + 1))
    pending = []

    await _handle_command(f"/attach {image_path}", runtime, frontend, pending_attachments=pending)

    assert pending == []
    assert frontend.error_messages == [
        f"image attachment exceeds maximum size of {MAX_IMAGE_ATTACHMENT_BYTES} bytes"
    ]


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
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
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
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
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
async def test_repl_submission_attachments_do_not_leak_through_commands(tmp_path):
    # A paste bound to a command that sends no message (/approval, /help, a
    # typo, …) must be discarded with a notice — never silently forwarded to
    # the NEXT message.
    runtime = _runtime(tmp_path)
    llm = CaptureMessagesLLM()
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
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
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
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
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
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
async def test_repl_attach_pending_survives_intervening_command(tmp_path):
    # /attach keeps its old semantics: the queued spec belongs to no specific
    # submission, so the reclaim must not touch it across command detours.
    runtime = _runtime(tmp_path)
    llm = CaptureMessagesLLM()
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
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


@pytest.mark.asyncio
async def test_manual_compact_transcript_uses_attachment_summary_not_payload(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    runtime.history.append_message(ingest_user_attachments("describe", [image_path], runtime.run.artifacts))

    await run_manual_compact_v2(runtime, RecordingReplUI())

    assert "Attachments:" in llm.transcripts[0]
    assert "image.png" in llm.transcripts[0]
    assert "cG5nIGJ5dGVz" not in llm.transcripts[0]


# ── /compact 分级(第一级工具结果淘汰) ────────────────────────────────────────


def _stale_tool_observation(text: str) -> ToolObservation:
    return ToolObservation(
        tool_call_id="call-stale",
        tool_name="bash",
        arguments={"command": "cat big.log"},
        result=ToolResult(status="ok", text=text),
    )


@pytest.mark.asyncio
async def test_manual_compact_skips_llm_when_eviction_is_enough(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.token_budget = 20000
    runtime.compact_threshold = 0.5
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "task one"}))
    runtime.history.append_tool_observation(_stale_tool_observation("beta " * 15000))
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "task two"}))

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert "LLM compaction skipped" in result.message
    assert llm.modes == []  # 没有任何 LLM 调用
    markers = list(runtime.history.items(kind=HistoryItemKind.EVICTION))
    assert len(markers) == 1
    assert not list(runtime.history.items(kind=HistoryItemKind.SUMMARY))


@pytest.mark.asyncio
async def test_manual_compact_runs_llm_on_evicted_view_when_still_over_trigger(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.token_budget = 20000
    runtime.compact_threshold = 0.5
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "alpha " * 15000}))  # 不可淘汰
    runtime.history.append_tool_observation(_stale_tool_observation("beta " * 15000))
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "task two"}))

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert "then compacted" in result.message
    assert llm.modes == ["compact"]
    # flat transcript 用淘汰后视图
    assert "[tool result evicted from context]" in llm.transcripts[0]
    assert "beta beta" not in llm.transcripts[0]
    assert len(list(runtime.history.items(kind=HistoryItemKind.EVICTION))) == 1
    assert len(list(runtime.history.items(kind=HistoryItemKind.SUMMARY))) == 1


@pytest.mark.asyncio
async def test_manual_compact_reports_nothing_to_do_on_small_context(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert "nothing to compact" in result.message
    assert llm.modes == []
    assert not list(runtime.history.items(kind=HistoryItemKind.EVICTION))
    assert not list(runtime.history.items(kind=HistoryItemKind.SUMMARY))


@pytest.mark.asyncio
async def test_manual_compact_skip_path_still_cancels_pending_tools(tmp_path):
    """skip 路径也是用户输入边界:被中断 turn 的 pending 工具调用必须取消,
    不能活过一次"成功"的 /compact 再被裸 /resume 真正执行。"""
    from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY

    runtime = _runtime(tmp_path)
    runtime.history.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "echo", "arguments": '{"text": "pending"}'},
                    }
                ],
            }
        )
    )
    runtime.run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments='{"text": "pending"}')]
    runtime.run.state.current_node = "tools"
    runtime.run.state.data[COMPACT_COMPLETED_KEY] = True
    runtime.force_compact = True
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert llm.modes == []  # 小上下文 → skip 路径,无 LLM 调用
    assert runtime.run.state.pending_tool_calls == []
    observations = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(observations) == 1
    assert observations[0].content.result.status == "denied"
    assert "manual /compact" in observations[0].content.result.text
    # 被裁的 turn 不可再 resume,/resume 不会执行已取消的调用
    assert runtime.can_resume() is False
    # 陈旧压缩标志按 /compact 的既有约定重置
    assert COMPACT_COMPLETED_KEY not in runtime.run.state.data
    assert runtime.force_compact is False


@pytest.mark.asyncio
async def test_manual_compact_skip_path_consumes_interrupted_execution_position(tmp_path):
    """无 pending 但停在可恢复非 human 节点:skip 路径同样消费执行位置,
    裸 /resume 不会继续用户以为已被 /compact 替代的旧轮次。"""
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "small task"}))
    runtime.run.state.current_node = "llm"  # Ctrl+C 停在 llm,无 pending
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = "user pressed Ctrl+C"
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert llm.modes == []
    # 终态与图路径统一:human 等待,/runs 显示 waiting,不可 resume
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
    assert runtime.can_resume() is False


@pytest.mark.asyncio
async def test_manual_compact_skip_path_clears_stale_manual_compact_resume_graph(tmp_path):
    """被中断的 manual compact 留下的 resume graph 指针也被消费:
    否则 /resume 会去跑一次刚被告知已跳过的全量压缩。"""
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "small task"}))
    runtime.run.state.current_node = "compact"
    runtime.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert llm.modes == []
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
    assert RESUME_GRAPH_KEY not in runtime.run.state.data
    assert runtime.can_resume() is False


@pytest.mark.asyncio
async def test_compact_blocked_while_run_active_leaves_state_untouched(tmp_path):
    """第一级也在 _run_turn 的并发守卫之内:一次运行进行中的 /compact
    必须先被 blocked,不能先作废在跑 turn 的 pending 与执行位置。"""
    runtime = _runtime(tmp_path)
    runtime.run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments="{}")]
    runtime.run.state.current_node = "tools"
    session = _session(runtime)

    async def never_finishes():
        await asyncio.sleep(30)

    task = asyncio.create_task(never_finishes())
    session._active_task = task
    try:
        result = await session.compact()
    finally:
        task.cancel()

    assert result.status == "blocked"
    assert runtime.run.state.pending_tool_calls  # 未被作废
    assert runtime.run.state.current_node == "tools"
    assert not list(runtime.history.items(kind=HistoryItemKind.EVICTION))


@pytest.mark.asyncio
async def test_manual_compact_force_bypasses_tiering(tmp_path):
    """/compact force:跳过分级,预算内也直接全量 LLM 压缩(旧语义直通)。"""
    runtime = _runtime(tmp_path)  # 默认预算,小上下文本会走 skip 路径
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))

    result = await _session(runtime).compact(force=True)

    assert result.status == "ok"
    assert result.message == "conversation compacted."
    assert llm.modes == ["compact"]
    assert not list(runtime.history.items(kind=HistoryItemKind.EVICTION))
    assert len(list(runtime.history.items(kind=HistoryItemKind.SUMMARY))) == 1


@pytest.mark.asyncio
async def test_compact_force_command_parses_and_runs_full_compaction(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))
    frontend = RecordingReplUI()

    await _handle_command("/compact force", runtime, frontend)

    assert llm.modes == ["compact"]
    assert "conversation compacted." in frontend.info_messages


@pytest.mark.asyncio
async def test_compact_rejects_unknown_argument(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    frontend = RecordingReplUI()

    await _handle_command("/compact hard", runtime, frontend)

    assert any("usage: /compact" in message for message in frontend.error_messages)
    assert llm.modes == []


def test_manual_compact_input_boundary_reports_state_changes(tmp_path):
    """边界清理弹掉的持久化标志要能触发 skip 路径的 checkpoint。"""
    from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY

    runtime = _runtime(tmp_path)
    assert runtime._manual_compact_input_boundary() is False
    runtime.run.state.data[COMPACT_COMPLETED_KEY] = True
    assert runtime._manual_compact_input_boundary() is True
    assert COMPACT_COMPLETED_KEY not in runtime.run.state.data


@pytest.mark.asyncio
async def test_manual_compact_skip_path_preserves_waiting_human_state(tmp_path):
    """常见场景(运行停在 human 等输入)下 skip 路径不动运行状态:
    终态与全量压缩跑完后一致,仍在 human 等待。"""
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert llm.modes == []
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True


@pytest.mark.asyncio
async def test_manual_compact_zero_budget_keeps_legacy_full_compaction(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.token_budget = 0  # 计数关闭:分级不可用,保持旧行为
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))
    runtime.history.append_tool_observation(_stale_tool_observation("beta " * 15000))

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert result.message == "conversation compacted."
    assert llm.modes == ["compact"]
    assert not list(runtime.history.items(kind=HistoryItemKind.EVICTION))
    assert len(list(runtime.history.items(kind=HistoryItemKind.SUMMARY))) == 1


@pytest.mark.asyncio
async def test_checkpoints_command_lists_current_run_checkpoints(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.create_run_checkpoint(kind="turn_start", summary="write code")
    runtime.create_run_checkpoint(kind="node_boundary")
    runtime.create_run_checkpoint(kind="manual_save")
    frontend = RecordingReplUI()

    await _handle_command("/checkpoints", runtime, frontend)

    output = "\n".join(frontend.info_messages)
    assert frontend.info_messages[0] == "conversation checkpoints:"
    assert "write code" in output
    assert "node_boundary" not in output
    assert "manual_save" not in output
    assert "#1" not in output


@pytest.mark.asyncio
async def test_rollback_last_turn_restores_checkpoint_snapshot(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    frontend = RollbackSelectingReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert _message_texts(runtime.history) == ["before"]
    assert any("rollback applied" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_rollback_success_reprints_run_replay(tmp_path):
    # 回滚成功后像 resume 一样重打完整 transcript，覆盖 scrollback 里的残留。
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))

    class ReplayRecordingRollbackUI(RollbackSelectingReplUI):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.replay_views = []

        def print_run_replay(self, view) -> None:
            self.replay_views.append(view)

    frontend = ReplayRecordingRollbackUI(scope="conversation")
    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert any("rollback applied" in message for message in frontend.info_messages)
    assert len(frontend.replay_views) == 1
    # 重放视图是回滚后的状态：不含已回滚的轮次。
    entry_texts = [getattr(entry, "text", "") for entry in frontend.replay_views[0].entries]
    assert any("before" in text for text in entry_texts)
    assert not any("after" in text for text in entry_texts)


@pytest.mark.asyncio
async def test_rollback_canceled_scope_does_not_reprint_replay(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    class ReplayRecordingRollbackUI(RollbackSelectingReplUI):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.replay_views = []

        def print_run_replay(self, view) -> None:
            self.replay_views.append(view)

    frontend = ReplayRecordingRollbackUI(scope=None)
    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert "rollback canceled." in frontend.info_messages
    assert frontend.replay_views == []


@pytest.mark.asyncio
async def test_rollback_prefills_the_rolled_back_input(tmp_path):
    # 回滚后原文回到输入行，可以改了再发；换行必须原样保留。
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "第一行\n第二行"}))
    frontend = PrefillRollbackReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.prefills == ["第一行\n第二行"]
    assert _message_texts(runtime.history) == ["before"]


@pytest.mark.asyncio
async def test_rollback_canceled_scope_does_not_prefill(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "keep me"}))
    frontend = PrefillRollbackReplUI(scope=None)

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.prefills == []


@pytest.mark.asyncio
async def test_rollback_prefill_reports_unrestored_attachments(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(
        ingest_user_attachments(
            "看这张图",
            [AttachmentSpec(data=b"png bytes", mime_type="image/png")],
            runtime.run.artifacts,
        )
    )
    frontend = PrefillRollbackReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.prefills == ["看这张图"]
    assert any("attachments were not restored" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_rollback_reports_attachments_for_an_attachment_only_turn(tmp_path):
    # 空提示词 + 附件（SDK 才造得出）回填不出文字；这行提示是用户唯一
    # 能看出"那一轮确实有东西、只是还不回来"的线索，不能被空文本跳过。
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(
        ingest_user_attachments(
            "",
            [AttachmentSpec(data=b"png bytes", mime_type="image/png")],
            runtime.run.artifacts,
        )
    )
    frontend = PrefillRollbackReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.prefills == []
    assert any("attachments were not restored" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_rollback_succeeds_when_ui_cannot_prefill(tmp_path):
    # duck-typed UI without the optional surface: rollback still applies.
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "drop me"}))
    frontend = RollbackSelectingReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert any("rollback applied" in message for message in frontend.info_messages)
    assert _message_texts(runtime.history) == []


@pytest.mark.asyncio
async def test_rollback_without_args_uses_checkpoint_selection(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    selected = runtime.create_run_checkpoint(kind="turn_start", summary="selected request")
    assert selected is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    runtime.create_run_checkpoint(kind="node_boundary")
    frontend = RollbackSelectingReplUI(selected_checkpoint_id=selected.checkpoint_id, scope="conversation")

    await _handle_command("/rollback", runtime, frontend)

    assert frontend.checkpoint_view is not None
    assert [row.checkpoint_id for row in frontend.checkpoint_view.checkpoints] == [selected.checkpoint_id]
    assert _message_texts(runtime.history) == ["before"]


@pytest.mark.asyncio
async def test_rollback_hides_current_rollback_baseline_from_default_selection(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    first = runtime.create_run_checkpoint(kind="turn_start", summary="first request")
    assert first is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "first"}))
    second = runtime.create_run_checkpoint(kind="turn_start", summary="second request")
    assert second is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "second"}))

    result = runtime.rollback(second.checkpoint_id, restore_workspace=False)

    assert result.applied is True
    frontend = RecordingReplUI()
    await _handle_command("/checkpoints", runtime, frontend)
    output = "\n".join(frontend.info_messages)
    assert "first request" in output
    assert "second request" not in output

    rollback_frontend = RollbackSelectingReplUI(scope=None)
    await _handle_command("/rollback", runtime, rollback_frontend)
    assert rollback_frontend.checkpoint_view is not None
    assert [row.checkpoint_id for row in rollback_frontend.checkpoint_view.checkpoints] == [first.checkpoint_id]
    assert "rollback canceled." in rollback_frontend.info_messages

    explicit_frontend = RollbackSelectingReplUI(scope="conversation")
    await _handle_command(f"/rollback {second.checkpoint_id}", runtime, explicit_frontend)
    assert explicit_frontend.checkpoint_view is None
    assert any("rollback applied" in message for message in explicit_frontend.info_messages)


@pytest.mark.asyncio
async def test_rollback_cancel_target_selection(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start", summary="request")
    assert checkpoint is not None
    frontend = RollbackSelectingReplUI(selected_checkpoint_id=None, scope="conversation")
    frontend.selected_checkpoint_id = None

    async def cancel_selection(view: CheckpointsView) -> str | None:
        frontend.checkpoint_view = view
        return None

    frontend.select_checkpoint = cancel_selection

    await _handle_command("/rollback", runtime, frontend)

    assert "rollback canceled." in frontend.info_messages
    assert frontend.scope_requests == 0


@pytest.mark.asyncio
async def test_rollback_cancel_scope_selection(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    frontend = RollbackSelectingReplUI(scope=None)

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert "rollback canceled." in frontend.info_messages
    assert _message_texts(runtime.history) == ["before", "after"]


@pytest.mark.asyncio
async def test_rollback_conversation_only_keeps_workspace_files(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    target = _record_created_file_mutation(tmp_path, runtime, checkpoint.checkpoint_id, "new")
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    frontend = RollbackSelectingReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert target.read_text(encoding="utf-8") == "new"
    assert _message_texts(runtime.history) == ["before"]
    assert runtime.run_store.list_workspace_mutations(runtime.run.id, after_sequence=checkpoint.sequence) == []
    assert any("workspace files unchanged" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_rollback_all_restores_workspace_files(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    target = _record_created_file_mutation(tmp_path, runtime, checkpoint.checkpoint_id, "new")
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    frontend = RollbackSelectingReplUI(scope="all")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert not target.exists()
    assert _message_texts(runtime.history) == ["before"]
    assert any("file operation(s) restored" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_rollback_all_blocks_conflicts_but_conversation_only_applies(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    target = _record_created_file_mutation(tmp_path, runtime, checkpoint.checkpoint_id, "new")
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    target.write_text("user changed it", encoding="utf-8")
    frontend = RollbackSelectingReplUI(scope="all")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert target.read_text(encoding="utf-8") == "user changed it"
    assert any("rollback blocked by conflicts" in message for message in frontend.info_messages)
    assert _message_texts(runtime.history) == ["before", "after"]

    frontend = RollbackSelectingReplUI(scope="conversation")
    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert target.read_text(encoding="utf-8") == "user changed it"
    assert _message_texts(runtime.history) == ["before"]


@pytest.mark.asyncio
async def test_compact_command_runs_immediately_and_waits_for_human(tmp_path):
    runtime = _runtime(tmp_path)
    # 计数关闭 → 分级不可用,小上下文也直接跑全量压缩(旧语义);
    # 这里验证的是 compact 图本身的行为,分级判定有自己的测试。
    runtime.token_budget = 0
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing request"}))
    llm = CompactOnlyLLM("manual compacted")
    _install_compact_llm(runtime, llm)
    frontend = RecordingReplUI()

    await _handle_command("/compact", runtime, frontend)

    texts = _message_texts(runtime.history)
    # The engine appends its compaction notice behind the summary.
    assert texts[0] == "existing request"
    assert len(texts) == 2 and "not a transcript" in texts[1]
    assert [item.content for item in runtime.history.items(kind=HistoryItemKind.SUMMARY)] == ["manual compacted"]
    assert [step.node_id for step in runtime.run.state.steps] == ["compact", "human"]
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
    assert llm.modes == ["compact"]
    assert runtime.is_resume_graph(MANUAL_COMPACT_GRAPH) is False
    assert "conversation compacted." in frontend.info_messages


@pytest.mark.asyncio
async def test_manual_compact_completion_flag_cleared_by_next_user_turn(tmp_path):
    from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY

    runtime = _runtime(tmp_path)
    runtime.token_budget = 0  # 关闭分级,保证 compact 图实际运行
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing request"}))
    _install_compact_llm(runtime, CompactOnlyLLM("manual compacted"))

    await _handle_command("/compact", runtime, RecordingReplUI())

    # The manual compact graph has no gate to consume the completion flag.
    assert runtime.run.state.data.get(COMPACT_COMPLETED_KEY) is True

    # New user input brings new compactable material; a lingering flag would
    # make the gate skip a needed compaction and ship the oversized context.
    runtime.begin_turn("huge new message")
    assert COMPACT_COMPLETED_KEY not in runtime.run.state.data


@pytest.mark.asyncio
async def test_compact_command_stop_does_not_print_compacted(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    started = asyncio.Event()
    frontend = StopReplUI(started)

    async def fake_manual_compact(self, *, force=False):
        assert self.runtime is runtime
        self._active_task = asyncio.current_task()
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(AgentSession, "compact", fake_manual_compact)

    await _handle_command("/compact", runtime, frontend)

    assert "stopped current turn." in frontend.info_messages
    assert "conversation compacted." not in frontend.info_messages
    assert list(runtime.history.items(kind=HistoryItemKind.SUMMARY)) == []


@pytest.mark.asyncio
async def test_manual_compact_cancels_pending_tools_before_summary(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "echo", "arguments": '{"text": "pending"}'},
                    }
                ],
            }
        )
    )
    runtime.run.state.pending_tool_calls = [ToolCall(id="call_1", name="echo", arguments='{"text": "pending"}')]
    runtime.run.state.current_node = "tools"
    llm = CompactOnlyLLM("pending canceled")
    _install_compact_llm(runtime, llm)

    await run_manual_compact_v2(runtime, RecordingReplUI())

    observations = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(observations) == 1
    assert observations[0].content.result.status == "denied"
    assert (
        observations[0].content.result.text
        == "Tool execution was canceled: manual /compact requested before pending tool execution completed"
    )
    assert runtime.run.state.pending_tool_calls == []
    assert [item.content for item in runtime.history.items(kind=HistoryItemKind.SUMMARY)] == ["pending canceled"]
    assert "manual /compact requested before pending tool execution completed" in llm.transcripts[0]


@pytest.mark.asyncio
async def test_manual_compact_clears_deferred_force_compact(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing"}))
    runtime.force_compact = True
    llm = CompactOnlyLLM("forced flag cleared")
    _install_compact_llm(runtime, llm)

    await run_manual_compact_v2(runtime, RecordingReplUI())

    assert runtime.force_compact is False
    assert runtime.run.state.data.get("force_compact") is None
    assert runtime.is_resume_graph(MANUAL_COMPACT_GRAPH) is False
    assert [step.node_id for step in runtime.run.state.steps] == ["compact", "human"]


@pytest.mark.asyncio
async def test_manual_compact_cancel_preserves_resume_graph(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing"}))
    llm = BlockingCompactLLM()
    _install_compact_llm(runtime, llm)

    task = asyncio.create_task(run_manual_compact_v2(runtime, RecordingReplUI()))
    await llm.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runtime.is_resume_graph(MANUAL_COMPACT_GRAPH) is True
    assert runtime.run.state.current_node == "compact"
    assert runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] == (
        "execution was canceled before the pending tool call received a result"
    )
    assert list(runtime.history.items(kind=HistoryItemKind.SUMMARY)) == []


@pytest.mark.asyncio
async def test_run_with_stop_marks_user_stop_and_cancels_turn(tmp_path):
    runtime = _runtime(tmp_path)
    llm = BlockingReactLLM()
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
    session = AgentSession(runtime)
    frontend = StopReplUI(llm.started)

    result = await repl_module._run_with_stop(session, frontend, lambda: session.submit_message("hello"))

    assert result is not None
    assert result.status == "stopped"
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in runtime.run.state.data
    assert runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] == "test stop signal"


@pytest.mark.asyncio
async def test_run_with_stop_autosave_clears_transient_user_stop(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    llm = BlockingReactLLM()
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
    session = AgentSession(runtime)
    frontend = StopReplUI(llm.started)

    result = await repl_module._run_with_stop(session, frontend, lambda: session.submit_message("hello"))

    assert result is not None
    assert result.status == "stopped"
    restored = _runtime(tmp_path)
    restored.load_run(runtime.run.id)

    assert InterruptStateKey.USER_STOP_REQUESTED.value not in restored.run.state.data
    assert restored.run.state.data[InterruptStateKey.CANCEL_REASON.value] == "test stop signal"


@pytest.mark.asyncio
async def test_run_with_stop_waits_for_stop_listener_cleanup(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    frontend = CleanupReplUI()

    async def short_turn():
        return SessionCommandResult("ok", "done", runtime.run)

    result = await repl_module._run_with_stop(session, frontend, short_turn)

    assert result == SessionCommandResult("ok", "done", runtime.run)
    assert frontend.cleaned_up.is_set()


@pytest.mark.asyncio
async def test_run_with_stop_propagates_stop_listener_failure(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    frontend = FailingStopReplUI()
    turn_cancelled = asyncio.Event()

    async def long_turn():
        try:
            await asyncio.sleep(30)
        finally:
            turn_cancelled.set()
        return SessionCommandResult("ok", run=runtime.run)

    with pytest.raises(RuntimeError, match="stop listener failed"):
        await repl_module._run_with_stop(session, frontend, long_turn)

    assert turn_cancelled.is_set()
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in runtime.run.state.data


@pytest.mark.asyncio
async def test_repl_message_stop_prints_feedback(tmp_path):
    runtime = _runtime(tmp_path)
    llm = BlockingReactLLM()
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
    session = AgentSession(runtime)
    frontend = StopPromptingReplUI(["hello", "/exit"], llm.started)

    await repl_module.repl_v2(session, frontend)

    assert "stopped current turn." in frontend.info_messages


@pytest.mark.asyncio
async def test_plan_command_stop_prints_feedback(tmp_path):
    runtime = _runtime(tmp_path)
    llm = BlockingReactLLM()
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
    frontend = StopReplUI(llm.started)

    await _handle_command("@planner make a plan", runtime, frontend)

    assert "stopped current turn." in frontend.info_messages


@pytest.mark.asyncio
async def test_skill_command_can_be_stopped(tmp_path):
    skill_dir = tmp_path / ".austere" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\ndescription: demo skill\n---\nFollow these steps.",
        encoding="utf-8",
    )
    runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=tmp_path,
        instructions=InstructionBundle(),
    )
    llm = BlockingReactLLM()
    runtime.model_router = SingleModelRouter(llm)
    runtime.executor = ToolExecutor(LocalToolProvider())
    frontend = StopReplUI(llm.started)

    await _handle_command("/skill demo do it", runtime, frontend)

    assert "stopped current turn." in frontend.info_messages
    assert InterruptStateKey.USER_STOP_REQUESTED.value not in runtime.run.state.data
    assert _message_texts(runtime.history)


@pytest.mark.asyncio
async def test_resume_command_with_run_id_loads_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved"}))
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    await _handle_command(f"/resume {snapshot.run_id}", runtime, RecordingReplUI())

    assert runtime.run.id == snapshot.run_id
    assert _message_texts(runtime.history) == ["saved"]


@pytest.mark.asyncio
async def test_resume_command_with_run_id_continues_resumable_run(tmp_path, monkeypatch):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved"}))
    saved_runtime.run.state.current_node = "llm"
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    resumed = False

    async def fake_resume_current(self):
        nonlocal resumed
        resumed = True
        assert self.runtime.run.id == snapshot.run_id
        return SessionCommandResult("ok", "resumed", self.runtime.run)

    monkeypatch.setattr(AgentSession, "resume_current", fake_resume_current)

    frontend = RecordingReplUI()
    await _handle_command(f"/resume {snapshot.run_id}", runtime, frontend)

    assert runtime.run.id == snapshot.run_id
    assert resumed is True
    assert "resumed" in frontend.info_messages


@pytest.mark.asyncio
async def test_repl_resume_startup_continues_resumable_run(tmp_path, monkeypatch):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved"}))
    saved_runtime.run.state.current_node = "llm"
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    resumed = False

    async def fake_resume_current(self):
        nonlocal resumed
        resumed = True
        assert self.runtime.run.id == snapshot.run_id
        return SessionCommandResult("ok", "resumed", self.runtime.run)

    monkeypatch.setattr(AgentSession, "resume_current", fake_resume_current)

    await repl_module.repl_v2(session, SinglePromptReplUI("/exit"), resume_run_id=snapshot.run_id)

    assert runtime.run.id == snapshot.run_id
    assert resumed is True


@pytest.mark.asyncio
async def test_resume_command_latest_loads_latest_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "older"}))
    saved_runtime.save_run()
    time.sleep(0.001)
    saved_runtime.run = Run(id="newer-run", history=HistoryStore())
    saved_runtime.history = saved_runtime.run.history
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "newer"}))
    newer = saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    await _handle_command("/resume latest", runtime, RecordingReplUI())

    assert runtime.run.id == newer.run_id
    assert _message_texts(runtime.history) == ["newer"]


@pytest.mark.asyncio
async def test_resume_command_without_id_resumes_current_run_before_saved_selection(tmp_path, monkeypatch):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved"}))
    saved = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "llm"
    frontend = SelectingReplUI(saved.run_id)
    resumed = False

    async def fake_resume(self):
        nonlocal resumed
        resumed = True
        assert self.runtime is runtime
        return SessionCommandResult("ok", run=self.runtime.run)

    monkeypatch.setattr(AgentSession, "resume_current", fake_resume)

    await _handle_command("/resume", runtime, frontend)

    assert resumed is True
    assert frontend.selection_view is None
    assert runtime.run.id != saved.run_id


@pytest.mark.asyncio
async def test_resume_command_dispatches_manual_compact_run(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "compact"
    runtime.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
    frontend = RecordingReplUI()
    manual_resumed = False
    react_resumed = False

    async def fake_manual_resume(self):
        nonlocal manual_resumed
        manual_resumed = True
        assert self.runtime is runtime
        return SessionCommandResult("ok", run=self.runtime.run)

    async def fake_react_resume(self):
        nonlocal react_resumed
        react_resumed = True
        return SessionCommandResult("ok", run=self.runtime.run)

    async def fake_resume_current(self):
        if self.runtime.is_resume_graph(MANUAL_COMPACT_GRAPH):
            return await fake_manual_resume(self)
        return await fake_react_resume(self)

    monkeypatch.setattr(AgentSession, "resume_current", fake_resume_current)

    await _handle_command("/resume", runtime, frontend)

    assert manual_resumed is True
    assert react_resumed is False


@pytest.mark.asyncio
async def test_resume_command_continues_manual_compact_to_human(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "existing"}))
    runtime.run.state.current_node = "compact"
    runtime.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
    llm = CompactOnlyLLM("resumed manual compact")
    _install_compact_llm(runtime, llm)

    await _handle_command("/resume", runtime, RecordingReplUI())

    assert [step.node_id for step in runtime.run.state.steps] == ["compact", "human"]
    assert [item.content for item in runtime.history.items(kind=HistoryItemKind.SUMMARY)] == ["resumed manual compact"]
    assert runtime.run.state.current_node == "human"
    assert is_waiting_for_human(runtime.run.state) is True
    assert runtime.is_resume_graph(MANUAL_COMPACT_GRAPH) is False
    assert llm.modes == ["compact"]


@pytest.mark.asyncio
async def test_resume_command_without_id_selects_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "older"}))
    older = saved_runtime.save_run()
    time.sleep(0.001)

    saved_runtime.run = Run(id="unresumable-run", history=HistoryStore())
    saved_runtime.history = saved_runtime.run.history
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved without node"}))
    saved_runtime.save_run()
    time.sleep(0.001)

    saved_runtime.run = Run(id="done-run", history=HistoryStore())
    saved_runtime.history = saved_runtime.run.history
    saved_runtime.run.state.done = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "done"}))
    saved_runtime.save_run()
    time.sleep(0.001)

    saved_runtime.run = Run(id="newer-run", history=HistoryStore())
    saved_runtime.history = saved_runtime.run.history
    saved_runtime.run.state.current_node = "human"
    saved_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "newer"}))
    newer = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    frontend = SelectingReplUI(newer.run_id)

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is not None
    assert [run.run_id for run in frontend.selection_view.runs] == [
        newer.run_id,
        "done-run",
        "unresumable-run",
        older.run_id,
    ]
    assert runtime.run.id == newer.run_id
    assert _message_texts(runtime.history) == ["newer"]


@pytest.mark.asyncio
async def test_resume_command_without_id_lists_more_than_one_page(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_ids: list[str] = []
    for index in range(7):
        saved_runtime.run = Run(id=f"run-{index}", history=HistoryStore())
        saved_runtime.history = saved_runtime.run.history
        saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": f"run {index}"}))
        saved_ids.append(saved_runtime.save_run().run_id)

    runtime = _runtime(tmp_path)
    frontend = SelectingReplUI("run-6")

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is not None
    assert [run.run_id for run in frontend.selection_view.runs] == list(reversed(saved_ids))
    assert runtime.run.id == "run-6"


@pytest.mark.asyncio
async def test_resume_command_without_id_loads_done_run_without_resuming(tmp_path, monkeypatch):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run = Run(id="done-run", history=HistoryStore())
    saved_runtime.history = saved_runtime.run.history
    saved_runtime.run.state.done = True
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "done"}))
    saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    async def fail_resume_current(self):
        raise AssertionError("done run should load without auto-resume")

    monkeypatch.setattr(AgentSession, "resume_current", fail_resume_current)
    frontend = SelectingReplUI("done-run")

    await _handle_command("/resume", runtime, frontend)

    assert runtime.run.id == "done-run"
    assert _message_texts(runtime.history) == ["done"]


@pytest.mark.asyncio
async def test_resume_command_without_id_shows_only_current_workspace_runs(tmp_path):
    saved_workspace = tmp_path / "saved"
    current_workspace = tmp_path / "current"
    saved_workspace.mkdir()
    current_workspace.mkdir()
    other_runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=saved_workspace,
        instructions=InstructionBundle(),
    )
    other_runtime.run.state.current_node = "human"
    other_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    other_runtime.history.append_message(llm_from_dict({"role": "user", "content": "elsewhere"}))
    other_runtime.save_run()

    current_runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=current_workspace,
        instructions=InstructionBundle(),
    )
    current_runtime.run.state.current_node = "human"
    current_runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    current_runtime.history.append_message(llm_from_dict({"role": "user", "content": "current"}))
    current = current_runtime.save_run()

    runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=current_workspace,
        instructions=InstructionBundle(),
    )
    frontend = SelectingReplUI(current.run_id)

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is not None
    assert [run.run_id for run in frontend.selection_view.runs] == [current.run_id]
    assert runtime.run.id == current.run_id


@pytest.mark.asyncio
async def test_resume_command_without_saved_runs_reports_empty(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = SelectingReplUI(None)

    await _handle_command("/resume", runtime, frontend)

    assert frontend.selection_view is None
    assert "no saved runs to load or resume. Use /resume <run_id> if you know the id." in frontend.info_messages


@pytest.mark.asyncio
async def test_resume_latest_reports_workspace_fallback(tmp_path):
    saved_workspace = tmp_path / "saved"
    current_workspace = tmp_path / "current"
    saved_workspace.mkdir()
    current_workspace.mkdir()
    saved_runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=saved_workspace,
        instructions=InstructionBundle(),
    )
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "saved elsewhere"}))
    saved = saved_runtime.save_run()

    runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed", "base_url": "http://127.0.0.1/v1"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=current_workspace,
        instructions=InstructionBundle(),
    )
    frontend = RecordingReplUI()

    await _handle_command("/resume latest", runtime, frontend)

    assert runtime.run.id == saved.run_id
    assert any("no saved run matched the current workspace" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_resume_command_reports_pending_tool_availability_warning(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.run.state.current_node = "tools"
    saved_runtime.run.state.pending_tool_calls = [
        ToolCall(id="call_missing", name="missing_tool", arguments="{}"),
    ]
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)
    runtime.executor = ToolExecutor(LocalToolProvider())
    frontend = RecordingReplUI()

    await _handle_command(f"/resume {snapshot.run_id}", runtime, frontend)

    assert any("missing_tool" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_delete_run_command_deletes_specific_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "delete me"}))
    snapshot = saved_runtime.save_run()
    frontend = RecordingReplUI()

    await _handle_command(f"/delete-run {snapshot.run_id}", saved_runtime, frontend)

    with pytest.raises(FileNotFoundError):
        saved_runtime.load_run(snapshot.run_id)
    assert f"deleted run: {snapshot.run_id}" in frontend.info_messages


@pytest.mark.asyncio
async def test_delete_run_command_rejects_latest_alias(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()

    await _handle_command("/delete-run latest", runtime, frontend)

    assert "usage: /delete-run <run_id>" in frontend.info_messages


@pytest.mark.asyncio
async def test_prune_runs_done_deletes_only_completed_runs(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.done = True
    done = runtime.save_run()
    runtime.run = Run(id="waiting-run", history=HistoryStore())
    runtime.history = runtime.run.history
    runtime.run.state.current_node = "human"
    waiting = runtime.save_run()
    frontend = RecordingReplUI()

    await _handle_command("/prune-runs --done", runtime, frontend)

    assert [record.run_id for record in runtime.list_saved_run_records()] == [waiting.run_id]
    assert "deleted 1 completed run(s)." in frontend.info_messages
    with pytest.raises(FileNotFoundError):
        runtime.load_run(done.run_id)


# ---------------------------------------------------------------------------
# background wake race


class _FakeBackgroundExits:
    def __init__(self, entries):
        self.entries = list(entries)
        self.marked: list[str] = []
        self.listeners: list[object] = []

    def pending(self, run_id: str):
        return tuple(entry for entry in self.entries if entry.task_id not in self.marked)

    def mark(self, task_ids):
        self.marked.extend(task_ids)


def _install_background_exits(monkeypatch, entries) -> _FakeBackgroundExits:
    fake = _FakeBackgroundExits(entries)
    monkeypatch.setattr(shell_background, "pending_exit_notifications", fake.pending)
    monkeypatch.setattr(shell_background, "mark_exit_notified", fake.mark)
    # Keep repl_v2's enable_background_wake from installing a real global
    # listener that would outlive the test.
    monkeypatch.setattr(shell_background, "set_task_exit_listener", fake.listeners.append)
    return fake


def _bg_task_exit(task_id: str = "abc123") -> shell_background.BackgroundTaskExit:
    return shell_background.BackgroundTaskExit(task_id=task_id, command="sleep 5", pid=4242, exit_code=0)


class WakeCapableReplUI(RecordingReplUI):
    """Blocks the prompt until the wake turn ends, then submits /exit."""

    supports_background_wake = True

    def __init__(self):
        super().__init__()
        self.wake_begins = 0
        self.wake_ends = 0
        self.release_exit = asyncio.Event()

    async def read_submission(self, *, allow_rollback_shortcut: bool = False) -> PromptSubmission:
        await self.release_exit.wait()
        return PromptSubmission(text="/exit")

    def begin_wake_turn_display(self) -> None:
        self.wake_begins += 1

    def end_wake_turn_display(self) -> None:
        self.wake_ends += 1
        self.release_exit.set()


class WakeCapableSubmissionReplUI(SubmissionReplUI):
    supports_background_wake = True

    def __init__(self, submissions):
        super().__init__(submissions)
        self.wake_begins = 0

    def begin_wake_turn_display(self) -> None:
        self.wake_begins += 1

    def end_wake_turn_display(self) -> None:
        return None


@pytest.mark.asyncio
async def test_repl_wake_turn_runs_when_background_task_finishes(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    runtime.model_router = SingleModelRouter(CaptureMessagesLLM())
    runtime.executor = ToolExecutor(LocalToolProvider())
    fake = _install_background_exits(monkeypatch, [_bg_task_exit()])
    session = AgentSession(runtime, background_wake=True)
    frontend = WakeCapableReplUI()

    await asyncio.wait_for(repl_module.repl_v2(session, frontend), timeout=10)

    assert frontend.wake_begins == 1
    assert frontend.wake_ends == 1
    assert fake.marked == ["abc123"]
    # The wake bubble travels as a durable event now (rendered by the TUI
    # handler), emitted after the notification landed in history.
    notified = [event for event in runtime.run.events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED]
    assert [event.payload for event in notified] == [
        {"tasks": [{"task_id": "abc123", "command": "sleep 5", "exit_code": 0}]}
    ]
    # The wake turn opened with the completion reminder and ran the graph.
    assert any("task 'abc123'" in text for text in _message_texts(runtime.history))


@pytest.mark.asyncio
async def test_repl_submission_outranks_pending_wake(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_bg_task_exit()])
    session = AgentSession(runtime, background_wake=True)
    frontend = WakeCapableSubmissionReplUI([])  # immediately submits /exit

    await asyncio.wait_for(repl_module.repl_v2(session, frontend), timeout=10)

    # Both race branches were ready; the submission won and no wake turn ran.
    assert frontend.wake_begins == 0


class InterruptingWakeReplUI(RecordingReplUI):
    """Ctrl+C at the idle prompt while the wake race is armed."""

    supports_background_wake = True

    def begin_wake_turn_display(self) -> None:
        return None

    def end_wake_turn_display(self) -> None:
        return None

    async def read_submission(self, *, allow_rollback_shortcut: bool = False) -> PromptSubmission:
        raise KeyboardInterrupt


@pytest.mark.asyncio
async def test_repl_idle_interrupt_exits_through_the_wake_race(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])  # nothing pending: the doorbell never rings
    session = AgentSession(runtime, background_wake=True)
    frontend = InterruptingWakeReplUI()

    await asyncio.wait_for(repl_module.repl_v2(session, frontend), timeout=10)

    # The interrupt reached repl_v2's exit handler instead of escaping the
    # prompt task and taking the event loop down with it.
    assert frontend.info_messages[0] == "Goodbye. You can resume this run with:"


@pytest.mark.asyncio
async def test_repl_without_wake_capability_never_races(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_bg_task_exit()])
    session = AgentSession(runtime, background_wake=True)
    frontend = SubmissionReplUI([])  # duck-typed fake without the wake surface

    await asyncio.wait_for(repl_module.repl_v2(session, frontend), timeout=10)

    # No wake turn ran: the pending exit was never drained.
    assert fake.marked == []
