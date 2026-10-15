from __future__ import annotations

import asyncio

from austere.app.attachments import (
    PromptSubmission,
)
from austere.app.notices import NoticeView
from austere.app.repl import (
    _handle_command as _session_handle_command,
)
from austere.app.runners import run_manual_compact_v2 as _run_manual_compact_v2
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession, StopSignal
from austere.app.views import ResumeHintView
from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import LLMMessage
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from austere.tui import messages
from tests.helpers.llm_messages import llm_text


def _runtime(tmp_path) -> AgentRuntimeV2:
    return AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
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

    async def generate_stream(self, messages, tools=None, **kwargs):
        if messages and llm_text(messages[-1]) == COMPACT_TASK_MESSAGE:
            self.modes.append("compact")
            self.transcripts.append("\n".join(str(llm_text(message) or "") for message in messages))
            yield StreamChunk(delta_type="text", text=f"<summary>{self.summary}</summary>")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 5})
            return
        self.modes.append("llm")
        yield StreamChunk(delta_type="text", text="unexpected")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 5})


class CaptureMessagesLLM:
    def __init__(self):
        self.messages: list[LLMMessage] = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.messages = list(messages)
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 5})


def _install_compact_llm(runtime: AgentRuntimeV2, llm: CompactOnlyLLM) -> None:
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())


def _session(runtime: AgentRuntimeV2) -> AgentSession:
    return AgentSession(runtime)


async def _handle_command(user_input: str, runtime: AgentRuntimeV2, frontend, **kwargs):
    return await _session_handle_command(user_input, _session(runtime), frontend, **kwargs)


async def run_manual_compact_v2(runtime: AgentRuntimeV2, _frontend=None):
    return await _run_manual_compact_v2(runtime)


class NoticeRecorder:
    """Shared fake surface for structured notices.

    Records each NoticeView and renders it through the real default catalog
    into the same info/error streams as free-text lines, so assertions read
    what the terminal would show and the level -> stream mapping is checked.
    """

    def _init_notices(self) -> None:
        self.notices: list[NoticeView] = []
        self.exit_hints: list[ResumeHintView] = []
        self.restored_steers: list[tuple[str, ...]] = []

    @property
    def notice_codes(self) -> list[str]:
        return [view.code for view in self.notices]

    def print_notice(self, view: NoticeView) -> None:
        self.notices.append(view)
        text = messages.text(f"notice.{view.code}", **view.params)
        if view.level == "error":
            self.print_error(text)
        else:
            self.print_info(text)

    def print_exit_hint(self, view: ResumeHintView) -> None:
        self.exit_hints.append(view)

    def restore_steers(self, texts) -> None:
        self.restored_steers.append(tuple(texts))


class StopReplUI(NoticeRecorder):
    def __init__(self, started: asyncio.Event):
        self.started = started
        self.info_messages: list[str] = []
        self.error_messages: list[str] = []
        self._init_notices()

    async def wait_for_stop_signal(self) -> StopSignal:
        await self.started.wait()
        return StopSignal(reason="test stop signal")

    def print_info(self, message: str) -> None:
        self.info_messages.append(message)

    def print_error(self, message: str) -> None:
        self.error_messages.append(message)

    def print_blank(self) -> None:
        return None

    def print_run_replay(self, view) -> None:
        return None


class RecordingReplUI(NoticeRecorder):
    def __init__(self):
        self.info_messages: list[str] = []
        self.error_messages: list[str] = []
        self.status: dict[str, object] = {}
        self._init_notices()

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


class PromptingReplUI(RecordingReplUI):
    def __init__(self, answers: list[str]):
        super().__init__()
        self.answers = list(answers)

    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str:
        return self.answers.pop(0) if self.answers else ""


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
