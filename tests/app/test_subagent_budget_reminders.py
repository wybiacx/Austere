"""Unit tests for the subagent budget wind-down reminder provider.

The provider is registered per spawn on the sub-runtime (app/subagent.py)
and driven by the engine once per tool observation; these tests drive it
directly with a stub runtime, following the reminder-provider conventions in
test_runtime_subagent_reminders.py. End-to-end delivery through a real
sub-run lives in test_subagent_executor.py.
"""

from __future__ import annotations

import time

from austere.app.subagent import (
    _BUDGET_TIER1_NAME,
    _BUDGET_TIER2_NAME,
    build_subagent_budget_reminder_provider,
)
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from tests.helpers.runtime_reminder_tools import _observation

_TIMEOUT = 1000.0


class _StubRuntime:
    """The three attributes the provider reads: run, token_budget, compact_threshold."""

    def __init__(self, *, token_budget: int = 100_000, compact_threshold: float = 0.9):
        self.token_budget = token_budget
        self.compact_threshold = compact_threshold
        self.run = Run(id="sub-run", history=HistoryStore())


def _context_step(node_id: str, estimated_tokens: int) -> Step:
    return Step(
        id=f"step-{node_id}-{estimated_tokens}",
        node_id=node_id,
        inputs=ContextWindow(estimated_tokens=estimated_tokens),
        output=StepOutput(),
        usage=Usage(),
    )


def _provider(runtime, *, elapsed_fraction: float = 0.0, timeout_seconds: float = _TIMEOUT):
    started = time.monotonic() - elapsed_fraction * timeout_seconds
    return build_subagent_budget_reminder_provider(runtime, started=started, timeout_seconds=timeout_seconds)


def test_wall_clock_tier1_fires_once_and_names_the_wall_clock():
    runtime = _StubRuntime()
    provider = _provider(runtime, elapsed_fraction=0.8)

    first = provider(_observation())
    second = provider(_observation())

    assert [reminder.name for reminder in first] == [_BUDGET_TIER1_NAME]
    assert "Budget notice" in first[0].content
    assert "wall-clock" in first[0].content
    # One-shot doubles as batch dedup: the engine calls the provider once per
    # observation of the same batch.
    assert second == ()


def test_wall_clock_past_tier2_fires_finalize_without_backfilling_tier1():
    runtime = _StubRuntime()
    provider = _provider(runtime, elapsed_fraction=0.95)

    first = provider(_observation())
    second = provider(_observation())

    assert [reminder.name for reminder in first] == [_BUDGET_TIER2_NAME]
    assert "Budget critical" in first[0].content
    assert "wall-clock" in first[0].content
    assert second == ()


def test_context_watermark_fires_tier1_and_names_the_context():
    runtime = _StubRuntime(token_budget=100_000, compact_threshold=0.9)
    # Compaction line = 90_000 tokens; 72_000 is 80% of it.
    runtime.run.state.steps.append(_context_step("gate", 72_000))
    provider = _provider(runtime)

    reminders = provider(_observation())

    assert [reminder.name for reminder in reminders] == [_BUDGET_TIER1_NAME]
    assert "compaction line" in reminders[0].content


def test_context_watermark_reads_calibrated_tokens_when_present():
    # usage 锚定后水位分子取校准值:compact line 是真实口径,本地 60,000 不到
    # 80%,校准 76,000 过线。
    runtime = _StubRuntime(token_budget=100_000, compact_threshold=0.9)
    step = _context_step("gate", 60_000)
    step.inputs.calibrated_tokens = 76_000
    runtime.run.state.steps.append(step)
    provider = _provider(runtime)

    reminders = provider(_observation())

    assert [reminder.name for reminder in reminders] == [_BUDGET_TIER1_NAME]


def test_compact_step_window_is_not_read_as_a_water_level():
    runtime = _StubRuntime(token_budget=100_000, compact_threshold=0.9)
    runtime.run.state.steps.append(_context_step("llm", 1_000))
    # A compact step's window projects the flat transcript — large by
    # construction, but not a water level.
    runtime.run.state.steps.append(_context_step("compact", 500_000))
    provider = _provider(runtime)

    assert provider(_observation()) == ()


