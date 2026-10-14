from __future__ import annotations

import pytest

from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.calibration import CalibrationAnchor
from austere.core.context.compaction import (
    compact_trigger_tokens,
    validate_compact_threshold,
    validate_compaction_budget,
)
from austere.core.context.history_store import HistoryStore
from austere.core.context.token_counter import TOKEN_ESTIMATOR_VERSION
from austere.core.orchestration.context import PolicyContextBuilder


@pytest.mark.parametrize(
    "budget, threshold, expected",
    [
        (200_000, 0.9, 160_000),
        (500_000, 0.9, 450_000),
        (1_000_000, 0.9, 900_000),
        (200_000, 0.5, 100_000),
        (200_000, 1.0, 160_000),
        (40_001, 0.9, 1),
        (40_000, 0.9, 0),
        (10_000, 0.9, 0),
        (0, 0.9, 0),
        (-1, 0.9, 0),
    ],
)
def test_compaction_trigger_reserves_at_least_40k(budget, threshold, expected):
    assert compact_trigger_tokens(budget, threshold) == expected


@pytest.mark.parametrize("value", [0, -1, 2, float("nan"), float("inf"), -float("inf"), True, False, "0.9", None])
def test_invalid_threshold_rejected_with_disable_hint(value):
    with pytest.raises(ValueError, match="compact_threshold.*token_budget <= 0"):
        validate_compact_threshold(value)


@pytest.mark.parametrize("value", [0.001, 0.9, 1])
def test_valid_threshold_normalized(value):
    result = validate_compact_threshold(value)
    assert isinstance(result, float)
    assert result == value


@pytest.mark.parametrize("budget", [1, 32_000, 40_000])
def test_budget_without_compaction_headroom_rejected_with_disable_hint(budget):
    with pytest.raises(ValueError, match=r"effective token_budget.*40000.*token_budget <= 0"):
        validate_compaction_budget(budget)


@pytest.mark.parametrize("budget", [40_001, 200_000, 0, -1])
def test_budget_with_headroom_or_disabled_compaction_accepted(budget):
    validate_compaction_budget(budget)


class FixedCounter:
    estimator_version = TOKEN_ESTIMATOR_VERSION

    def __init__(self, tokens):
        self.tokens = tokens

    def count(self, messages, tools=None, *, include_image_payload=True):
        return self.tokens


@pytest.mark.asyncio
@pytest.mark.parametrize("tokens, overflow", [(159_999, 0), (160_000, 0), (160_001, 1)])
@pytest.mark.parametrize("kind", ["adaptive", "policy"])
async def test_builders_share_trigger_boundary(kind, tokens, overflow):
    kwargs = dict(token_budget=200_000, token_counter=FixedCounter(tokens), compact_threshold=0.9)
    builder = AdaptiveHistoryBuilder(**kwargs) if kind == "adaptive" else PolicyContextBuilder(lambda *_: [], **kwargs)
    window = await builder.build(HistoryStore(), node_id="gate")
    assert window.truncation_report.overflow_tokens == overflow


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [0, -1])
@pytest.mark.parametrize("kind", ["adaptive", "policy"])
async def test_nonpositive_budget_still_disables_compaction(kind, budget):
    kwargs = dict(token_budget=budget, token_counter=FixedCounter(1_000_000))
    builder = AdaptiveHistoryBuilder(**kwargs) if kind == "adaptive" else PolicyContextBuilder(lambda *_: [], **kwargs)
    window = await builder.build(HistoryStore(), node_id="gate")
    assert window.truncation_report.overflow_tokens == 0


@pytest.mark.asyncio
async def test_trigger_calibration_preserves_raw_estimate():
    builder = AdaptiveHistoryBuilder(
        token_budget=200_000,
        token_counter=FixedCounter(80_001),
        anchor_provider=lambda: CalibrationAnchor(usage_tokens=200, local_tokens=100),
    )
    window = await builder.build(HistoryStore(), node_id="gate")
    assert window.estimated_tokens == 80_001
    assert window.calibrated_tokens == 160_002
    assert window.truncation_report.overflow_tokens == 1
