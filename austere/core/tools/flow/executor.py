from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from austere.core.tools.contracts import metadata as tool_metadata
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import (
    RiskLevel,
    ToolDefinition,
    ToolProvider,
)
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.approval_flow import ToolApprovalFlow
from austere.core.tools.flow.audit_events import ToolAuditEventFactory
from austere.core.tools.flow.journal import NullToolInvocationJournal, ToolInvocationJournal
from austere.core.tools.flow.outcome import ToolAuditEvent, ToolAuditSink, ToolExecutionOutcome
from austere.core.tools.flow.policy.set import (
    PolicyDecision,
    PolicyResult,
    PolicySet,
    normalize_policy_result,
)
from austere.core.tools.flow.provider_invoker import ToolProviderInvoker
from austere.core.tools.flow.result_preparer import ToolResultPreparer
from austere.core.tools.implementations.user_question import (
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
        self.result_preparer = ToolResultPreparer(output_store)
        self.audit_events = ToolAuditEventFactory(self.display_arguments)
        self.approval_flow = ToolApprovalFlow(provider, self.policy, approval_callback)
        self.provider_invoker = ToolProviderInvoker(
            provider,
            audit_events=self.audit_events,
            mutation_recorder=mutation_recorder,
            checkpoint_id_provider=checkpoint_id_provider,
        )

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
        return replace(
            invocation,
            risk=risk,
            provider=definition.provider,
            metadata={**definition.metadata, **invocation.metadata},
        )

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
        self._sync_approval_flow()
        return await self.approval_flow.with_preview(invocation)

    async def _preflight(self, invocation: ToolInvocation):
        self._sync_approval_flow()
        return await self.approval_flow.preflight(invocation)

    def _preflight_invalid_result(self, invocation: ToolInvocation, decision: PolicyResult, message: str) -> ToolResult:
        text = message or f"Error: tool '{invocation.tool_name}' failed preflight validation."
        metadata = {
            **self._policy_metadata(decision),
            tool_metadata.PREFLIGHT_STATUS: "invalid",
        }
        if invocation.provider == "first_party" and invocation.tool_name in {"write_file", "update_file"}:
            metadata[tool_metadata.ROLLBACK_NO_CHANGE] = True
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
            tool_metadata.POLICY_DECISION: decision.decision.value,
            tool_metadata.POLICY_REASON: decision.reason,
            tool_metadata.POLICY_RULE: decision.rule_name,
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
                tool_metadata.APPROVAL_APPROVED: False,
                tool_metadata.APPROVAL_REASON: approval.reason,
                tool_metadata.APPROVAL_FEEDBACK: approval.feedback,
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
            self.audit_events.policy_decided(
                invocation,
                decision,
                auto_approved=auto_approved,
                approval_mode=self.policy.approval_mode.value,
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
            self._record(events, audit, self.audit_events.denied(invocation, result))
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
                self._record(events, audit, self.audit_events.invocation_finished(enriched_invocation, result))
                self._record(events, audit, self.audit_events.completed(enriched_invocation, result))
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
                    self.audit_events.approval_required(invocation, decision),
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
                self._record(events, audit, self.audit_events.denied(invocation, result))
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
        self._record(events, audit, self.audit_events.completed(invocation, result, invocation_id=invocation_id))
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
        # Human-input tools are a flow adapter: the executor pauses for the UI
        # answer, then invokes the provider with the answer attached.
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
            events = [self.audit_events.denied(invocation, result)]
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
            events = [self.audit_events.denied(invocation, result)]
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
        self._record(events, audit, self.audit_events.completed(invocation, result, invocation_id=invocation_id))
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
        execution_invocation = self._strip_resolver_only_args(self._enrich_invocation(invocation))
        metadata = self._policy_metadata(decision)
        self.provider_invoker.provider = self.provider
        self.provider_invoker.mutation_recorder = self.mutation_recorder
        self.provider_invoker.checkpoint_id_provider = self.checkpoint_id_provider
        invocation_result = await self.provider_invoker.invoke(
            execution_invocation,
            metadata=metadata,
            audit=audit,
            invocation_id=invocation_id,
        )
        result = invocation_result.result
        events = list(invocation_result.events)
        if invocation_result.finished_event_recorded:
            return result, result, events
        context_result, journal_result = self.result_preparer.prepare(
            execution_invocation,
            result,
            invocation_id=invocation_id,
        )
        self._record(
            events,
            audit,
            self.audit_events.invocation_finished(execution_invocation, context_result, invocation_id=invocation_id),
        )
        return context_result, journal_result, events

    async def _approve(self, invocation: ToolInvocation) -> ToolApprovalResult:
        self._sync_approval_flow()
        return await self.approval_flow.approve(invocation)

    def _sync_approval_flow(self) -> None:
        self.approval_flow.provider = self.provider
        self.approval_flow.policy = self.policy
        self.approval_flow.approval_callback = self.approval_callback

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