def test_first_compaction_fires_tier1_not_tier2():
    # One pressure event is routine (eviction is the zero-LLM-cost first
    # response and the run keeps working) — it must wind the run down, not
    # order an immediate final answer that forfeits the remaining wall clock.
    runtime = _StubRuntime()
    runtime.run.history.append_summary("compacted")
    provider = _provider(runtime)

    reminders = provider(_observation())

    assert [reminder.name for reminder in reminders] == [_BUDGET_TIER1_NAME]
    assert "hit its compaction line once" in reminders[0].content


def test_first_eviction_fires_tier1():
    runtime = _StubRuntime()
    runtime.run.history.append_eviction({"entries": []})
    provider = _provider(runtime)

    reminders = provider(_observation())

    assert [reminder.name for reminder in reminders] == [_BUDGET_TIER1_NAME]


def test_single_hit_eviction_plus_summary_is_one_cycle_and_fires_tier1():
    # The real single-hit layout when eviction alone cannot save enough: the
    # gate lands an EVICTION and the compact step lands a SUMMARY right
    # behind it (strictly adjacent — no other writer runs in between). That
    # is ONE compaction-line hit, not "repeatedly": it must wind down, not
    # order an immediate final answer on the first hit.
    runtime = _StubRuntime()
    runtime.run.history.append_eviction({"entries": []})
    runtime.run.history.append_summary("compacted")
    provider = _provider(runtime)

    reminders = provider(_observation())

    assert [reminder.name for reminder in reminders] == [_BUDGET_TIER1_NAME]
    assert "hit its compaction line once" in reminders[0].content


def test_repeated_pressure_fires_tier2():
    # Two INDEPENDENT compaction-line hits (ordinary work lands between
    # them) are the runaway-exploration signature: refilling the window
    # faster than concluding.
    runtime = _StubRuntime()
    runtime.run.history.append_eviction({"entries": []})
    runtime.run.history.append_message(LLMMessage(role="assistant", content=[TextBlock("kept exploring")]))
    runtime.run.history.append_eviction({"entries": []})
    provider = _provider(runtime)

    reminders = provider(_observation())

    assert [reminder.name for reminder in reminders] == [_BUDGET_TIER2_NAME]
    assert "repeatedly" in reminders[0].content


def test_watermark_and_first_event_yield_a_single_context_cause():
    # The water-mark cause and the event cause are mutually exclusive: one
    # reminder, one context clause, no double-naming of the same pressure.
    runtime = _StubRuntime(token_budget=100_000, compact_threshold=0.9)
    runtime.run.state.steps.append(_context_step("gate", 72_000))
    runtime.run.history.append_eviction({"entries": []})
    provider = _provider(runtime)

    reminders = provider(_observation())

    assert [reminder.name for reminder in reminders] == [_BUDGET_TIER1_NAME]
    assert "compaction line" in reminders[0].content
    assert "hit its compaction line once" not in reminders[0].content


def test_tier1_then_tier2_escalation_each_fires_once():
    runtime = _StubRuntime()
    provider = _provider(runtime, elapsed_fraction=0.8)

    assert [reminder.name for reminder in provider(_observation())] == [_BUDGET_TIER1_NAME]
    assert provider(_observation()) == ()

    # A single pressure event does not escalate past an already-fired tier 1.
    runtime.run.history.append_summary("compacted")
    assert provider(_observation()) == ()

    # The second event does.
    runtime.run.history.append_eviction({"entries": []})
    assert [reminder.name for reminder in provider(_observation())] == [_BUDGET_TIER2_NAME]
    assert provider(_observation()) == ()


def test_below_thresholds_returns_nothing():
    runtime = _StubRuntime()
    runtime.run.state.steps.append(_context_step("llm", 1_000))
    provider = _provider(runtime, elapsed_fraction=0.5)

    assert provider(_observation()) == ()


def test_defensive_zero_budgets_do_not_fire_or_raise():
    runtime = _StubRuntime(token_budget=0)
    provider = _provider(runtime, timeout_seconds=0.0)

    assert provider(_observation()) == ()
