from __future__ import annotations

import pytest

from austere.core.runtime.plan import (
    activate_plan_mode,
    deactivate_plan_mode,
)
from austere.core.tools.implementations.plan_mode import (
    ENTER_PLAN_MODE_TOOL,
    PLAN_MODE_ONLY_TOOLS,
)
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.plan_mode import (
    PLAN_SYSTEM_MARKER,
    _runtime,
)


@pytest.mark.asyncio
async def test_context_switcher_swaps_profile_and_tools(tmp_path):
    runtime = _runtime(tmp_path)
    llm_context, _compact = runtime.build_context_builders()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))

    react_window = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    react_system = llm_text(react_window.llm_messages[0])
    react_tools = {schema.name for schema in react_window.llm_tools or []}
    assert PLAN_SYSTEM_MARKER not in react_system
    assert react_tools.isdisjoint(PLAN_MODE_ONLY_TOOLS)
    assert "write_file" in react_tools

    activate_plan_mode(runtime.run.state, "plan it")
    plan_window = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    plan_system = llm_text(plan_window.llm_messages[0])
    plan_tools = {schema.name for schema in plan_window.llm_tools or []}
    assert PLAN_SYSTEM_MARKER in plan_system
    assert plan_tools >= PLAN_MODE_ONLY_TOOLS
    assert ENTER_PLAN_MODE_TOOL not in plan_tools
    assert "write_file" not in plan_tools

    # gate and llm share the same switcher instance.
    gate_window = await llm_context.build(runtime.history, node_id="gate", run_id=runtime.run.id)
    assert {schema.name for schema in gate_window.llm_tools or []} == plan_tools

    deactivate_plan_mode(runtime.run.state)
    back = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    assert {schema.name for schema in back.llm_tools or []}.isdisjoint(PLAN_MODE_ONLY_TOOLS)
