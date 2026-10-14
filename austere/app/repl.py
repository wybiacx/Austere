"""Interactive REPL loop built on the platform-neutral AgentSession."""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from austere.app.attachments import AttachmentInput, AttachmentSpec, PromptSubmission, validate_attachment_spec
from austere.app.reasoning import is_native_effort
from austere.app.replay import ReplayView
from austere.app.session import AgentSession, SessionCommandResult, SessionStatus, StopSignal
from austere.app.views import (
    CheckpointsView,
    MessagesView,
    ModelRow,
    ModelsView,
    ModelSwitchView,
    ReasoningOptionsView,
    ResumeHintView,
    RollbackDraft,
    RollbackPreviewView,
    RollbackScope,
    RunsView,
    StatsView,
    SummaryView,
    ToolsView,
    build_rollback_preview_view,
)
from austere.core.llm.errors import request_rejection
from austere.core.llm.retry import LLMRetryExhaustedError


class ReplUI(Protocol):
    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str: ...

    async def read_submission(self, *, allow_rollback_shortcut: bool = False) -> PromptSubmission:
        """Read the primary turn prompt with its bound attachments.

        Implementations without a native attachment channel can delegate:
        wrap ``await self.read_prompt(...)`` in ``PromptSubmission(text=...)``.
        """
        ...

    async def wait_for_stop_signal(self) -> StopSignal: ...
    async def select_model(self, view: ModelsView) -> ModelRow | None: ...
    async def select_reasoning(self, view: ReasoningOptionsView) -> str | None: ...
    async def confirm_model(self, view: ModelSwitchView) -> bool: ...
    def print_model_result(self, view: ModelSwitchView) -> None: ...
    async def select_run(self, view: RunsView) -> str | None: ...
    async def select_checkpoint(self, view: CheckpointsView) -> str | None: ...
    async def select_rollback_scope(self, view: RollbackPreviewView) -> RollbackScope | None: ...
    def print_banner(self, model: str, *, mcp: bool = False, reasoning: str = "default") -> None: ...
    def print_help(self) -> None: ...
    def print_messages(self, view: MessagesView) -> None: ...
    def print_stats(self, view: StatsView) -> None: ...
    def print_tools(self, view: ToolsView) -> None: ...
    def print_runs(self, view: RunsView) -> None: ...
    def print_summary(self, view: SummaryView) -> None: ...
    def print_run_replay(self, view: ReplayView) -> None: ...
    # Optional retained-presentation surfaces; simple text frontends may omit them.
    def replace_transcript(self, view: ReplayView | None) -> None: ...
    def reset_conversation(self, status: SessionStatus) -> bool:
        """Restore the fresh-session UI; return False to use the text fallback."""
        ...

    def print_exit_hint(self, view: ResumeHintView) -> None: ...
    def apply_status(self, status: SessionStatus) -> None: ...
    def print_info(self, message: str) -> None: ...
    def print_error(self, message: str) -> None: ...
    def print_blank(self) -> None: ...

    # Optional input-line surface. The loop calls it through getattr with a
    # default, so duck-typed UIs (test fakes, minimal frontends) may omit it —
    # they then simply never get a prefilled draft after a rollback.
    def prefill_input(self, text: str) -> None: ...

    # Optional: put /steer text a finished turn never delivered back in the
    # input box. Without it the loop prints the text as an info line.
    def restore_steers(self, texts: Sequence[str]) -> None: ...

    # Background-wake surface. The loop reads these via getattr with defaults,
    # so duck-typed UIs (test fakes, minimal frontends) may omit all three —
    # they then simply never race the prompt against the wake doorbell.
    @property
    def supports_background_wake(self) -> bool: ...

    def begin_wake_turn_display(self) -> None: ...
    def end_wake_turn_display(self) -> None: ...


