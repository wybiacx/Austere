from __future__ import annotations

from austere.core.context import ContextWindow, TruncationReport
from austere.core.context.calibration import (
    CALIBRATION_RATIO_MAX,
    CALIBRATION_RATIO_MIN,
    CalibrationAnchor,
    latest_calibration_anchor,
)
from austere.core.context.token_counter import TOKEN_ESTIMATOR_VERSION
from austere.core.runtime.step import Step, StepOutput, Usage


def _step(
    node_id: str,
    *,
    prompt_tokens: int,
    estimated_tokens: int,
    step_id: str = "s",
    estimator_version: int = TOKEN_ESTIMATOR_VERSION,
) -> Step:
    return Step(
        id=step_id,
        node_id=node_id,
        inputs=ContextWindow(
            estimated_tokens=estimated_tokens,
            estimator_version=estimator_version,
            truncation_report=TruncationReport(),
        ),
        output=StepOutput(text="ok"),
        usage=Usage(prompt_tokens=prompt_tokens, total_tokens=prompt_tokens),
    )


def test_anchor_picks_latest_qualifying_llm_step():
    steps = [
        _step("llm", prompt_tokens=100, estimated_tokens=80, step_id="old"),
        _step("gate", prompt_tokens=0, estimated_tokens=90),
        _step("llm", prompt_tokens=200, estimated_tokens=120, step_id="new"),
        _step("gate", prompt_tokens=0, estimated_tokens=130),
    ]

    anchor = latest_calibration_anchor(steps)

    assert anchor == CalibrationAnchor(usage_tokens=200, local_tokens=120)


def test_anchor_skips_compact_steps():
    # compact/summarize step 的 usage 可能是纠正重试两次请求的合计,inputs 又是
    # flat transcript——分子分母都不成口径,必须跳过。
    steps = [
        _step("llm", prompt_tokens=100, estimated_tokens=80),
        _step("compact", prompt_tokens=500, estimated_tokens=60),
    ]

    assert latest_calibration_anchor(steps) == CalibrationAnchor(usage_tokens=100, local_tokens=80)


def test_anchor_skips_llm_steps_without_usage_or_estimate():
    steps = [
        _step("llm", prompt_tokens=100, estimated_tokens=80, step_id="good"),
        _step("llm", prompt_tokens=0, estimated_tokens=90, step_id="no_usage"),
        _step("llm", prompt_tokens=110, estimated_tokens=0, step_id="no_estimate"),
    ]

    assert latest_calibration_anchor(steps) == CalibrationAnchor(usage_tokens=100, local_tokens=80)


def test_anchor_rejects_steps_from_another_estimator_version():
    # 版本门:旧计数口径 run(resume 场景,旧快照缺键为 0)的 estimated_tokens
    # 不能作 ratio 分母——issue 018 前的口径分母虚高,会把 calibrated 压到
    # 真实值的一半以下。宁可无锚也不用被污染的 ratio。
    stale = _step("llm", prompt_tokens=461_836, estimated_tokens=735_316, estimator_version=0)

    assert latest_calibration_anchor([stale]) is None

    current = _step("llm", prompt_tokens=100, estimated_tokens=80, step_id="current")
    assert latest_calibration_anchor([current, stale]) == CalibrationAnchor(usage_tokens=100, local_tokens=80)

    previous = _step("llm", prompt_tokens=900, estimated_tokens=100, estimator_version=TOKEN_ESTIMATOR_VERSION - 1)
    assert latest_calibration_anchor([previous]) is None
    assert latest_calibration_anchor([current, previous]) == CalibrationAnchor(usage_tokens=100, local_tokens=80)


def test_anchor_filters_model_sources_and_can_reuse_an_earlier_source():
    first = _step("llm", prompt_tokens=100, estimated_tokens=50)
    first.inputs.model_source = "A"
    second = _step("llm", prompt_tokens=300, estimated_tokens=100)
    second.inputs.model_source = "B"
    legacy = _step("llm", prompt_tokens=900, estimated_tokens=200)
    steps = [first, second, legacy]
    assert latest_calibration_anchor(steps, model_source="A") == CalibrationAnchor(100, 50)
    assert latest_calibration_anchor(steps, model_source="B") == CalibrationAnchor(300, 100)
    assert latest_calibration_anchor(steps, model_source="C") is None
    assert latest_calibration_anchor(steps, model_source="") is None
    assert latest_calibration_anchor(steps) == CalibrationAnchor(900, 200)


def test_anchor_is_none_without_qualifying_step():
    assert latest_calibration_anchor([]) is None
    assert latest_calibration_anchor([_step("gate", prompt_tokens=0, estimated_tokens=50)]) is None


def test_ratio_reflects_usage_over_local():
    assert CalibrationAnchor(usage_tokens=177, local_tokens=100).ratio() == 1.77


def test_ratio_clamps_both_ends():
    # 退化锚(如测试 fake LLM 报 prompt_tokens=3 对 local 15k)不能把估算清零,
    # 异常大的锚也不能把触发线压没。
    assert CalibrationAnchor(usage_tokens=3, local_tokens=15_000).ratio() == CALIBRATION_RATIO_MIN
    assert CalibrationAnchor(usage_tokens=1_000_000, local_tokens=100).ratio() == CALIBRATION_RATIO_MAX
