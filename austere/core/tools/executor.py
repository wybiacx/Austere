from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from austere.core.tools.approval import ToolApprovalResult
from austere.core.tools.execution_context import (
    ToolExecutionContext,
    reset_tool_execution_context,
    set_tool_execution_context,
)
from austere.core.tools.invocation import ToolInvocation
from austere.core.tools.journal import NullToolInvocationJournal, ToolInvocationJournal
from austere.core.tools.outcome import ToolAuditEvent, ToolAuditKind, ToolAuditSink, ToolExecutionOutcome
from austere.core.tools.policy.set import (
    PolicyDecision,
    PolicyResult,
    PolicySet,
    normalize_policy_result,
)
from austere.core.tools.providers.base import RiskLevel, ToolDefinition, ToolProvider
from austere.core.tools.result import ToolResult
from austere.core.tools.user_question import (
    ASK_USER_QUESTION_ANSWERS_ARG,
    ASK_USER_QUESTION_TOOL,
    AskUserQuestionResult,
    normalize_ask_user_question_arguments,
)

if TYPE_CHECKING:
    from austere.core.llm.messages import LLMToolSchema
    from austere.core.persistence.checkpoint import WorkspaceMutationRecorder
    from austere.core.persistence.tool_outputs import ToolOutputStore

ApprovalResponse = bool | ToolApprovalResult
ApprovalCallback = Callable[[ToolInvocation], ApprovalResponse | Awaitable[ApprovalResponse]]
UserQuestionCallback = Callable[
    [ToolInvocation],
    AskUserQuestionResult | Awaitable[AskUserQuestionResult],
]
DisplayPathMapper = Callable[[str], str | None]
logger = logging.getLogger(__name__)
_EXECUTION_CONTEXT_OUTPUT_LIMIT = 50_000
_PERSISTED_FOREGROUND_OUTPUT_TOOLS = frozenset({"bash", "shell"})
_PERSISTED_BACKGROUND_OUTPUT_TOOLS = frozenset({"bash_output", "shell_output"})
_WEB_FETCH_FULL_CONTENT_METADATA_KEY = "web_fetch_full_content"
_WEB_FETCH_CONTENT_TRUNCATED_METADATA_KEY = "web_fetch_content_truncated"


def _line_column_at_offset(text: str, offset: int) -> tuple[int, int]:
    prefix = text[:offset]
    line = prefix.count("\n") + 1
    last_newline = prefix.rfind("\n")
    column = offset - last_newline
    return line, column


def _truncated_execution_text(text: str, *, tool_name: str, path: str, line: int, column: int) -> str:
    visible = text[:_EXECUTION_CONTEXT_OUTPUT_LIMIT]
    message = (
        f"[output truncated for context at {_EXECUTION_CONTEXT_OUTPUT_LIMIT} chars, "
        f"within line {line}, column {column}]"
    )
    if path:
        message += (
            f"\nFull {tool_name} output saved at: {path}"
            f"\nOutput was truncated around line {line}. "
            f"Continue with read_file from offset={line} using a limit appropriate to the task."
        )
    else:
        message += f"\nFull {tool_name} output could not be saved to a durable run output file."
    return f"{visible}\n{message}"


def _background_output_text(status: str, output: str) -> str:
    return f"status: {status}\noutput:\n{output}"


def _extract_web_fetch_visible_content(text: str) -> str:
    if "[Content]" not in text:
        return ""
    return text.split("[Content]", 1)[1].lstrip("\n")


def _tool_output_label(tool_name: str) -> str:
    label = tool_name.replace("_", "-").strip("-")
    if not label:
        label = "tool"
    if not label.endswith("-output"):
        label = f"{label}-output"
    return label


def _web_fetch_truncation_text(text: str, *, path: str, line: int) -> str:
    if path:
        message = (
            f"Full web_fetch content saved at: {path}"
            f"\nContent was truncated around line {line}. "
            f"Continue with read_file from offset={line} using a limit appropriate to the task."
        )
    else:
        message = "Full web_fetch content could not be saved to a durable run output file."
    return f"{text}\n\n[Truncation]\n{message}"


