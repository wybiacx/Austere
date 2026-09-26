from __future__ import annotations

import pytest

from austere.core.context import HistoryStore, TiktokenCounter
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.calibration import CalibrationAnchor
from tests.helpers.llm_messages import llm_from_dict


def _store(*, tool_result_chars: int = 0) -> HistoryStore:
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "question " * 40}))
    if tool_result_chars:
        from austere.core.tools.contracts.observation import ToolObservation
        from austere.core.tools.contracts.result import ToolResult

        store.append_message(
            llm_from_dict(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": "call_1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
                    ],
                }
            )
        )
        store.append_tool_observation(
            ToolObservation(
                tool_call_id="call_1",
                tool_name="read",
                arguments={},
                result=ToolResult(status="ok", text="x" * tool_result_chars),
            )
        )
        store.append_message(llm_from_dict({"role": "user", "content": "filler " * 500}))
        store.append_message(llm_from_dict({"role": "assistant", "content": "filler " * 500}))
    store.append_message(llm_from_dict({"role": "assistant", "content": "answer " * 40}))
    return store


def _builder(
    token_budget: int,
    *,
    anchor: CalibrationAnchor | None = None,
    token_counter: TiktokenCounter | None = None,
) -> AdaptiveHistoryBuilder:
    return AdaptiveHistoryBuilder(
        token_budget=token_budget,
        token_counter=token_counter if token_counter is not None else TiktokenCounter(),
        compact_threshold=0.9,
        anchor_provider=(lambda: anchor) if anchor is not None else None,
    )


async def _local_tokens(store: HistoryStore) -> int:
    window = await _builder(0).build(store, node_id="llm", run_id="r1")
    return window.estimated_tokens


@pytest.mark.asyncio
@pytest.mark.parametrize("anchor", [None, CalibrationAnchor(200, 100)])
async def test_sync_projection_matches_async_builder_after_summary(anchor):
    store = _store()
    store.append_summary("short summary")
    store.append_message(llm_from_dict({"role": "user", "content": "retained reminder"}))
    builder = _builder(50_000, anchor=anchor)

    synchronous = builder.build_window(store, node_id="compact", run_id="r1")
    asynchronous = await builder.build(store, node_id="compact", run_id="r1")

    assert synchronous == asynchronous


@pytest.mark.asyncio
async def test_no_anchor_keeps_pure_local_behavior():
    store = _store()
    window = await _builder(50_000).build(store, node_id="llm", run_id="r1")

    assert window.calibrated_tokens is None
    assert window.truncation_report.calibration_ratio is None
    assert window.truncation_report.overflow_tokens == 0


@pytest.mark.asyncio
async def test_ratio_above_one_triggers_overflow_before_local_line():
    store = _store()
    local = await _local_tokens(store)
    budget = 40_000 + int(local * 1.5)  # 本地口径线 1.5×local:无锚不触发
    anchor = CalibrationAnchor(usage_tokens=200, local_tokens=100)  # ratio 2.0

    unanchored = await _builder(budget).build(store, node_id="llm", run_id="r1")
    anchored = await _builder(budget, anchor=anchor).build(store, node_id="llm", run_id="r1")

    assert unanchored.truncation_report.overflow_tokens == 0
    assert anchored.truncation_report.overflow_tokens > 0
    assert anchored.truncation_report.calibration_ratio == 2.0


@pytest.mark.asyncio
async def test_ratio_below_one_delays_overflow():
    store = _store()
    local = await _local_tokens(store)
    budget = 40_000 + int(local * 0.8)  # 本地口径线 0.8×local:无锚必触发
    anchor = CalibrationAnchor(usage_tokens=50, local_tokens=100)  # ratio 0.5

    unanchored = await _builder(budget).build(store, node_id="llm", run_id="r1")
    anchored = await _builder(budget, anchor=anchor).build(store, node_id="llm", run_id="r1")

    assert unanchored.truncation_report.overflow_tokens > 0
    assert anchored.truncation_report.overflow_tokens == 0


@pytest.mark.asyncio
async def test_calibrated_tokens_scale_local_estimate():
    store = _store()
    local = await _local_tokens(store)
    anchor = CalibrationAnchor(usage_tokens=177, local_tokens=100)

    window = await _builder(50_000, anchor=anchor).build(store, node_id="llm", run_id="r1")

    assert window.calibrated_tokens == round(local * 1.77)


@pytest.mark.asyncio
async def test_estimated_tokens_stay_local_under_anchor():
    # 反馈环红线:estimated_tokens 落到 step 后是下一次 ratio 的分母,
    # 有锚时它必须仍等于纯本地计数,否则 ratio 自乘复利。
    store = _store()
    local = await _local_tokens(store)

    window = await _builder(50_000, anchor=CalibrationAnchor(usage_tokens=200, local_tokens=100)).build(
        store, node_id="llm", run_id="r1"
    )

    assert window.estimated_tokens == local


@pytest.mark.asyncio
async def test_anchor_scales_tool_result_overflow_line():
    # 锚 2× 时,本地未过名义线也应报告超线(触发线已换算到本地口径)。
    store = _store(tool_result_chars=8_000)
    local = await _local_tokens(store)
    budget = 40_000 + int(local * 1.5)
    anchor = CalibrationAnchor(usage_tokens=200, local_tokens=100)

    unanchored = await _builder(budget).build(store, node_id="llm", run_id="r1")
    anchored = await _builder(budget, anchor=anchor).build(store, node_id="llm", run_id="r1")

    assert unanchored.truncation_report.overflow_tokens == 0
    assert anchored.truncation_report.overflow_tokens > 0
    assert anchored.estimated_tokens == unanchored.estimated_tokens == local


@pytest.mark.asyncio
async def test_custom_counter_without_declared_version_never_calibrates():
    # counter 自己声明口径版本;未声明(自定义实现)按 0:窗口打 0 戳、
    # 不套用校准比——口径未知不跨口径乘比,产出的估算也永不成锚。
    class FlatCounter:
        def count(self, messages, tools=None, *, include_image_payload=True):
            return 123

    builder = AdaptiveHistoryBuilder(
        token_budget=50_000,
        token_counter=FlatCounter(),
        anchor_provider=lambda: CalibrationAnchor(usage_tokens=200, local_tokens=100),
    )

    window = await builder.build(_store(), node_id="llm", run_id="r1")

    assert window.estimated_tokens == 123
    assert window.estimator_version == 0
    assert window.calibrated_tokens is None


@pytest.mark.asyncio
async def test_anchor_is_inert_without_token_counter():
    builder = AdaptiveHistoryBuilder(
        token_budget=50_000,
        token_counter=None,
        anchor_provider=lambda: CalibrationAnchor(usage_tokens=200, local_tokens=100),
    )

    window = await builder.build(_store(), node_id="llm", run_id="r1")

    assert window.estimated_tokens == 0
    assert window.calibrated_tokens is None
    assert window.truncation_report.calibration_ratio is None