async def repl_v2(
    session: AgentSession,
    repl_ui: ReplUI,
    *,
    resume_run_id: str | None = None,
) -> None:
    if resume_run_id:
        await _load_and_maybe_resume(session, resume_run_id, repl_ui)
    session.enable_background_wake()
    pending_attachments: list[AttachmentInput] = []
    while True:
        try:
            _refresh_session_status(session, repl_ui)
            if session.background_wake and getattr(repl_ui, "supports_background_wake", False):
                submission = await _read_submission_or_run_wake(session, repl_ui)
                if submission is None:
                    # A wake turn ran; re-check status and go back to waiting.
                    continue
            else:
                submission = await repl_ui.read_submission(allow_rollback_shortcut=True)
        except (EOFError, KeyboardInterrupt):
            _print_exit_resume_hint(session, repl_ui)
            return

        user_input = submission.text.strip()
        # Attachments pasted into the input box bind to this submission; merge
        # them ahead of command dispatch so plain messages, /plan, and /skill
        # all pick them up through the existing pending list (same clearing
        # semantics as /attach). Whatever a command path leaves unconsumed is
        # reclaimed below — a paste must never leak into a LATER message.
        pending_attachments.extend(submission.attachments)

        if not user_input:
            _discard_unconsumed_submission_attachments(submission, pending_attachments, repl_ui)
            continue

        if _is_repl_command(user_input):
            result = await _handle_command(
                user_input,
                session,
                repl_ui,
                pending_attachments=pending_attachments,
            )
            _discard_unconsumed_submission_attachments(submission, pending_attachments, repl_ui)
            if result == "exit":
                return
            continue

        repl_ui.print_blank()
        attachments = tuple(pending_attachments)
        landed_before = session.landed_user_input_count
        try:
            result = await _run_with_stop(
                session,
                repl_ui,
                lambda user_input=user_input, attachments=attachments: session.submit_message(
                    user_input,
                    attachments=attachments,
                ),
            )
            if result is not None and result.status in {"ok", "stopped"}:
                pending_attachments.clear()
            if result is not None:
                _print_command_result(result, repl_ui)
        except Exception as exc:
            if session.landed_user_input_count > landed_before:
                pending_attachments.clear()
            _print_repl_error(exc, session, repl_ui)
        # A failure before the user message entered history (e.g. ingest of a
        # deleted file reference) keeps the pending list; pasted specs must not
        # ride the NEXT message — or poison every one after it. /attach specs
        # keep their retry-until-sent semantics.
        _discard_unconsumed_submission_attachments(submission, pending_attachments, repl_ui)


