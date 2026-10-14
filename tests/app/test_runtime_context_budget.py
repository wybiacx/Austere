from __future__ import annotations

from types import SimpleNamespace

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.persistence import InMemoryRunStore
from austere.core.tools.providers.local import LocalToolProvider


class BudgetModel:
    def __init__(self, window):
        self.capabilities = SimpleNamespace(context_window=window)
        self.closed = 0

    async def close(self):
        self.closed += 1


def _runtime(tmp_path, budget):
    return AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed"},
        token_budget=budget,
        instructions=InstructionBundle(),
        instruction_cwd=tmp_path,
        memory_enabled=False,
        skills_enabled=False,
        run_store=InMemoryRunStore(),
        run_store_path=tmp_path,
    )


# The headroom boundary matrix belongs to core/context/test_compaction_trigger.py; these
# cases cover the runtime's own min(budget, window) clamp and its missing/zero-window branches.
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "budget, window",
    [(200000, 32000), (32000, None), (40000, 0)],
    ids=["window-clamps", "no-window", "zero-window"],
)
async def test_start_rejects_effective_budget_before_tools_and_closes_client(tmp_path, monkeypatch, budget, window):
    model = BudgetModel(window)
    tools_started = []
    monkeypatch.setattr("austere.app.runtime.models.ModelService.create_client", lambda self: model)

    def tools(_config):
        tools_started.append(True)
        return LocalToolProvider()

    monkeypatch.setattr("austere.app.runtime.tooling.build_first_party_provider", tools)
    runtime = _runtime(tmp_path, budget)
    try:
        with pytest.raises(ValueError, match="effective token_budget.*40000"):
            await runtime.start(approval_callback=None)
        assert not tools_started
        assert model.closed == 1
        assert runtime.models.llm is None
        assert runtime.token_budget == budget
        assert not runtime.run.state.steps
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "budget, window, effective",
    [(40001, 200000, 40001), (200000, 40001, 40001), (200000, None, 200000), (0, 32000, 0)],
)
async def test_start_accepts_valid_budget_or_disabled_compaction(tmp_path, monkeypatch, budget, window, effective):
    model = BudgetModel(window)
    monkeypatch.setattr("austere.app.runtime.models.ModelService.create_client", lambda self: model)
    monkeypatch.setattr("austere.app.runtime.tooling.build_first_party_provider", lambda config: LocalToolProvider())
    runtime = _runtime(tmp_path, budget)
    try:
        await runtime.start(approval_callback=None)
        assert runtime.token_budget == effective
        assert runtime.models.llm is model
    finally:
        await runtime.close()
    assert model.closed == 1
