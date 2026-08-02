from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import (
    RiskLevel,
    ToolCategory,
    ToolDefinition,
    ToolProvider,
)
from austere.core.tools.contracts.result import (
    FilesystemEffect,
    FilesystemEffectKind,
    ToolResult,
    ToolTermination,
    ToolTerminationKind,
)
from austere.core.tools.contracts.safety import SafetyReviewResult, SafetyVerdict
from austere.core.tools.flow.approval_flow import ToolApprovalFlow
from austere.core.tools.flow.audit_events import ToolAuditEventFactory
from austere.core.tools.flow.journal import NullToolInvocationJournal, ToolInvocationJournal
from austere.core.tools.flow.outcome import ToolAuditEvent, ToolAuditSink, ToolExecutionOutcome
from austere.core.tools.flow.planning_scope import (
    PLAN_ALLOWED_RISKS,
    is_planner_listable,
    planner_resolved_risk,
)
from austere.core.tools.flow.policy.set import (
    ApprovalMode,
    PolicyDecision,
    PolicyResult,
    PolicySet,
    normalize_policy_result,
)
from austere.core.tools.flow.provider_invoker import ToolProviderInvoker
from austere.core.tools.flow.result_preparer import ToolResultPreparer
from austere.core.tools.flow.safety_review import (
    LLM_SAFETY_REVIEW_SAFE_REASON,
    CommandSafetyReviewer,
    SafetyReviewProfile,
)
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
        safety_reviewer: CommandSafetyReviewer | None = None,
        execution_sandboxed: bool = False,
        plan_state_provider: Callable[[], Any] | None = None,
    ):
        self.provider = provider
        self.policy = policy or PolicySet()
        # Returns the live run state (an object with `.data`). When set,
        # evaluate_policy enforces the read-only planner surface while plan
        # mode is active, and denies exit_plan_mode while it is not.
        self.plan_state_provider = plan_state_provider
        # True when first-party shell commands actually run inside the OS
        # sandbox (tool-mode sandbox AND a backend is available). Consulted only
        # to widen the safety-review "safe" bar for physically-confined
        # commands; never relaxes anything for un-sandboxed executions.
        self.execution_sandboxed = execution_sandboxed
        self.approval_callback = approval_callback
        self.user_question_callback = user_question_callback
        self.journal = journal or NullToolInvocationJournal()
        self.mutation_recorder = mutation_recorder
        self.checkpoint_id_provider = checkpoint_id_provider
        self.output_store = output_store
        self.display_path_mapper = display_path_mapper
        self.safety_reviewer = safety_reviewer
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
            raw: dict[str, Any] = {}
            if definition.llm_options.strict is not None:
                raw["strict"] = definition.llm_options.strict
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
            category=definition.category,
            output_handling=definition.output_handling,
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
        filesystem_effect = None
        if invocation.provider == "first_party" and invocation.tool_name in {"write_file", "update_file"}:
            filesystem_effect = FilesystemEffect(FilesystemEffectKind.NO_CHANGE, reason="preflight_invalid")
        return ToolResult(
            status="error",
            text=text,
            error=text,
            filesystem_effect=filesystem_effect,
        )

    def _requires_user_input(self, invocation: ToolInvocation) -> bool:
        return invocation.risk == RiskLevel.USER_INPUT

    def _execution_sandbox_state(self, invocation: ToolInvocation) -> bool | None:
        """Actual confinement for first-party shell calls; unknown otherwise."""
        if invocation.provider != "first_party" or invocation.tool_name not in {"bash", "shell"}:
            return None
        sandbox = invocation.arguments.get("sandbox", True)
        if type(sandbox) is not bool:
            return None
        if sandbox is False:
            return False
        return self.execution_sandboxed

    def _is_sandboxed_exec(self, invocation: ToolInvocation) -> bool:
        """Whether the command gets the physically-confined review profile."""
        return self._execution_sandbox_state(invocation) is True

    def _safety_review_profile(self, invocation: ToolInvocation) -> SafetyReviewProfile:
        """Pick the reviewer's safe bar for the current approval mode.

        Manual mode always reviews with the strict read-only profile — even
        for sandbox-confined commands — so an LLM verdict can never auto-run
        a file edit the mode promises a human will see. The widened sandbox
        profile is exclusive to auto_edits, where writes auto-approve anyway.
        """
        if self.policy.approval_mode == ApprovalMode.MANUAL:
            return SafetyReviewProfile.READ_ONLY
        if self._is_sandboxed_exec(invocation):
            return SafetyReviewProfile.SANDBOX
        return SafetyReviewProfile.HOST

    def _should_safety_review(self, invocation: ToolInvocation) -> bool:
        if self.safety_reviewer is None:
            return False
        # manual and auto_edits both review; auto never reaches here because
        # every REQUIRE_APPROVAL invocation is already auto-approved, but the
        # explicit check keeps the contract readable.
        if self.policy.approval_mode == ApprovalMode.AUTO:
            return False
        if invocation.category != ToolCategory.EXECUTION:
            return False
        # A deliberate escape or malformed sandbox value must never be
        # LLM-safe-auto'd with the physically-confined review profile.
        sandbox = invocation.arguments.get("sandbox", True)
        if type(sandbox) is not bool or sandbox is False:
            return False
        command = invocation.arguments.get("command")
        return isinstance(command, str) and bool(command.strip())

    def evaluate_policy(self, invocation: ToolInvocation) -> PolicyResult:
        enriched = self._enrich_invocation(invocation)
        plan_result = self._plan_mode_policy(enriched)
        if plan_result is not None:
            return plan_result
        return normalize_policy_result(self.policy.decide(enriched))

    def _plan_mode_policy(self, invocation: ToolInvocation) -> PolicyResult | None:
        """Plan-mode overlay on the policy: read-only surface while active.

        Returns None when the overlay has nothing to say (no state provider,
        or the invocation is fine under the current mode) so the ordinary
        PolicySet decides.
        """
        if self.plan_state_provider is None:
            return None
        # Deferred imports: runtime.plan and implementations.plan_mode both
        # reach back through packages that are mid-initialization when
        # tools/__init__ imports this module.
        from austere.core.runtime.plan import is_plan_active
        from austere.core.tools.implementations.plan_mode import PLAN_MODE_ONLY_TOOLS

        state = self.plan_state_provider()
        if not is_plan_active(state):
            if invocation.tool_name in PLAN_MODE_ONLY_TOOLS:
                return PolicyResult(
                    decision=PolicyDecision.DENY,
                    reason=f"{invocation.tool_name} is only available while in plan mode.",
                    rule_name="plan_tools_require_plan_mode",
                )
            return None
        definition = self.definition(invocation.tool_name)
        if definition is None or not is_planner_listable(definition):
            return PolicyResult(
                decision=PolicyDecision.DENY,
                reason="Plan mode allows only safe or read-only tools.",
                rule_name="planner_read_only_tools",
            )
        # A read tool's resolver may escalate an out-of-scope target beyond the
        # read-only set — deny that during planning (e.g. reading outside the
        # workspace), while ordinary in-scope reads pass.
        if planner_resolved_risk(definition, invocation.arguments) not in PLAN_ALLOWED_RISKS:
            return PolicyResult(
                decision=PolicyDecision.DENY,
                reason="Plan mode allows only reads within the workspace; out-of-scope access is blocked.",
                rule_name="planner_read_only_tools",
            )
        return None

    def _denied_by_policy(self, invocation: ToolInvocation, decision: PolicyResult) -> ToolResult:
        return ToolResult(
            status="denied",
            text=f"Tool '{invocation.tool_name}' denied by policy.",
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
        # Computed before the policy event so the TUI can render "reviewing"
        # instead of "review required" — a safe verdict auto-approves without
        # any human prompt, and the event must not promise one.
        pending_safety_review = (
            decision.decision == PolicyDecision.REQUIRE_APPROVAL
            and not auto_approved
            and self._should_safety_review(enriched_invocation)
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
                pending_safety_review=pending_safety_review,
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
        approval_invocation = replace(
            enriched_invocation,
            execution_sandboxed=self._execution_sandbox_state(enriched_invocation),
        )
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
                approval_invocation = replace(approval_invocation, preview=preflight.preview)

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
            safety_review: SafetyReviewResult | None = None
            safe_by_review = False
            if pending_safety_review:
                safety_review = await self.safety_reviewer.review(
                    enriched_invocation,
                    profile=self._safety_review_profile(enriched_invocation),
                )
                self._record(
                    events,
                    audit,
                    self.audit_events.safety_reviewed(
                        enriched_invocation,
                        safety_review,
                        approval_mode=self.policy.approval_mode.value,
                    ),
                )
                if not safety_review.unavailable and safety_review.verdict == SafetyVerdict.SAFE:
                    # One-shot auto-approval: never touches the bash prefix
                    # remember store or any persistent policy rule.
                    auto_approved = True
                    safe_by_review = True
            if auto_approved:
                approved = ToolApprovalResult(
                    approved=True,
                    reason=LLM_SAFETY_REVIEW_SAFE_REASON if safe_by_review else "",
                    continue_batch=True,
                    continue_graph=True,
                )
                self._journal_approval_decided(invocation_journal, invocation_id, approved)
            else:
                if safety_review is not None:
                    approval_invocation = replace(approval_invocation, safety_review=safety_review)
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
            audit=audit,
            invocation_id=invocation_id,
        )
        # A successful result may request a batch stop (ToolResult.stop_batch,
        # e.g. enter_plan_mode): the tool node cancels the remaining calls so
        # nothing executes between the request and its handoff.
        continue_batch = not result.stop_batch
        self._journal_finished(
            invocation_journal,
            invocation_id,
            journal_result,
            continue_batch=continue_batch,
            continue_graph=True,
        )
        events.extend(invoke_events)
        self._record(events, audit, self.audit_events.completed(invocation, result, invocation_id=invocation_id))
        return ToolExecutionOutcome(
            invocation=invocation,
            policy=decision,
            result=result,
            events=events,
            continue_batch=continue_batch,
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
                termination=ToolTermination(
                    kind=ToolTerminationKind.USER_QUESTION_UNANSWERED,
                    reason="no user question UI is available",
                ),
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
                termination=ToolTermination(
                    kind=ToolTerminationKind.USER_QUESTION_UNANSWERED,
                    reason=answer.feedback,
                ),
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
        audit: ToolAuditSink | None = None,
        invocation_id: str | None = None,
    ) -> tuple[ToolResult, ToolResult, list[ToolAuditEvent]]:
        execution_invocation = self._strip_resolver_only_args(self._enrich_invocation(invocation))
        self.provider_invoker.provider = self.provider
        self.provider_invoker.mutation_recorder = self.mutation_recorder
        self.provider_invoker.checkpoint_id_provider = self.checkpoint_id_provider
        invocation_result = await self.provider_invoker.invoke(
            execution_invocation,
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