async def _handle_command(
    user_input: str,
    session: AgentSession,
    repl_ui: ReplUI,
    *,
    pending_attachments: list[AttachmentInput] | None = None,
) -> str | None:
    cmd = user_input.lower().split()[0]
    parts = user_input.split()
    if cmd in ("/exit", "/quit", "exit", "quit") and len(parts) == 1:
        _print_exit_resume_hint(session, repl_ui)
        return "exit"
    if cmd == "/help":
        repl_ui.print_help()
        return None
    if cmd == "/model":
        if len(parts) != 1:
            repl_ui.print_model_result(ModelSwitchView(code="usage"))
        else:
            await _handle_model_command(session, repl_ui)
        return None
    if cmd == "/effort":
        await _handle_effort_command(user_input, session, repl_ui)
        return None
    if cmd == "/attach":
        _handle_attach_command(user_input, pending_attachments, repl_ui)
        return None
    if cmd == "/messages":
        repl_ui.print_messages(session.messages_view())
        return None
    if cmd == "/clear":
        result = session.clear_conversation()
        if result.status == "ok":
            if pending_attachments is not None:
                pending_attachments.clear()
            reset = getattr(repl_ui, "reset_conversation", None)
            if callable(reset) and reset(session.status()):
                _print_command_result(replace(result, message=result.notice), repl_ui)
                return None
            _replace_transcript(None, repl_ui)
        _print_command_result(result, repl_ui)
        return None
    if cmd == "/stats":
        repl_ui.print_stats(session.stats_view())
        return None
    if cmd == "/compact":
        if len(parts) != 1:
            repl_ui.print_error("usage: /compact")
            return None
        repl_ui.print_blank()
        try:
            result = await _run_with_stop(session, repl_ui, session.compact)
            if result is not None:
                _print_command_result(result, repl_ui)
        except Exception as exc:
            _print_repl_error(exc, session, repl_ui)
        return None
    if cmd == "/summary":
        repl_ui.print_summary(session.summary_view())
        return None
    if cmd == "/approval":
        session.cycle_approval_mode()
        repl_ui.print_info(f"approval mode: {session.approval_mode_label()}")
        repl_ui.print_blank()
        return None
    if cmd == "/steer":
        # A running turn's /steer never reaches here (the input box hands it
        # to the session directly). Arriving here means it was typed while
        # idle or reached a turn that had already closed: the text is sent as
        # a plain message, never re-dispatched as a command. Like any plain
        # message it carries the pending attachments — a restored steer is put
        # in front of the draft, so the draft's pasted images ride this input.
        text = user_input[len(parts[0]) :].strip()
        if not text:
            repl_ui.print_error("usage: /steer <text>")
            return None
        repl_ui.print_info("no turn is running; sending /steer text as a new message")
        repl_ui.print_blank()
        attachments = tuple(pending_attachments or ())
        landed_before = session.landed_user_input_count
        try:
            result = await _run_with_stop(
                session,
                repl_ui,
                lambda text=text, attachments=attachments: session.submit_message(text, attachments=attachments),
            )
            if result is not None and result.status in {"ok", "stopped"} and pending_attachments is not None:
                pending_attachments.clear()
            if result is not None:
                _print_command_result(result, repl_ui)
        except Exception as exc:
            if pending_attachments is not None and session.landed_user_input_count > landed_before:
                pending_attachments.clear()
            _print_repl_error(exc, session, repl_ui)
        return None
    if cmd in ("@planner", "/plan"):
        task = user_input[len(parts[0]) :].strip()
        if not task:
            # Bare /plan is the explicit exit for persistent plan mode.
            if session.plan_mode_active():
                _print_command_result(session.exit_plan_mode(), repl_ui)
            else:
                repl_ui.print_info("usage: /plan <task> (plan mode is off)")
            repl_ui.print_blank()
            return None
        repl_ui.print_blank()
        attachments = tuple(pending_attachments or ())
        landed_before = session.landed_user_input_count
        try:
            result = await _run_with_stop(
                session,
                repl_ui,
                lambda task=task, attachments=attachments: session.submit_plan(task, attachments=attachments),
            )
            if result is not None and result.status in {"ok", "stopped"} and pending_attachments is not None:
                pending_attachments.clear()
            if result is not None:
                _print_command_result(result, repl_ui)
        except Exception as exc:
            if pending_attachments is not None and session.landed_user_input_count > landed_before:
                pending_attachments.clear()
            _print_repl_error(exc, session, repl_ui)
        return None
    if cmd == "/tools":
        repl_ui.print_tools(session.tools_view())
        return None
    if cmd == "/skill":
        await _handle_skill_command(user_input, parts, session, repl_ui, pending_attachments)
        return None
    if cmd == "/save":
        _print_command_result(session.save_run(), repl_ui)
        return None
    if cmd == "/runs":
        repl_ui.print_runs(session.runs_view())
        return None
    if cmd == "/checkpoints":
        _print_checkpoints(session, repl_ui)
        return None
    if cmd == "/rollback":
        await _handle_rollback(parts, session, repl_ui)
        return None
    if cmd == "/delete-run":
        if len(parts) != 2 or parts[1].lower() == "latest":
            repl_ui.print_info("usage: /delete-run <run_id>")
            repl_ui.print_blank()
            return None
        _print_command_result(session.delete_run(parts[1]), repl_ui)
        return None
    if cmd == "/prune-runs":
        if len(parts) != 2 or parts[1] != "--done":
            repl_ui.print_info("usage: /prune-runs --done")
            repl_ui.print_blank()
            return None
        _print_command_result(session.prune_done_runs(), repl_ui)
        return None
    if cmd == "/resume":
        if len(parts) >= 2:
            await _load_and_maybe_resume(session, parts[1], repl_ui)
            return None
        if session.can_resume():
            repl_ui.print_blank()
            try:
                result = await _run_with_stop(session, repl_ui, session.resume_current)
                if result is not None:
                    _print_command_result(result, repl_ui)
            except Exception as exc:
                _print_repl_error(exc, session, repl_ui)
            return None
        runs = session.resume_candidates_view()
        if not runs.runs:
            repl_ui.print_info("no saved runs to load or resume. Use /resume <run_id> if you know the id.")
            repl_ui.print_blank()
            return None
        selected_run_id = await repl_ui.select_run(runs)
        if selected_run_id is None:
            repl_ui.print_info("resume canceled.")
            repl_ui.print_blank()
            return None
        await _load_and_maybe_resume(session, selected_run_id, repl_ui)
        return None
    repl_ui.print_error(f"unknown command: {cmd}. type /help for available commands.")
    return None


