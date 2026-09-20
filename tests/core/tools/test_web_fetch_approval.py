from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from austere.core.persistence.web_pages import WebPageStore
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import ApprovalMode, PolicyDecision, PolicyRule, build_default_tool_policy
from austere.core.tools.implementations.web.provider import build_web_provider
from austere.core.tools.implementations.web.query import WebFetchService
from tests.helpers.web_fetch import FakeWebReader, _install_fake_web_fetch_client, _web_response


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "human_approves", "policy_denies", "executes", "approval_requested"),
    [
        (ApprovalMode.MANUAL, True, False, True, True),
        (ApprovalMode.MANUAL, False, False, False, True),
        (ApprovalMode.AUTO_EDITS, True, False, True, True),
        (ApprovalMode.AUTO_EDITS, False, False, False, True),
        (ApprovalMode.AUTO, False, False, True, False),
        (ApprovalMode.MANUAL, True, True, False, False),
        (ApprovalMode.AUTO_EDITS, True, True, False, False),
        (ApprovalMode.AUTO, True, True, False, False),
    ],
)
async def test_local_web_fetch_uses_ordinary_approval_without_execution_safety_review(
    tmp_path, monkeypatch, mode, human_approves, policy_denies, executes, approval_requested
):
    url = "http://127.0.0.1:3000/docs"
    requests = []

    def http(method, request_url, follow_redirects):
        requests.append(request_url)
        return _web_response(method, request_url, headers={"content-type": "text/plain"}, content=b"Local fact")

    _install_fake_web_fetch_client(monkeypatch, http)
    reader = FakeWebReader()
    factory = Mock(return_value=reader)
    store = WebPageStore(tmp_path)
    service = WebFetchService(store=store, llm_factory=factory, retry_delays=())
    policy = build_default_tool_policy()
    policy.approval_mode = mode
    if policy_denies:
        policy.rules.insert(0, PolicyRule(decision=PolicyDecision.DENY, tool_names=frozenset({"web_fetch"})))
    approval = Mock(return_value=human_approves)
    reviewer = AsyncMock()
    executor = ToolExecutor(
        build_web_provider(service), policy=policy, approval_callback=approval, safety_reviewer=reviewer
    )
    invocation = ToolInvocation(
        tool_name="web_fetch", arguments={"query": "Read the local fact", "url": url}, run_id="run_a", node_id="tools"
    )

    outcome = await executor.execute(invocation, invocation_id="web_local")

    assert outcome.result.status == ("ok" if executes else "denied")
    assert outcome.policy.decision == (PolicyDecision.DENY if policy_denies else PolicyDecision.REQUIRE_APPROVAL)
    assert approval.call_count == int(approval_requested)
    if approval_requested:
        approved_invocation = approval.call_args.args[0]
        assert approved_invocation.arguments == invocation.arguments
        assert approved_invocation.risk == RiskLevel.NETWORK
        assert approved_invocation.category == ToolCategory.WEB
    reviewer.review.assert_not_called()
    assert requests == ([url] if executes else [])
    assert factory.call_count == int(executes)
    assert len(reader.requests) == int(executes)
    assert reader.closed is executes
    assert (store.lookup("run_a", url) is not None) is executes
    if executes:
        assert f"Source: {url}" in outcome.result.text