class ToolExecutor:
    def __init__(
        self,
        provider: ToolProvider,
        policy: PolicySet | None = None,
        approval_callback: ApprovalCallback | None = None,
        user_question_callback: UserQuestionCallback | None = None,
        journal: ToolInvocationJournal | None = None,
        mutation_recorder: WorkspaceMutationRecorder | None = None,
        checkpoint_id_provider: Callable[[], str] | None = None,
        output_store: ToolOutputStore | None = None,
        display_path_mapper: DisplayPathMapper | None = None,
    ):
        self.provider = provider
        self.policy = policy or PolicySet()
        self.approval_callback = approval_callback
        self.user_question_callback = user_question_callback
        self.journal = journal or NullToolInvocationJournal()
        self.mutation_recorder = mutation_recorder
        self.checkpoint_id_provider = checkpoint_id_provider
        self.output_store = output_store
        self.display_path_mapper = display_path_mapper

    def llm_tools(self) -> list[LLMToolSchema]:
        from austere.core.llm.messages import LLMToolSchema

        tools: list[LLMToolSchema] = []
        for definition in self.provider.list():
            raw = {key: definition.metadata[key] for key in ("strict",) if key in definition.metadata}
            tools.append(
                LLMToolSchema(
                    name=definition.name,
                    description=definition.description,
                    input_schema=definition.schema,
                    raw=raw,
                )
            )
        return tools

    def definition(self, name: str) -> ToolDefinition | None:
        for definition in self.provider.list():
            if definition.name == name:
                return definition
        return None

    def display_arguments(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        display_arguments = dict(arguments)
        mapper = self.display_path_mapper
        if mapper is None:
            return display_arguments

        for key in ("file_path", "path"):
            value = display_arguments.get(key)
            if not isinstance(value, str):
                continue
            try:
                display_value = mapper(value)
            except Exception:
                display_value = None
            if display_value:
                display_arguments[key] = display_value
        return display_arguments

    def _enrich_invocation(self, invocation: ToolInvocation) -> ToolInvocation:
        definition = self.definition(invocation.tool_name)
        if not definition:
            return invocation
        risk = definition.risk
        if definition.resolve_risk is not None:
            try:
                resolved = definition.resolve_risk(invocation.arguments)
                if resolved is not None:
                    risk = resolved
            except Exception:
                logger.debug("Tool risk resolver failed; falling back to static risk", exc_info=True)
        return replace(invocation, risk=risk, provider=definition.provider)

    def _strip_resolver_only_args(self, invocation: ToolInvocation) -> ToolInvocation:
        definition = self.definition(invocation.tool_name)
        if not definition or not definition.resolver_only_args:
            return invocation
        arguments = {
            key: value for key, value in invocation.arguments.items() if key not in definition.resolver_only_args
        }
        if arguments == invocation.arguments:
            return invocation
        return replace(invocation, arguments=arguments)

    async def _with_preview(self, invocation: ToolInvocation) -> ToolInvocation:
        """Attach the provider's read-only preview for the approval UI (best effort)."""
        preview_fn = getattr(self.provider, "preview", None)
        if preview_fn is None:
            return invocation
        try:
            preview = await preview_fn(invocation.tool_name, invocation.arguments)
        except Exception:
            return invocation
        if preview is None:
            return invocation
        return replace(invocation, preview=preview)

    async def _preflight(self, invocation: ToolInvocation):
        preflight_fn = getattr(self.provider, "preflight", None)
        if preflight_fn is None:
            return None
        try:
            return await preflight_fn(invocation.tool_name, invocation.arguments)
        except Exception:
            return None

    def _preflight_invalid_result(self, invocation: ToolInvocation, decision: PolicyResult, message: str) -> ToolResult:
        text = message or f"Error: tool '{invocation.tool_name}' failed preflight validation."
        metadata = {
            **self._policy_metadata(decision),
            "preflight_status": "invalid",
        }
        if invocation.provider == "first_party" and invocation.tool_name in {"write_file", "update_file"}:
            metadata["rollback_no_change"] = True
        return ToolResult(
            status="error",
            text=text,
            error=text,
            metadata=metadata,
        )

    def _requires_user_input(self, invocation: ToolInvocation) -> bool:
        return invocation.risk == RiskLevel.USER_INPUT

    def evaluate_policy(self, invocation: ToolInvocation) -> PolicyResult:
        return normalize_policy_result(self.policy.decide(self._enrich_invocation(invocation)))

    def _policy_metadata(self, decision: PolicyResult) -> dict[str, Any]:
        metadata = {
            "policy_decision": decision.decision.value,
            "policy_reason": decision.reason,
            "policy_rule": decision.rule_name,
        }
        metadata.update(decision.metadata)
        return metadata

    def _denied_by_policy(self, invocation: ToolInvocation, decision: PolicyResult) -> ToolResult:
        return ToolResult(
            status="denied",
            text=f"Tool '{invocation.tool_name}' denied by policy.",
            metadata=self._policy_metadata(decision),
        )

    def _denied_by_approval(
        self,
        invocation: ToolInvocation,
        decision: PolicyResult,
        approval: ToolApprovalResult,
    ) -> ToolResult:
        text = f"User denied execution of tool '{invocation.tool_name}'."
        if approval.reason:
            text += f" Reason: {approval.reason}"
        if approval.feedback:
            text += f" Feedback from user: {approval.feedback}"
        return ToolResult(
            status="denied",
            text=text,
            metadata={
                **self._policy_metadata(decision),
                "approval_approved": False,
                "approval_reason": approval.reason,
                "approval_feedback": approval.feedback,
            },
        )

    async def execute(
        self,
        invocation: ToolInvocation,
        *,
        policy_result: PolicyDecision | PolicyResult | None = None,
        audit: ToolAuditSink | None = None,
        journal: ToolInvocationJournal | None = None,
        invocation_id: str | None = None,
    ) -> ToolExecutionOutcome:
        invocation_journal = journal or self.journal
        enriched_invocation = self._enrich_invocation(invocation)
        decision = (
            normalize_policy_result(policy_result) if policy_result else self.evaluate_policy(enriched_invocation)
        )
        self._journal_policy_decided(invocation_journal, invocation_id, decision)
        auto_approved = decision.decision == PolicyDecision.REQUIRE_APPROVAL and self.policy.should_auto_approve(
            enriched_invocation
        )
        events: list[ToolAuditEvent] = []
        self._record(
            events,
            audit,
            ToolAuditEvent(
                ToolAuditKind.POLICY_DECIDED,
                {
                    "name": invocation.tool_name,
                    "decision": decision.decision.value,
                    "reason": decision.reason,
                    "rule": decision.rule_name,
                    "auto_approved": auto_approved,
                    "approval_mode": self.policy.approval_mode.value,
                },
            ),
        )
        if decision.decision == PolicyDecision.DENY:
            result = self._denied_by_policy(invocation, decision)
            self._journal_finished(
                invocation_journal,
                invocation_id,
                result,
                continue_batch=decision.continue_batch,
                continue_graph=decision.continue_graph,
            )
            self._record(events, audit, self._denied_event(invocation, result))
            return ToolExecutionOutcome(
                invocation=invocation,
                policy=decision,
                result=result,
                events=events,
                continue_batch=decision.continue_batch,
                continue_graph=decision.continue_graph,
            )

        preflight = await self._preflight(enriched_invocation)
        approval_invocation = enriched_invocation
        if preflight is not None:
            if preflight.status == "invalid":
                result = self._preflight_invalid_result(enriched_invocation, decision, preflight.message)
                self._journal_finished(
                    invocation_journal,
                    invocation_id,
                    result,
                    continue_batch=True,
                    continue_graph=True,
                )
                self._record(events, audit, self._invocation_finished_event(enriched_invocation, result))
                self._record(events, audit, self._completed_event(enriched_invocation, result))
                return ToolExecutionOutcome(
                    invocation=invocation,
                    policy=decision,
                    result=result,
                    events=events,
                    continue_batch=True,
                    continue_graph=True,
                )
            if preflight.preview is not None:
                approval_invocation = replace(enriched_invocation, preview=preflight.preview)

        if self._requires_user_input(enriched_invocation):
            result = await self._execute_user_question_tool(
                enriched_invocation,
                decision=decision,
                audit=audit,
                invocation_journal=invocation_journal,
                invocation_id=invocation_id,
            )
            events.extend(result.events)
            return replace(result, events=events)

        if decision.decision == PolicyDecision.REQUIRE_APPROVAL:
            if auto_approved:
                approved = ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)
                self._journal_approval_decided(invocation_journal, invocation_id, approved)
            else:
                self._journal_approval_required(invocation_journal, invocation_id)
                self._record(
                    events,
                    audit,
                    ToolAuditEvent(
                        ToolAuditKind.APPROVAL_REQUIRED,
                        {
                            "name": invocation.tool_name,
                            "arguments": invocation.arguments,
                            "reason": decision.reason,
                            "rule": decision.rule_name,
                        },
                    ),
                )
                if approval_invocation.preview is None:
                    approval_invocation = await self._with_preview(approval_invocation)
                approved = await self._approve(approval_invocation)
                self._journal_approval_decided(invocation_journal, invocation_id, approved)
            if not approved.approved:
                result = self._denied_by_approval(invocation, decision, approved)
                self._journal_finished(
                    invocation_journal,
                    invocation_id,
                    result,
                    continue_batch=approved.continue_batch,
                    continue_graph=approved.continue_graph,
                )
                self._record(events, audit, self._denied_event(invocation, result))
                return ToolExecutionOutcome(
                    invocation=invocation,
                    policy=decision,
                    approval=approved,
                    result=result,
                    events=events,
                    continue_batch=approved.continue_batch,
                    continue_graph=approved.continue_graph,
                )

        self._journal_started(invocation_journal, invocation_id)
        result, journal_result, invoke_events = await self._invoke_provider(
            invocation,
            policy_result=decision,
            audit=audit,
            invocation_id=invocation_id,
        )
        self._journal_finished(
            invocation_journal,
            invocation_id,
            journal_result,
            continue_batch=True,
            continue_graph=True,
        )
        events.extend(invoke_events)
        self._record(events, audit, self._completed_event(invocation, result, invocation_id=invocation_id))
        return ToolExecutionOutcome(
            invocation=invocation,
            policy=decision,
            result=result,
            events=events,
            continue_batch=True,
            continue_graph=True,
        )

    async def _execute_user_question_tool(
        self,
        invocation: ToolInvocation,
        *,
        decision: PolicyResult,
        audit: ToolAuditSink | None,
        invocation_journal: ToolInvocationJournal,
        invocation_id: str | None,
    ) -> ToolExecutionOutcome:
        if invocation.tool_name == ASK_USER_QUESTION_TOOL:
            invocation = replace(invocation, arguments=normalize_ask_user_question_arguments(invocation.arguments))
        if self.user_question_callback is None:
            result = ToolResult(
                status="denied",
                text=f"Tool '{invocation.tool_name}' requires user input, but no user question UI is available.",
                metadata=self._policy_metadata(decision),
            )
            self._journal_finished(
                invocation_journal,
                invocation_id,
                result,
                continue_batch=False,
                continue_graph=False,
            )
            events = [self._denied_event(invocation, result)]
            if audit:
                audit(events[0])
            return ToolExecutionOutcome(
                invocation=invocation,
                policy=decision,
                result=result,
                events=events,
                continue_batch=False,
                continue_graph=False,
            )

        answer = self.user_question_callback(invocation)
        if inspect.isawaitable(answer):
            answer = await answer
        if not answer.answered:
            text = f"User did not answer tool '{invocation.tool_name}'."
            if answer.feedback:
                text += f" Feedback from user: {answer.feedback}"
            result = ToolResult(
                status="denied",
                text=text,
                metadata={
                    **self._policy_metadata(decision),
                    "user_question_answered": False,
                    "user_question_feedback": answer.feedback,
                },
            )
            self._journal_finished(
                invocation_journal,
                invocation_id,
                result,
                continue_batch=False,
                continue_graph=answer.continue_graph,
            )
            events = [self._denied_event(invocation, result)]
            if audit:
                audit(events[0])
            return ToolExecutionOutcome(
                invocation=invocation,
                policy=decision,
                result=result,
                events=events,
                continue_batch=False,
                continue_graph=answer.continue_graph,
            )

        answered_invocation = replace(
            invocation,
            arguments={**invocation.arguments, ASK_USER_QUESTION_ANSWERS_ARG: answer.answers},
        )
        self._journal_started(invocation_journal, invocation_id)
        result, journal_result, events = await self._invoke_provider(
            answered_invocation,
            policy_result=decision,
            audit=audit,
            invocation_id=invocation_id,
        )
        self._journal_finished(
            invocation_journal,
            invocation_id,
            journal_result,
            continue_batch=True,
            continue_graph=True,
        )
        self._record(events, audit, self._completed_event(invocation, result, invocation_id=invocation_id))
        return ToolExecutionOutcome(
            invocation=invocation,
            policy=decision,
            result=result,
            events=events,
            continue_batch=True,
            continue_graph=True,
        )

    async def _invoke_provider(
        self,
        invocation: ToolInvocation,
        *,
        policy_result: PolicyDecision | PolicyResult | None = None,
        audit: ToolAuditSink | None = None,
        invocation_id: str | None = None,
    ) -> tuple[ToolResult, ToolResult, list[ToolAuditEvent]]:
        decision = normalize_policy_result(policy_result) if policy_result else self.evaluate_policy(invocation)
        execution_invocation = self._strip_resolver_only_args(invocation)
        metadata = self._policy_metadata(decision)
        events: list[ToolAuditEvent] = []
        self._record(
            events,
            audit,
            ToolAuditEvent(
                ToolAuditKind.TOOL_INVOCATION_STARTED,
                {
                    "name": execution_invocation.tool_name,
                    "arguments": execution_invocation.arguments,
                    "tool_call_id": execution_invocation.tool_call_id,
                    "invocation_id": invocation_id,
                },
            ),
        )
        started = time.monotonic()
        token = None
        loop = asyncio.get_running_loop()
        loop_thread_id = threading.get_ident()
        stream_active = threading.Event()
        stream_active.set()
        output_lock = threading.Lock()
        output_sequence = 0

        def record_stream_delta(event: ToolAuditEvent) -> None:
            if not stream_active.is_set():
                return
            try:
                self._record(events, audit, event)
            except Exception:
                logger.debug("tool output delta audit sink failed", exc_info=True)

        def stream_sink(payload: dict[str, Any]) -> None:
            nonlocal output_sequence
            if not stream_active.is_set() or loop.is_closed():
                return
            text = payload.get("text")
            if not isinstance(text, str) or not text:
                return
            stream = str(payload.get("stream") or "combined")
            if stream not in {"stdout", "stderr", "combined"}:
                stream = "combined"
            with output_lock:
                output_sequence += 1
                sequence = output_sequence
            event = ToolAuditEvent(
                ToolAuditKind.TOOL_OUTPUT_DELTA,
                {
                    "name": execution_invocation.tool_name,
                    "tool_call_id": execution_invocation.tool_call_id,
                    "invocation_id": invocation_id,
                    "stream": stream,
                    "text": text,
                    "sequence": sequence,
                },
            )
            if threading.get_ident() == loop_thread_id:
                record_stream_delta(event)
                return
            try:
                loop.call_soon_threadsafe(record_stream_delta, event)
            except RuntimeError:
                logger.debug("tool output delta loop scheduling failed", exc_info=True)

        if invocation_id is not None:
            checkpoint_id = ""
            mutation_recorder = None
            if self.checkpoint_id_provider is not None:
                checkpoint_id = self.checkpoint_id_provider()
                if checkpoint_id:
                    mutation_recorder = self.mutation_recorder
            token = set_tool_execution_context(
                ToolExecutionContext(
                    run_id=invocation.run_id,
                    step_id=invocation.step_id,
                    node_id=invocation.node_id,
                    invocation_id=invocation_id,
                    checkpoint_id=checkpoint_id,
                    mutation_recorder=mutation_recorder,
                    stream_sink=stream_sink,
                )
            )
        try:
            try:
                result = await self.provider.invoke(execution_invocation.tool_name, execution_invocation.arguments)
            except asyncio.CancelledError:
                stream_active.clear()
                raise
            except Exception as exc:
                stream_active.clear()
                duration_ms = int((time.monotonic() - started) * 1000)
                result = ToolResult(
                    status="error",
                    text=f"Error executing {execution_invocation.tool_name}: {exc}",
                    duration_ms=duration_ms,
                    metadata=metadata,
                )
                self._record(
                    events,
                    audit,
                    self._invocation_finished_event(execution_invocation, result, invocation_id=invocation_id),
                )
                return result, result, events
            await asyncio.sleep(0)
            stream_active.clear()
        finally:
            if token is not None:
                reset_tool_execution_context(token)
        if result.duration_ms == 0:
            result.duration_ms = int((time.monotonic() - started) * 1000)
        result.metadata = {**metadata, **result.metadata}
        context_result, journal_result = self._prepare_result_for_context(
            execution_invocation,
            result,
            invocation_id=invocation_id,
        )
        self._record(
            events,
            audit,
            self._invocation_finished_event(execution_invocation, context_result, invocation_id=invocation_id),
        )
        return context_result, journal_result, events

    def _prepare_result_for_context(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None,
    ) -> tuple[ToolResult, ToolResult]:
        if invocation.tool_name == "web_fetch":
            return self._prepare_web_fetch_result(invocation, result, invocation_id=invocation_id)

        if invocation.tool_name in _PERSISTED_BACKGROUND_OUTPUT_TOOLS:
            return self._prepare_background_output_result(invocation, result, invocation_id=invocation_id)

        if (
            invocation.tool_name not in _PERSISTED_FOREGROUND_OUTPUT_TOOLS
            or len(result.text) <= _EXECUTION_CONTEXT_OUTPUT_LIMIT
        ):
            return result, result

        metadata: dict[str, Any] = {
            **result.metadata,
            "output_truncated_for_context": True,
            "visible_output_chars": _EXECUTION_CONTEXT_OUTPUT_LIMIT,
        }
        stored_path = ""
        stored_uri = ""
        if self.output_store is not None and invocation_id:
            try:
                stored = self.output_store.write_text(
                    run_id=invocation.run_id,
                    invocation_id=invocation_id,
                    text=result.text,
                    label=_tool_output_label(invocation.tool_name),
                )
            except Exception as exc:
                metadata["full_output_persist_error"] = str(exc)
            else:
                stored_path = str(stored.path)
                stored_uri = stored.uri
                metadata.update(
                    {
                        "full_output_uri": stored_uri,
                        "full_output_path": stored_path,
                        "full_output_chars": stored.chars,
                        "full_output_sha256": stored.sha256,
                    }
                )

        line, column = _line_column_at_offset(result.text, _EXECUTION_CONTEXT_OUTPUT_LIMIT)
        metadata.update(
            {
                "truncation_line": line,
                "truncation_column": column,
                "continue_read_offset": line,
            }
        )
        visible_text = _truncated_execution_text(
            result.text,
            tool_name=invocation.tool_name,
            path=stored_uri or stored_path,
            line=line,
            column=column,
        )
        context_result = replace(result, text=visible_text, data=None, metadata=metadata)
        journal_result = replace(result, text=visible_text, data=None, metadata=metadata)
        return context_result, journal_result

    def _prepare_web_fetch_result(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None,
    ) -> tuple[ToolResult, ToolResult]:
        full_content = result.metadata.get(_WEB_FETCH_FULL_CONTENT_METADATA_KEY)
        content_truncated = result.metadata.get(_WEB_FETCH_CONTENT_TRUNCATED_METADATA_KEY) is True
        metadata = {
            key: value
            for key, value in result.metadata.items()
            if key not in {_WEB_FETCH_FULL_CONTENT_METADATA_KEY, _WEB_FETCH_CONTENT_TRUNCATED_METADATA_KEY}
        }
        if not content_truncated or not isinstance(full_content, str):
            clean_result = replace(result, data=None, metadata=metadata)
            return clean_result, clean_result

        metadata.update(
            {
                "output_truncated_for_context": True,
                "visible_output_chars": len(result.text),
            }
        )
        stored_path = ""
        stored_uri = ""
        if self.output_store is not None and invocation_id:
            try:
                stored = self.output_store.write_text(
                    run_id=invocation.run_id,
                    invocation_id=invocation_id,
                    text=full_content,
                    label=_tool_output_label(invocation.tool_name),
                )
            except Exception as exc:
                metadata["full_output_persist_error"] = str(exc)
            else:
                stored_path = str(stored.path)
                stored_uri = stored.uri
                metadata.update(
                    {
                        "full_output_uri": stored_uri,
                        "full_output_path": stored_path,
                        "full_output_chars": stored.chars,
                        "full_output_sha256": stored.sha256,
                    }
                )

        line, column = _line_column_at_offset(full_content, len(_extract_web_fetch_visible_content(result.text)))
        metadata.update(
            {
                "truncation_line": line,
                "truncation_column": column,
                "continue_read_offset": line,
            }
        )
        visible_text = _web_fetch_truncation_text(result.text, path=stored_uri or stored_path, line=line)
        context_result = replace(result, text=visible_text, data=None, metadata=metadata)
        journal_result = replace(result, text=visible_text, data=None, metadata=metadata)
        return context_result, journal_result

    def _prepare_background_output_result(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None,
    ) -> tuple[ToolResult, ToolResult]:
        output = result.metadata.get("execution_output")
        background_status = result.metadata.get("background_status")
        if not isinstance(output, str) or not isinstance(background_status, str):
            return result, result

        metadata = {key: value for key, value in result.metadata.items() if key != "execution_output"}
        if len(output) <= _EXECUTION_CONTEXT_OUTPUT_LIMIT:
            clean_result = replace(result, metadata=metadata)
            return clean_result, clean_result

        stored_path = ""
        stored_uri = ""
        metadata.update(
            {
                "output_truncated_for_context": True,
                "visible_output_chars": _EXECUTION_CONTEXT_OUTPUT_LIMIT,
            }
        )
        if self.output_store is not None and invocation_id:
            try:
                stored = self.output_store.write_text(
                    run_id=invocation.run_id,
                    invocation_id=invocation_id,
                    text=output,
                    label=_tool_output_label(invocation.tool_name),
                )
            except Exception as exc:
                metadata["full_output_persist_error"] = str(exc)
            else:
                stored_path = str(stored.path)
                stored_uri = stored.uri
                metadata.update(
                    {
                        "full_output_uri": stored_uri,
                        "full_output_path": stored_path,
                        "full_output_chars": stored.chars,
                        "full_output_sha256": stored.sha256,
                    }
                )

        line, column = _line_column_at_offset(output, _EXECUTION_CONTEXT_OUTPUT_LIMIT)
        metadata.update(
            {
                "truncation_line": line,
                "truncation_column": column,
                "continue_read_offset": line,
            }
        )
        visible_output = _truncated_execution_text(
            output,
            tool_name=invocation.tool_name,
            path=stored_uri or stored_path,
            line=line,
            column=column,
        )
        visible_text = _background_output_text(background_status, visible_output)
        context_result = replace(result, text=visible_text, data=None, metadata=metadata)
        journal_result = replace(result, text=visible_text, data=None, metadata=metadata)
        return context_result, journal_result

    async def _approve(self, invocation: ToolInvocation) -> ToolApprovalResult:
        if self.policy.should_auto_approve(invocation):
            return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)
        if self.approval_callback is None:
            return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)
        approved = self.approval_callback(invocation)
        if inspect.isawaitable(approved):
            approved = await approved
        if isinstance(approved, ToolApprovalResult):
            return approved
        return ToolApprovalResult(
            approved=bool(approved),
            continue_batch=bool(approved),
            continue_graph=bool(approved),
        )

    def _invocation_finished_event(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None = None,
    ) -> ToolAuditEvent:
        kind = (
            ToolAuditKind.TOOL_INVOCATION_COMPLETED if result.status == "ok" else ToolAuditKind.TOOL_INVOCATION_FAILED
        )
        return ToolAuditEvent(
            kind,
            {
                "name": invocation.tool_name,
                "tool_call_id": invocation.tool_call_id,
                "invocation_id": invocation_id,
                "status": result.status,
                "text": result.text,
                "error": result.error,
                "exit_code": result.exit_code,
                "duration_ms": result.duration_ms,
                "metadata": result.metadata,
            },
        )

    def _denied_event(self, invocation: ToolInvocation, result: ToolResult) -> ToolAuditEvent:
        display_arguments = self.display_arguments(invocation.tool_name, invocation.arguments)
        return ToolAuditEvent(
            ToolAuditKind.TOOL_DENIED,
            {
                "name": invocation.tool_name,
                "arguments": invocation.arguments,
                "display_arguments": display_arguments,
                "status": result.status,
                "text": result.text,
                "metadata": result.metadata,
            },
        )

    def _completed_event(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None = None,
    ) -> ToolAuditEvent:
        event_kind = ToolAuditKind.TOOL_DENIED if result.status == "denied" else ToolAuditKind.TOOL_CALL_COMPLETED
        display_arguments = self.display_arguments(invocation.tool_name, invocation.arguments)
        return ToolAuditEvent(
            event_kind,
            {
                "name": invocation.tool_name,
                "tool_call_id": invocation.tool_call_id,
                "invocation_id": invocation_id,
                "arguments": invocation.arguments,
                "display_arguments": display_arguments,
                "status": result.status,
                "text": result.text,
                "metadata": result.metadata,
            },
        )

    def _record(
        self,
        events: list[ToolAuditEvent],
        audit: ToolAuditSink | None,
        event: ToolAuditEvent,
    ) -> None:
        events.append(event)
        if audit:
            audit(event)

    def _journal_policy_decided(
        self,
        journal: ToolInvocationJournal,
        invocation_id: str | None,
        decision: PolicyResult,
    ) -> None:
        if invocation_id:
            journal.record_policy_decided(invocation_id, decision)

    def _journal_approval_required(self, journal: ToolInvocationJournal, invocation_id: str | None) -> None:
        if invocation_id:
            journal.record_approval_required(invocation_id)

    def _journal_approval_decided(
        self,
        journal: ToolInvocationJournal,
        invocation_id: str | None,
        approval: ToolApprovalResult,
    ) -> None:
        if invocation_id:
            journal.record_approval_decided(invocation_id, approval)

    def _journal_started(self, journal: ToolInvocationJournal, invocation_id: str | None) -> None:
        if invocation_id:
            journal.record_started(invocation_id)

    def _journal_finished(
        self,
        journal: ToolInvocationJournal,
        invocation_id: str | None,
        result: ToolResult,
        *,
        continue_batch: bool | None = None,
        continue_graph: bool | None = None,
    ) -> None:
        if invocation_id:
            journal.record_finished(
                invocation_id,
                result,
                continue_batch=continue_batch,
                continue_graph=continue_graph,
            )