async def _handle_model_command(session: AgentSession, repl_ui: ReplUI) -> None:
    view = await _model_command_result(session, repl_ui)
    repl_ui.print_model_result(view)
    _refresh_session_status(session, repl_ui)


async def _model_command_result(session: AgentSession, repl_ui: ReplUI) -> ModelSwitchView:
    try:
        models = session.models_view()
        if models.issue:
            return ModelSwitchView(code=models.issue)
        selected = await repl_ui.select_model(models)
        if selected is None:
            return ModelSwitchView(code="canceled")
        options = session.reasoning_options_view(selected.provider, selected.model)
        if options.issue:
            return ModelSwitchView(code=options.issue, error_type=options.error_type)
        option = await repl_ui.select_reasoning(options)
        if option is None:
            return ModelSwitchView(code="canceled")
        preview = session.preview_model(selected.provider, selected.model, option)
        if preview.code != "preview":
            return preview
        if not await repl_ui.confirm_model(preview):
            return ModelSwitchView(code="canceled")
        result = await session.set_model(selected.provider, selected.model, option)
        return result.view
    except (EOFError, KeyboardInterrupt):
        return ModelSwitchView(code="canceled")
    except Exception as exc:
        # This path must not print SDK exception text or resolved credentials.
        return ModelSwitchView(code="prepare_error", error_type=type(exc).__name__)


async def _handle_effort_command(user_input: str, session: AgentSession, repl_ui: ReplUI) -> None:
    parts = user_input.split(maxsplit=1)
    option = parts[1].strip() if len(parts) > 1 else None
    view = await _effort_command_result(session, repl_ui, option)
    repl_ui.print_model_result(replace(view, operation="effort"))
    _refresh_session_status(session, repl_ui)


async def _effort_command_result(session: AgentSession, repl_ui: ReplUI, option: str | None) -> ModelSwitchView:
    view = ModelSwitchView()
    menu_shown = option is None
    try:
        models = session.models_view(effort=True)
        view = replace(view, reasoning=models.reasoning)
        if models.issue:
            return replace(view, code=models.issue)
        current = next((row for row in models.models if row.current), None)
        if current is None:
            return replace(view, code="config_error")
        view = replace(view, model=current.model_name, provider=current.provider)
        options = session.reasoning_options_view(current.provider, current.model)
        view = replace(view, options=options.options)
        if options.issue:
            return replace(view, code=options.issue, error_type=options.error_type)
        if option is None:
            if options.options == ("default",):
                return replace(view, code=options.disabled_reason or "default_only")
            option = await repl_ui.select_reasoning(options)
            if option is None:
                return replace(view, code="canceled")
        if option not in options.options and not (options.accepts_native and is_native_effort(option)):
            return replace(view, code="invalid_option")
        result = await session.set_model(current.provider, current.model, option)
        return replace(
            result.view,
            options=options.options,
            reasoning_menu_shown=menu_shown,
            reasoning_unverified=option != "default"
            and (options.source == "protocol" or option not in options.options),
        )
    except (EOFError, KeyboardInterrupt):
        return replace(view, code="canceled")
    except Exception as exc:
        return replace(view, code="prepare_error", error_type=type(exc).__name__)


