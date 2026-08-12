"""交互端口返回形状的单元钉扎。

这些三元组是下游流程的语义开关:plan-mode headless 流程依赖 DENY 端口的
"拒绝可终结批次与图"(tests/app/test_plan_mode_flows.py),subagent 派生
依赖 deny-continue 端口的"拒绝以 observation 回流、图继续"(issues/013)。
形状变化必须在这里显式现身,而不是通过上层集成测试间接失败。
"""

from __future__ import annotations

import pytest

from austere.app.interactions import (
    DENY_CONTINUE_USER_INTERACTION_PORT,
    DENY_USER_INTERACTION_PORT,
    HEADLESS_AUTO_DENY_REASON,
)
from austere.core.tools.contracts.invocation import ToolInvocation


def _invocation() -> ToolInvocation:
    return ToolInvocation(tool_name="bash", arguments={"command": "run"}, run_id="run-1", node_id="tools")


@pytest.mark.asyncio
async def test_deny_port_halts_batch_and_graph():
    approval = await DENY_USER_INTERACTION_PORT.request_tool_approval(_invocation())
    assert approval.approved is False
    assert approval.continue_batch is False
    assert approval.continue_graph is False


@pytest.mark.asyncio
async def test_deny_port_user_question_halts_graph():
    answer = await DENY_USER_INTERACTION_PORT.request_user_questions(_invocation())
    assert answer.answered is False
    assert answer.continue_graph is False


@pytest.mark.asyncio
async def test_deny_continue_port_keeps_batch_and_graph_alive():
    approval = await DENY_CONTINUE_USER_INTERACTION_PORT.request_tool_approval(_invocation())
    assert approval.approved is False
    assert approval.continue_batch is True
    assert approval.continue_graph is True
    # reason 是模型唯一能看到的信号(须解释自动拒绝并劝退重试),精确钉住。
    assert approval.reason == HEADLESS_AUTO_DENY_REASON


@pytest.mark.asyncio
async def test_deny_continue_port_user_question_stays_fail_safe():
    answer = await DENY_CONTINUE_USER_INTERACTION_PORT.request_user_questions(_invocation())
    assert answer.answered is False
    assert answer.continue_graph is False
