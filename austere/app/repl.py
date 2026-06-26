"""Interactive REPL loop for the Austere ReAct graph.

Pure loop: caller (e.g. `cli.py`) constructs the runtime and frontend with a
shared PolicySet, calls `runtime.start(...)`, prints the banner, and hands
both objects to `repl_v2`. This module only owns input/output and slash
command dispatch.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path

from austere.app.attachments import AttachmentInput, AttachmentSpec, validate_attachment_spec
from austere.app.frontend import Frontend, StopSignal
from austere.app.runners import (
    resume_manual_compact_v2,
    resume_react_v2,
    run_manual_compact_v2,
    run_plan_v2,
    run_react_v2,
)
from austere.app.runtime import MANUAL_COMPACT_GRAPH, AgentRuntimeV2
from austere.app.views import (
    build_checkpoint_row,
    build_checkpoints_view,
    build_messages_view,
    build_replay_view,
    build_resumable_runs_view,
    build_runs_view,
    build_stats_view,
    build_summary_view,
    build_task_panel_view,
    build_tools_view,
)
from austere.core.llm.retry import LLMRetryExhaustedError
from austere.core.persistence import PersistenceError
from austere.core.runtime.human import is_waiting_for_human
from austere.core.runtime.interrupts import InterruptReason, InterruptStateKey
from austere.core.runtime.run import Run
from austere.core.skills import load_skill_body, render_skill_body


async def repl_v2(
    runtime: AgentRuntimeV2,
    frontend: Frontend,
    *,
    resume_run_id: str | None = None,
) -> None:
    if resume_run_id:
        await _load_for_resume(runtime, resume_run_id, frontend)
    pending_attachments: list[AttachmentInput] = []
    while True:
        try:
            _refresh_context_status(runtime, frontend)
            user_input = (await frontend.read_prompt(allow_rollback_shortcut=True)).strip()
        except (EOFError, KeyboardInterrupt):
            _print_exit_resume_hint(runtime, frontend)
            return

        if not user_input:
            continue

        if _is_repl_command(user_input):
            result = await _handle_command(
                user_input,
                runtime,
                frontend,
                pending_attachments=pending_attachments,
            )
            if result == "exit":
                return
            continue

        # Incomplete runs (max_auto_steps hit, Ctrl+C, etc.) used to require
        # the user to choose /resume or /clear explicitly. AgentRuntimeV2
        # now handles a new prompt as a redirect: unmatched tool_calls
        # become synthetic denied observations carrying the real reason,
        # so OpenAI-shaped APIs stay happy and the model sees why the
        # previous plan was cut off. Use /resume to keep going on the
        # same task instead of redirecting.
        frontend.print_blank()
        attachments = tuple(pending_attachments)
        history_len = len(runtime.history)
        try:
            await _run_with_stop(
                runtime,
                frontend,
                lambda user_input=user_input, attachments=attachments: run_react_v2(
                    runtime,
                    user_input,
                    frontend,
                    attachments=attachments,
                ),
            )
            pending_attachments.clear()
        except Exception as exc:
            if len(runtime.history) > history_len:
                pending_attachments.clear()
            frontend.print_error(_format_repl_error(exc))


async def _handle_command(
    user_input: str,
    runtime: AgentRuntimeV2,
    frontend: Frontend,
    *,
    pending_attachments: list[AttachmentInput] | None = None,
) -> str | None:
    cmd = user_input.lower().split()[0]
    parts = user_input.split()
    if cmd in ("/exit", "/quit", "exit", "quit") and len(parts) == 1:
        _print_exit_resume_hint(runtime, frontend)
        return "exit"
    if cmd == "/help":
        frontend.print_help()
        return None
    if cmd == "/attach":
        _handle_attach_command(user_input, pending_attachments, frontend)
        return None
    if cmd == "/messages":
        frontend.print_messages(build_messages_view(runtime.history))
        return None
    if cmd == "/clear":
        runtime.clear_history()
        if pending_attachments is not None:
            pending_attachments.clear()
        frontend.print_info("conversation cleared.")
        frontend.print_blank()
        return None
    if cmd == "/stats":
        frontend.print_stats(build_stats_view(runtime))
        return None
    if cmd == "/compact":
        frontend.print_blank()
        try:
            result = await _run_with_stop(runtime, frontend, lambda: run_manual_compact_v2(runtime, frontend))
            if isinstance(result, Run) and is_waiting_for_human(result.state):
                frontend.print_info("conversation compacted.")
                frontend.print_blank()
        except Exception as exc:
            frontend.print_error(_format_repl_error(exc))
        return None
    if cmd == "/summary":
        frontend.print_summary(build_summary_view(runtime.history))
        return None
    if cmd == "/approval":
        mode = frontend.cycle_approval_mode()
        frontend.print_info(f"approval mode: {mode}")
        frontend.print_blank()
        return None
    if cmd in ("@planner", "/plan"):
        task = user_input[len(parts[0]) :].strip()
        if not task:
            frontend.print_info("usage: @planner <task>")
            frontend.print_blank()
            return None
        frontend.print_blank()
        attachments = tuple(pending_attachments or ())
        history_len = len(runtime.history)
        try:
            await _run_with_stop(
                runtime,
                frontend,
                lambda task=task, attachments=attachments: run_plan_v2(
                    runtime,
                    task,
                    frontend,
                    attachments=attachments,
                ),
            )
            if pending_attachments is not None:
                pending_attachments.clear()
        except Exception as exc:
            if pending_attachments is not None and len(runtime.history) > history_len:
                pending_attachments.clear()
            frontend.print_error(_format_repl_error(exc))
        return None
    if cmd == "/tools":
        frontend.print_tools(build_tools_view(runtime))
        return None
    if cmd == "/skill":
        if len(parts) < 2 or parts[1].lower() == "list":
            _print_skills(runtime, frontend)
            return None
        if parts[1].lower() == "reload":
            runtime.reload_skills()
            frontend.print_info("skills reloaded.")
            _print_skills(runtime, frontend)
            return None
        name = parts[1]
        descriptor = runtime.skill_registry.get(name)
        if descriptor is None:
            available = ", ".join(d.name for d in runtime.skill_registry.descriptors()) or "(none)"
            frontend.print_info(f"unknown skill: {name}. available: {available}")
            frontend.print_blank()
            return None
        task = user_input.split(maxsplit=2)[2] if len(parts) >= 3 else ""
        try:
            loaded = load_skill_body(descriptor)
        except (OSError, UnicodeDecodeError) as exc:
            # The descriptor came from the cached scan; the SKILL.md may have been
            # deleted/moved or replaced with non-UTF-8 content since. Fail
            # gracefully and point at the refresh path.
            frontend.print_error(f"failed to read skill '{name}': {exc}. Try /skill reload.")
            frontend.print_blank()
            return None
        content = f"[Loaded skill: {name}]\n\n{render_skill_body(loaded)}"
        if task:
            content = f"{content}\n\n{task}"
        frontend.print_blank()
        attachments = tuple(pending_attachments or ())
        history_len = len(runtime.history)
        try:
            await _run_with_stop(
                runtime,
                frontend,
                lambda content=content, attachments=attachments: run_react_v2(
                    runtime, content, frontend, attachments=attachments
                ),
            )
            if pending_attachments is not None:
                pending_attachments.clear()
        except Exception as exc:
            if pending_attachments is not None and len(runtime.history) > history_len:
                pending_attachments.clear()
            frontend.print_error(_format_repl_error(exc))
        return None
    if cmd == "/save":
        snapshot = runtime.save_run()
        frontend.print_info(f"saved run: {snapshot.run_id}")
        frontend.print_blank()
        return None
    if cmd == "/runs":
        frontend.print_runs(build_runs_view(runtime))
        return None
    if cmd == "/checkpoints":
        _print_checkpoints(runtime, frontend)
        return None
    if cmd == "/rollback":
        await _handle_rollback(parts, runtime, frontend)
        return None
    if cmd == "/delete-run":
        if len(parts) != 2 or parts[1].lower() == "latest":
            frontend.print_info("usage: /delete-run <run_id>")
            frontend.print_blank()
            return None
        try:
            runtime.delete_saved_run(parts[1])
        except ValueError as exc:
            frontend.print_error(str(exc))
            return None
        frontend.print_info(f"deleted run: {parts[1]}")
        frontend.print_blank()
        return None
    if cmd == "/prune-runs":
        if len(parts) != 2 or parts[1] != "--done":
            frontend.print_info("usage: /prune-runs --done")
            frontend.print_blank()
            return None
        count = runtime.prune_done_runs()
        frontend.print_info(f"deleted {count} completed run(s).")
        frontend.print_blank()
        return None
    if cmd == "/resume":
        if len(parts) >= 2:
            await _load_for_resume(runtime, parts[1], frontend)
            return None
        if runtime.can_resume():
            frontend.print_blank()
            try:
                await _run_with_stop(runtime, frontend, lambda: _resume_current_run(runtime, frontend))
            except Exception as exc:
                frontend.print_error(_format_repl_error(exc))
            return None
        runs = build_resumable_runs_view(runtime)
        if not runs.runs:
            frontend.print_info(
                "no saved incomplete or waiting runs to resume. Use /resume <run_id> or /resume latest."
            )
            frontend.print_blank()
            return None
        selected_run_id = await frontend.request_run_selection(runs)
        if selected_run_id is None:
            frontend.print_info("resume canceled.")
            frontend.print_blank()
            return None
        await _load_for_resume(runtime, selected_run_id, frontend)
        return None
    frontend.print_error(f"unknown command: {cmd}. type /help for available commands.")
    return None


def _format_repl_error(exc: Exception) -> str:
    message = str(exc)
    if isinstance(exc, LLMRetryExhaustedError):
        return f"{message}\nUse /resume to retry from the failed node."
    return message


def _handle_attach_command(
    user_input: str,
    pending_attachments: list[AttachmentInput] | None,
    frontend: Frontend,
) -> None:
    if pending_attachments is None:
        frontend.print_error("/attach is only available in the interactive REPL.")
        return
    try:
        path_arg = _parse_attach_path_arg(user_input)
    except ValueError as exc:
        frontend.print_error(str(exc))
        return
    if path_arg is None:
        frontend.print_info("usage: /attach <path>")
        frontend.print_blank()
        return
    path = Path(path_arg).expanduser()
    if not path.exists():
        frontend.print_error(f"attachment not found: {path}")
        return
    if not path.is_file():
        frontend.print_error(f"attachment is not a file: {path}")
        return
    try:
        spec = validate_attachment_spec(AttachmentSpec(path=path))
    except (FileNotFoundError, ValueError) as exc:
        frontend.print_error(str(exc))
        return
    pending_attachments.append(spec)
    frontend.print_info(f"attached: {path.name}")
    frontend.print_blank()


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


async def _handle_rollback(parts: list[str], runtime: AgentRuntimeV2, frontend: Frontend) -> None:
    force = "--force" in parts
    args = [part for part in parts[1:] if part != "--force"]
    if len(args) > 1:
        frontend.print_info("usage: /rollback [checkpoint_id|--last-turn] [--force]")
        frontend.print_blank()
        return
    if args and args[0] == "--last-turn":
        checkpoint = runtime.latest_turn_checkpoint()
        if checkpoint is None:
            frontend.print_info("no conversation checkpoints are available.")
            frontend.print_blank()
            return
        checkpoint_id = checkpoint.checkpoint_id
    elif args:
        checkpoint_id = args[0]
    else:
        checkpoints = build_checkpoints_view(runtime)
        if not checkpoints.checkpoints:
            frontend.print_info("no conversation checkpoints are available.")
            frontend.print_blank()
            return
        checkpoint_id = await frontend.request_checkpoint_selection(checkpoints)
        if checkpoint_id is None:
            frontend.print_info("rollback canceled.")
            frontend.print_blank()
            return

    try:
        preview = runtime.preview_rollback(checkpoint_id)
    except FileNotFoundError:
        frontend.print_error(f"checkpoint not found: {checkpoint_id}")
        return
    _print_rollback_preview(preview, frontend)
    scope = await frontend.request_rollback_scope()
    if scope is None:
        frontend.print_info("rollback canceled.")
        frontend.print_blank()
        return
    restore_workspace = scope == "all"
    if restore_workspace and preview.conflicts and not force:
        frontend.print_info("rollback blocked by conflicts. Re-run with --force only if overwriting is intended.")
        frontend.print_blank()
        return
    result = runtime.rollback(checkpoint_id, restore_workspace=restore_workspace, force=force)
    if not result.applied:
        frontend.print_error("rollback failed.")
        for error in result.errors:
            frontend.print_error(error)
        frontend.print_blank()
        return
    if restore_workspace:
        frontend.print_info(f"rollback applied: {len(result.restored_paths)} file operation(s) restored.")
    else:
        frontend.print_info("rollback applied: conversation restored; workspace files unchanged.")
    frontend.print_blank()


def _print_skills(runtime: AgentRuntimeV2, frontend: Frontend) -> None:
    descriptors = runtime.skill_registry.descriptors()
    if not descriptors:
        frontend.print_info(
            "no skills found. Add a SKILL.md under ~/.austere/skills/<name>/ "
            "or <workspace>/.austere/skills/<name>/."
        )
        frontend.print_blank()
        return
    frontend.print_info("available skills:")
    for descriptor in descriptors:
        frontend.print_info(f"- {descriptor.name} ({descriptor.source}): {descriptor.description}")
    frontend.print_blank()


def _print_checkpoints(runtime: AgentRuntimeV2, frontend: Frontend) -> None:
    checkpoints = build_checkpoints_view(runtime)
    if not checkpoints.checkpoints:
        frontend.print_info("no conversation checkpoints are available.")
        frontend.print_blank()
        return
    frontend.print_info("conversation checkpoints:")
    for checkpoint in checkpoints.checkpoints:
        frontend.print_info(f"- {checkpoint.label}")
    frontend.print_blank()


def _print_rollback_preview(preview, frontend: Frontend) -> None:
    frontend.print_info(f"rollback target: {build_checkpoint_row(preview.checkpoint).label}")
    if not preview.changes:
        frontend.print_info("file changes: none")
    else:
        frontend.print_info("file changes:")
        for change in preview.changes:
            suffix = f" · conflict: {change.conflict}" if change.conflict else ""
            frontend.print_info(f"- {change.action}: {change.path}{suffix}")
    if preview.unknown_side_effects:
        tools = ", ".join(preview.unknown_side_effects)
        frontend.print_info(f"warning: unknown external side effects after checkpoint: {tools}")
    frontend.print_blank()


def _is_repl_command(user_input: str) -> bool:
    parts = user_input.lower().split()
    cmd = parts[0]
    return user_input.startswith("/") or cmd == "@planner" or (cmd in {"exit", "quit"} and len(parts) == 1)


async def _load_for_resume(runtime: AgentRuntimeV2, run_id: str, frontend: Frontend) -> None:
    try:
        snapshot = runtime.load_latest_run() if run_id == "latest" else runtime.load_run(run_id)
    except FileNotFoundError:
        frontend.print_error(f"saved run not found: {run_id}")
        return
    except ValueError as exc:
        frontend.print_error(str(exc))
        return
    except PersistenceError as exc:
        frontend.print_error(f"saved run could not be loaded: {exc}")
        return
    status = "done" if snapshot.state.get("done") else "incomplete"
    if is_waiting_for_human(runtime.run.state):
        status = "waiting"
    node = snapshot.state.get("current_node") or "-"
    frontend.print_info(f"loaded run: {snapshot.run_id} ({status}, node={node})")
    if run_id == "latest" and runtime.latest_run_used_workspace_fallback:
        frontend.print_info("no saved run matched the current workspace; loaded the latest saved run globally.")
    for warning in _resume_warnings(runtime, snapshot):
        frontend.print_info(f"warning: {warning}")
    tool_records = runtime.tool_journal.records_for_run(runtime.run.id)
    frontend.print_run_replay(build_replay_view(runtime.run, tool_records=tool_records or None))
    if is_waiting_for_human(runtime.run.state):
        frontend.print_info("run is waiting for user input; type your next message to continue.")
        frontend.print_blank()
        return
    if runtime.can_resume():
        frontend.print_blank()
        try:
            await _run_with_stop(runtime, frontend, lambda: _resume_current_run(runtime, frontend))
        except Exception as exc:
            frontend.print_error(_format_repl_error(exc))
        return
    frontend.print_info("run is already complete; nothing to resume.")
    frontend.print_blank()


def _resume_warnings(runtime: AgentRuntimeV2, snapshot) -> list[str]:
    warnings: list[str] = []
    supported_graphs = {"plannable_react", MANUAL_COMPACT_GRAPH}
    if snapshot.graph.name and snapshot.graph.name not in supported_graphs:
        warnings.append(
            f"snapshot graph is {snapshot.graph.name!r}; current supported graphs are "
            f"{', '.join(sorted(supported_graphs))}"
        )
    if snapshot.graph.version != 1:
        warnings.append(f"snapshot graph version is {snapshot.graph.version}; current graph version is 1")
    missing_tools = _missing_pending_tools(runtime)
    if missing_tools:
        warnings.append(f"pending tool call(s) reference unavailable tool(s): {', '.join(missing_tools)}")
    return warnings


async def _resume_current_run(runtime: AgentRuntimeV2, frontend: Frontend) -> Run:
    if runtime.is_resume_graph(MANUAL_COMPACT_GRAPH):
        return await resume_manual_compact_v2(runtime, frontend)
    return await resume_react_v2(runtime, frontend)


def _missing_pending_tools(runtime: AgentRuntimeV2) -> list[str]:
    executor = getattr(runtime, "executor", None)
    provider = getattr(executor, "provider", None)
    if provider is None:
        return []
    available = {definition.name for definition in provider.list()}
    names = sorted({call.name for call in runtime.run.state.pending_tool_calls if call.name not in available})
    return names


def _print_exit_resume_hint(runtime: AgentRuntimeV2, frontend: Frontend) -> None:
    from austere.app.factory import InMemoryRunStore

    if isinstance(runtime.run_store, InMemoryRunStore):
        frontend.print_info(f"Goodbye. Run {runtime.run.id} is memory-only and cannot be resumed.")
        return
    args = [*runtime.resume_command_base, "--resume", runtime.run.id]
    if os.name == "nt":
        command = subprocess.list2cmdline(args)
    else:
        command = shlex.join(args)
    frontend.print_info("Goodbye. You can resume this run with:")
    frontend.print_info(command)


def _refresh_context_status(runtime: AgentRuntimeV2, frontend: Frontend) -> None:
    stats = build_stats_view(runtime)
    frontend.set_status(
        context_tokens=stats.context_tokens,
        context_limit_tokens=stats.compact_at_tokens,
        context_overflow_tokens=stats.context_overflow_tokens,
        task_panel=build_task_panel_view(runtime).rows,
    )


async def _run_with_stop(
    runtime: AgentRuntimeV2,
    frontend: Frontend,
    run_factory: Callable[[], Awaitable[object]],
) -> object | None:
    run_task = asyncio.create_task(run_factory())
    stop_task = asyncio.create_task(frontend.wait_for_stop_signal())
    stop_requested = False
    try:
        done, _pending = await asyncio.wait(
            {run_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if stop_task in done and not run_task.done():
            signal = stop_task.result()
            _request_user_stop(runtime, signal)
            stop_requested = True
            run_task.cancel()
            try:
                result = await run_task
            except asyncio.CancelledError:
                result = None
            frontend.print_info("stopped current turn.")
            frontend.print_blank()
            return result
        if run_task in done:
            return await run_task
        return None
    finally:
        try:
            if not stop_task.done():
                stop_task.cancel()
                with suppress(asyncio.CancelledError):
                    await stop_task
            if not run_task.done():
                run_task.cancel()
                with suppress(asyncio.CancelledError):
                    await run_task
        finally:
            if stop_requested:
                _clear_user_stop_request(runtime)


def _request_user_stop(runtime: AgentRuntimeV2, signal: StopSignal | None = None) -> None:
    signal = signal or StopSignal()
    runtime.run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    runtime.run.state.data[InterruptStateKey.CANCEL_REASON.value] = signal.reason or InterruptReason.USER_STOP.value
    try:
        runtime.checkpoint_run(runtime.run)
    except Exception:
        pass


def _clear_user_stop_request(runtime: AgentRuntimeV2) -> None:
    runtime.run.state.data.pop(InterruptStateKey.USER_STOP_REQUESTED.value, None)
    try:
        runtime.checkpoint_run(runtime.run)
    except Exception:
        pass