async def _handle_skill_command(
    user_input: str,
    parts: list[str],
    session: AgentSession,
    repl_ui: ReplUI,
    pending_attachments: list[AttachmentInput] | None,
) -> None:
    if len(parts) < 2 or parts[1].lower() == "list":
        _print_skills(session, repl_ui)
        return
    if parts[1].lower() == "reload":
        session.reload_skills()
        repl_ui.print_info("skills reloaded.")
        _print_skills(session, repl_ui)
        return
    name = parts[1]
    task = user_input.split(maxsplit=2)[2] if len(parts) >= 3 else ""
    repl_ui.print_blank()
    attachments = tuple(pending_attachments or ())
    landed_before = session.landed_user_input_count
    try:
        result = await _run_with_stop(
            session,
            repl_ui,
            lambda name=name, task=task, attachments=attachments: session.submit_skill_prompt(
                name,
                task,
                attachments=attachments,
            ),
        )
        if result is not None and result.status in {"ok", "stopped"} and pending_attachments is not None:
            pending_attachments.clear()
        elif pending_attachments is not None and session.landed_user_input_count > landed_before:
            pending_attachments.clear()
        if result is not None:
            _print_command_result(result, repl_ui)
    except Exception as exc:
        if pending_attachments is not None and session.landed_user_input_count > landed_before:
            pending_attachments.clear()
        _print_repl_error(exc, session, repl_ui)


def _discard_unconsumed_submission_attachments(
    submission: PromptSubmission,
    pending_attachments: list[AttachmentInput],
    repl_ui: ReplUI,
) -> None:
    """Drop this submission's pasted attachments if the input never sent them.

    Pasted attachments are bound to the submission they were typed into; a
    command that does not submit a message (/help, /stats, a typo, …) must not
    silently forward them to the NEXT message. /attach-queued specs are other
    objects and stay pending — identity, not equality, decides membership.
    """
    if not submission.attachments:
        return
    own = {id(spec) for spec in submission.attachments}
    kept = [spec for spec in pending_attachments if id(spec) not in own]
    removed = len(pending_attachments) - len(kept)
    if not removed:
        return
    pending_attachments[:] = kept
    repl_ui.print_info(
        f"discarded {removed} pasted attachment(s): this input did not send them. "
        "Paste again (Ctrl+V) with the message that should carry them."
    )
    repl_ui.print_blank()


def _print_repl_error(exc: Exception, session: AgentSession, repl_ui: ReplUI) -> None:
    if request_rejection(exc) is not None:
        repl_ui.print_model_result(session.request_rejection_view(exc))
    else:
        repl_ui.print_error(_format_repl_error(exc))


def _format_repl_error(exc: Exception) -> str:
    message = str(exc)
    if isinstance(exc, LLMRetryExhaustedError):
        return f"{message}\nUse /resume to retry from the failed node."
    return message


def _handle_attach_command(
    user_input: str,
    pending_attachments: list[AttachmentInput] | None,
    repl_ui: ReplUI,
) -> None:
    if pending_attachments is None:
        repl_ui.print_error("/attach is only available in the interactive REPL.")
        return
    try:
        path_arg = _parse_attach_path_arg(user_input)
    except ValueError as exc:
        repl_ui.print_error(str(exc))
        return
    if path_arg is None:
        repl_ui.print_info("usage: /attach <path>")
        repl_ui.print_blank()
        return
    path = Path(path_arg).expanduser()
    if not path.exists():
        repl_ui.print_error(f"attachment not found: {path}")
        return
    if not path.is_file():
        repl_ui.print_error(f"attachment is not a file: {path}")
        return
    try:
        spec = validate_attachment_spec(AttachmentSpec(path=path))
    except (FileNotFoundError, ValueError) as exc:
        repl_ui.print_error(str(exc))
        return
    pending_attachments.append(spec)
    repl_ui.print_info(f"attached: {path.name}")
    repl_ui.print_blank()


def _parse_attach_path_arg(user_input: str) -> str | None:
    parts = user_input.split(maxsplit=1)
    if len(parts) != 2:
        return None
    raw = parts[1].strip()
    if not raw:
        return None
    if raw[0] in {"'", '"'}:
        quote = raw[0]
        if len(raw) == 1 or raw[-1] != quote:
            raise ValueError("No closing quotation")
        return raw[1:-1]
    return raw


