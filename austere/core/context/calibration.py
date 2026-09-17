"""Usage 锚定的 context 估算校准(issue 019)。

本地 tokenizer(固定 cl100k)对 provider 真实计数的偏差是系统性的
(claude 实测 1.55×–1.85×),而每个 llm step 都持久化了同一次调用的
本地估算(``inputs.estimated_tokens``)与 provider 实报
(``usage.prompt_tokens``)。从最新一次合格调用学出比例:

    ratio = usage_last / local_last

校准即 ``local_now × ratio``——它与"锚定增量"公式
``usage_last + ratio × (local_now − local_last)`` 精确等价,因此无需
跨 step 减法,SUMMARY/EVICTION 导致的投影收缩天然稳健,每次合格
llm 调用自动重新锚定,误差不累积。

锚点只取 ``node_id == "llm"`` 的 step:compact/summarize step 的
usage 可能是纠正重试两次请求的合计,其 inputs 又是 flat transcript,
分子分母都不成口径。ratio 的 clamp 带覆盖实测偏差并为退化锚
(如测试 fake LLM 报出的极小 usage)兜底。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from austere.core.context.token_counter import TOKEN_ESTIMATOR_VERSION

CALIBRATION_RATIO_MIN = 0.25
CALIBRATION_RATIO_MAX = 4.0


@dataclass(frozen=True)
class CalibrationAnchor:
    usage_tokens: int
    local_tokens: int

    def ratio(self) -> float:
        raw = self.usage_tokens / self.local_tokens
        return min(max(raw, CALIBRATION_RATIO_MIN), CALIBRATION_RATIO_MAX)


def latest_calibration_anchor(steps: Sequence[Any], *, model_source: str | None = None) -> CalibrationAnchor | None:
    # 参数按 duck-typing 读 step 的 node_id / usage / inputs 三个属性:
    # core/runtime 依赖 core/context,反向 import Step 会成环。
    # 倒序扫描通常在尾部一两步内命中(react 每轮都产 llm step);provider 从不
    # 报 usage 时退化为每次 build 的全量属性扫描——只读、无分词,成本可忽略。
    for step in reversed(steps):
        if getattr(step, "node_id", None) != "llm":
            continue
        usage = getattr(step, "usage", None)
        inputs = getattr(step, "inputs", None)
        usage_tokens = getattr(usage, "prompt_tokens", 0) if usage else 0
        local_tokens = getattr(inputs, "estimated_tokens", 0) if inputs else 0
        # 版本门:分母必须是当前计数口径产出的估算。旧口径 run(resume 场景)
        # 的 step 版本不匹配(旧快照缺键为 0),跳过——宁可无锚也不用被污染的
        # ratio。
        if getattr(inputs, "estimator_version", 0) != TOKEN_ESTIMATOR_VERSION:
            continue
        if model_source is not None and (not model_source or getattr(inputs, "model_source", "") != model_source):
            continue
        if usage_tokens > 0 and local_tokens > 0:
            return CalibrationAnchor(usage_tokens=usage_tokens, local_tokens=local_tokens)
    return None
