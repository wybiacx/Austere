from __future__ import annotations

import inspect
import logging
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
from austere.core.tools.user_question import ASK_USER_QUESTION_ANSWERS_ARG, AskUserQuestionResult

if TYPE_CHECKING:
    from austere.core.llm.messages import LLMToolSchema
    from austere.core.persistence.checkpoint import WorkspaceMutationRecorder

ApprovalResponse = bool | ToolApprovalResult
ApprovalCallback = Callable[[ToolInvocation], ApprovalResponse | Awaitable[ApprovalResponse]]
UserQuestionCallback = Callable[
    [ToolInvocation],
    AskUserQuestionResult | Awaitable[AskUserQuestionResult],
]
logger = logging.getLogger(__name__)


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
    ):
        self.provider = provider
        self.policy = policy or PolicySet()
        self.approval_callback = approval_callback
        self.user_question_callback = user_question_callback
        self.journal = journal or NullToolInvocationJournal()
        self.mutation_recorder = mutation_recorder
        self.checkpoint_id_provider = checkpoint_id_provider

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
        return ToolResult(
            status="error",
            text=text,
            error=text,
            metadata={
                **self._policy_metadata(decision),
                "preflight_status": "invalid",
            },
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
        result, invoke_events = await self._invoke_provider(
            invocation,
            policy_result=decision,
            audit=audit,
            invocation_id=invocation_id,
        )
        self._journal_finished(
            invocation_journal,
            invocation_id,
            result,
            continue_batch=True,
            continue_graph=True,
        )
        events.extend(invoke_events)
        self._record(events, audit, self._completed_event(invocation, result))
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
        result, events = await self._invoke_provider(
            answered_invocation,
            policy_result=decision,
            audit=audit,
            invocation_id=invocation_id,
        )
        self._journal_finished(
            invocation_journal,
            invocation_id,
            result,
            continue_batch=True,
            continue_graph=True,
        )
        self._record(events, audit, self._completed_event(invocation, result))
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
    ) -> tuple[ToolResult, list[ToolAuditEvent]]:
        decision = normalize_policy_result(policy_result) if policy_result else self.evaluate_policy(invocation)
        execution_invocation = self._strip_resolver_only_args(invocation)
        metadata = self._policy_metadata(decision)
        events: list[ToolAuditEvent] = []
        self._record(
            events,
            audit,
            ToolAuditEvent(
                ToolAuditKind.TOOL_INVOCATION_STARTED,
                {"name": execution_invocation.tool_name, "arguments": execution_invocation.arguments},
            ),
        )
        started = time.monotonic()
        token = None
        if invocation_id is not None and self.checkpoint_id_provider is not None:
            checkpoint_id = self.checkpoint_id_provider()
            if checkpoint_id:
                token = set_tool_execution_context(
                    ToolExecutionContext(
                        run_id=invocation.run_id,
                        step_id=invocation.step_id,
                        node_id=invocation.node_id,
                        invocation_id=invocation_id,
                        checkpoint_id=checkpoint_id,
                        mutation_recorder=self.mutation_recorder,
                    )
                )
        try:
            result = await self.provider.invoke(execution_invocation.tool_name, execution_invocation.arguments)
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            result = ToolResult(
                status="error",
                text=f"Error executing {execution_invocation.tool_name}: {exc}",
                duration_ms=duration_ms,
                metadata=metadata,
            )
            self._record(events, audit, self._invocation_finished_event(execution_invocation, result))
            return result, events
        finally:
            if token is not None:
                reset_tool_execution_context(token)
        if result.duration_ms == 0:
            result.duration_ms = int((time.monotonic() - started) * 1000)
        result.metadata = {**metadata, **result.metadata}
        self._record(events, audit, self._invocation_finished_event(execution_invocation, result))
        return result, events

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
    ) -> ToolAuditEvent:
        kind = (
            ToolAuditKind.TOOL_INVOCATION_COMPLETED if result.status == "ok" else ToolAuditKind.TOOL_INVOCATION_FAILED
        )
        return ToolAuditEvent(
            kind,
            {
                "name": invocation.tool_name,
                "status": result.status,
                "text": result.text,
                "error": result.error,
                "exit_code": result.exit_code,
                "duration_ms": result.duration_ms,
            },
        )

    def _denied_event(self, invocation: ToolInvocation, result: ToolResult) -> ToolAuditEvent:
        return ToolAuditEvent(
            ToolAuditKind.TOOL_DENIED,
            {
                "name": invocation.tool_name,
                "arguments": invocation.arguments,
                "status": result.status,
                "text": result.text,
            },
        )

    def _completed_event(self, invocation: ToolInvocation, result: ToolResult) -> ToolAuditEvent:
        event_kind = ToolAuditKind.TOOL_DENIED if result.status == "denied" else ToolAuditKind.TOOL_CALL_COMPLETED
        return ToolAuditEvent(
            event_kind,
            {
                "name": invocation.tool_name,
                "arguments": invocation.arguments,
                "status": result.status,
                "text": result.text,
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