async def _handle_rollback(parts: list[str], session: AgentSession, repl_ui: ReplUI) -> None:
    usage = "usage: /rollback [checkpoint_id|--last-turn] [--force] | /rollback --retry [--force] | /rollback --abandon"
    retry = "--retry" in parts
    abandon = "--abandon" in parts
    if retry or abandon:
        if (
            (retry and abandon)
            or (abandon and parts[1:] != ["--abandon"])
            or (retry and any(part not in {"--retry", "--force"} for part in parts[1:]))
        ):
            repl_ui.print_info(usage)
            repl_ui.print_blank()
            return
        previous_run = session.current_run
        result = session.retry_rollback(force="--force" in parts) if retry else session.abandon_rollback()
        if result.status == "ok" and result.run is not previous_run:
            _replace_transcript(session.replay_view(), repl_ui)
        repl_ui.print_blank()
        _print_command_result(result, repl_ui)
        return
    force = "--force" in parts
    args = [part for part in parts[1:] if part != "--force"]
    if len(args) > 1:
        repl_ui.print_info(usage)
        repl_ui.print_blank()
        return
    recovery = session.rollback_recovery()
    if recovery is not None and recovery.pending:
        repl_ui.print_error(
            "a rollback is incomplete; use /rollback --retry or /rollback --abandon before choosing another checkpoint."
        )
        repl_ui.print_blank()
        return
    if args and args[0] == "--last-turn":
        checkpoint_id = session.latest_turn_checkpoint_id()
        if checkpoint_id is None:
            repl_ui.print_info("no conversation checkpoints are available.")
            repl_ui.print_blank()
            return
    elif args:
        checkpoint_id = args[0]
    else:
        checkpoints = session.checkpoints_view()
        if not checkpoints.checkpoints:
            repl_ui.print_info("no conversation checkpoints are available.")
            repl_ui.print_blank()
            return
        checkpoint_id = await repl_ui.select_checkpoint(checkpoints)
        if checkpoint_id is None:
            _print_rollback_canceled(repl_ui)
            return

    try:
        preview = session.rollback_preview(checkpoint_id)
    except FileNotFoundError:
        repl_ui.print_error(f"checkpoint not found: {checkpoint_id}")
        return
    # 预览是选范围时的瞬态上下文，交给前端与选单一起显示、一起收走：回滚成功
    # 后紧接着重打的 transcript 才是留在 scrollback 里的那份记录。
    scope = await repl_ui.select_rollback_scope(build_rollback_preview_view(preview))
    if scope is None:
        _print_rollback_canceled(repl_ui)
        return
    # 回滚会丢弃这条用户输入所在的轮次，原文只在回滚前的 history 里，
    # 必须在 rollback 之前取。
    draft = session.rollback_draft(preview.checkpoint)
    result = session.rollback(checkpoint_id, restore_workspace=scope == "all", force=force)
    if result.status == "ok":
        _replace_transcript(session.replay_view(), repl_ui)
    repl_ui.print_blank()
    # Replacement comes first: file-restore and invalidated-task notices must
    # survive in the new authoritative presentation.
    _print_command_result(result, repl_ui)
    if result.status == "ok":
        _prefill_rollback_draft(draft, repl_ui)
        repl_ui.print_blank()


def _print_rollback_canceled(repl_ui: ReplUI) -> None:
    # 选单是瞬态的，擦除后 scrollback 的结尾仍是上一条消息，而单行通知只补尾部
    # 空行、不结前导空行——先补一个，取消提示才不会贴在历史消息下面。
    repl_ui.print_blank()
    repl_ui.print_info("rollback canceled.")
    repl_ui.print_blank()


def _prefill_rollback_draft(draft: RollbackDraft, repl_ui: ReplUI) -> None:
    """把被回滚掉的用户输入放回输入行，方便在原文上改了再发。"""
    if not draft.text and not draft.has_attachments:
        return
    prefill = getattr(repl_ui, "prefill_input", None)
    if not callable(prefill):
        # No input line to fill, so the attachment note would have no subject.
        return
    if draft.text:
        prefill(draft.text)
    if draft.has_attachments:
        # 历史里的附件是 artifact 引用，无法还原成输入框草稿的附件规格。
        # 提示讲的是被回滚的那一轮，不是草稿：一条只带附件的输入回填不出
        # 任何文字，这行就是用户唯一能看出"那一轮确实有东西"的线索。
        repl_ui.print_info("the rolled-back turn's attachments were not restored; re-paste them to send it again.")


def _print_skills(session: AgentSession, repl_ui: ReplUI) -> None:
    descriptors = session.skill_descriptors()
    if not descriptors:
        repl_ui.print_info(
            "no skills found. Add a SKILL.md under ~/.austere/skills/<name>/ or <workspace>/.austere/skills/<name>/."
        )
        repl_ui.print_blank()
        return
    repl_ui.print_info("available skills:")
    for descriptor in descriptors:
        repl_ui.print_info(f"- {descriptor.name} ({descriptor.source}): {descriptor.description}")
    repl_ui.print_blank()


def _print_checkpoints(session: AgentSession, repl_ui: ReplUI) -> None:
    checkpoints = session.checkpoints_view()
    if not checkpoints.checkpoints:
        repl_ui.print_info("no conversation checkpoints are available.")
        repl_ui.print_blank()
        return
    repl_ui.print_info("conversation checkpoints:")
    for checkpoint in checkpoints.checkpoints:
        repl_ui.print_info(f"- {checkpoint.label}")
    repl_ui.print_blank()


def _is_repl_command(user_input: str) -> bool:
    parts = user_input.lower().split()
    cmd = parts[0]
    return user_input.startswith("/") or cmd == "@planner" or (cmd in {"exit", "quit"} and len(parts) == 1)


async def _load_for_resume(session: AgentSession, run_id: str, repl_ui: ReplUI) -> SessionCommandResult:
    result = await session.load_run(run_id)
    if result.status in {"not_found", "error"}:
        repl_ui.print_error(result.message)
        return result
    _replace_transcript(session.replay_view(), repl_ui)
    _print_lines(result.message, repl_ui)
    repl_ui.print_blank()
    return result


async def _load_and_maybe_resume(session: AgentSession, run_id: str, repl_ui: ReplUI) -> None:
    result = await _load_for_resume(session, run_id, repl_ui)
    if result.status in {"not_found", "error"}:
        return
    if not session.can_resume():
        return
    try:
        result = await _run_with_stop(session, repl_ui, session.resume_current)
        if result is not None:
            _print_command_result(result, repl_ui)
    except Exception as exc:
        _print_repl_error(exc, session, repl_ui)


def _replace_transcript(view: ReplayView | None, repl_ui: ReplUI) -> None:
    replace = getattr(repl_ui, "replace_transcript", None)
    if callable(replace):
        replace(view)
    elif view is not None:
        repl_ui.print_run_replay(view)


def _print_exit_resume_hint(session: AgentSession, repl_ui: ReplUI) -> None:
    hint = session.resume_hint()
    print_hint = getattr(repl_ui, "print_exit_hint", None)
    if callable(print_hint):
        print_hint(hint)
        return
    if not hint.resumable:
        repl_ui.print_info(f"Goodbye. Run {hint.run_id} is memory-only and cannot be resumed.")
        return
    # Quoting is the terminal's job; the view model hands out raw argv.
    args = list(hint.command_argv)
    command = subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
    repl_ui.print_info("Goodbye. You can resume this run with:")
    repl_ui.print_info(command)


def _refresh_session_status(session: AgentSession, repl_ui: ReplUI) -> None:
    """Push the whole status snapshot (mode, model, reasoning, mcp, tasks, plan).

    The TUI reads context usage live off the session instead of this snapshot,
    so this no longer drives the ctx gauge. It stays because `ReplUI` is the
    contract for non-TUI frontends, and because nothing else carries the
    model / reasoning / task-panel fields.
    """
    repl_ui.apply_status(session.status())


async def _read_submission_or_run_wake(
    session: AgentSession,
    repl_ui: ReplUI,
) -> PromptSubmission | None:
    """Race the idle prompt against the background-wake doorbell.

    Returns the submission when the user wins; when both are ready the
    submission still wins (queued type-ahead outranks a wake — the wake notice
    then rides that turn's begin_turn reminder instead). A wake win runs the
    wake turn and returns None so the caller loops back to the prompt.
    """
    submission_task = asyncio.create_task(_read_submission_or_interrupt(repl_ui))
    wake_task = asyncio.create_task(session.wait_for_background_wake())
    try:
        await asyncio.wait({submission_task, wake_task}, return_when=asyncio.FIRST_COMPLETED)
        if submission_task.done():
            outcome = await submission_task
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        # Retract the pending prompt read; the persistent input box keeps any
        # half-typed draft, and queued submissions stay queued (the controller
        # only pops at the await point, which cancellation cannot split).
        submission_task.cancel()
        with suppress(asyncio.CancelledError):
            await submission_task
        await _run_wake_turn(session, repl_ui)
        return None
    finally:
        for task in (submission_task, wake_task):
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


async def _read_submission_or_interrupt(repl_ui: ReplUI) -> PromptSubmission | BaseException:
    """Read the idle prompt, returning an interrupt instead of raising it.

    A KeyboardInterrupt escaping a Task body is re-raised by asyncio into the
    event loop itself, which kills run_until_complete before repl_v2's exit
    handler ever sees it. Handing it back as a value keeps Ctrl+C / Ctrl+D on
    the ordinary exit path; the caller re-raises outside the task.
    """
    try:
        return await repl_ui.read_submission(allow_rollback_shortcut=True)
    except (EOFError, KeyboardInterrupt) as exc:
        return exc


async def _run_wake_turn(session: AgentSession, repl_ui: ReplUI) -> None:
    # The wake bubble arrives through the run event stream
    # (BACKGROUND_TASK_NOTIFIED); this hook only opens the turn display.
    begin_display = getattr(repl_ui, "begin_wake_turn_display", None)
    if begin_display is not None:
        begin_display()
    try:
        result = await _run_with_stop(session, repl_ui, session.submit_background_wake)
        if result is not None:
            _print_command_result(result, repl_ui)
    except Exception as exc:
        # Same guard as the message path in repl_v2: a wake turn fires
        # unattended, so a failed turn must surface as a printed error, never
        # escape and kill the REPL (repl_v2 only catches EOF/KeyboardInterrupt).
        _print_repl_error(exc, session, repl_ui)
    finally:
        end_display = getattr(repl_ui, "end_wake_turn_display", None)
        if end_display is not None:
            end_display()


async def _run_with_stop(
    session: AgentSession,
    repl_ui: ReplUI,
    command_factory: Callable[[], Awaitable[SessionCommandResult]],
) -> SessionCommandResult | None:
    command_task = asyncio.create_task(command_factory())
    stop_task = asyncio.create_task(repl_ui.wait_for_stop_signal())
    try:
        done, _pending = await asyncio.wait(
            {command_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if stop_task in done and not command_task.done():
            signal = stop_task.result()
            delivered = session.request_stop(signal.reason)
            if not delivered and not command_task.done():
                command_task.cancel()
            try:
                return await command_task
            except asyncio.CancelledError:
                return SessionCommandResult("stopped", run=session.current_run)
        if command_task in done:
            return await command_task
        return None
    finally:
        if not stop_task.done():
            stop_task.cancel()
            with suppress(asyncio.CancelledError):
                await stop_task
        if not command_task.done():
            command_task.cancel()
            with suppress(asyncio.CancelledError):
                await command_task
        _restore_returned_steers(session, repl_ui)


def _restore_returned_steers(session: AgentSession, repl_ui: ReplUI) -> None:
    # Steer the turn ended without delivering (stop, error, approval cancel)
    # goes back to the input box instead of being dropped.
    returned = session.take_returned_steers()
    if not returned:
        return
    restore = getattr(repl_ui, "restore_steers", None)
    if callable(restore):
        restore(returned)
        return
    for text in returned:
        repl_ui.print_info(f"unsent /steer: {text}")


def _print_command_result(result: SessionCommandResult, repl_ui: ReplUI) -> None:
    if not result.message:
        return
    if result.status in {"error", "not_found"}:
        _print_lines(result.message, repl_ui, error=True)
    else:
        _print_lines(result.message, repl_ui)
    repl_ui.print_blank()


def _print_lines(message: str, repl_ui: ReplUI, *, error: bool = False) -> None:
    printer = repl_ui.print_error if error else repl_ui.print_info
    for line in message.splitlines():
        printer(line)
