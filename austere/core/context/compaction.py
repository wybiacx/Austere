"""Shared automatic-compaction trigger for routing and context status."""

import math

MIN_COMPACT_HEADROOM = 40_000


def validate_compact_threshold(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 1 or not math.isfinite(value):
        raise ValueError(
            "compact_threshold must be a finite number greater than 0 and at most 1; "
            "set token_budget <= 0 to disable automatic compaction"
        )
    return float(value)


def validate_compaction_budget(token_budget: int) -> None:
    if 0 < token_budget <= MIN_COMPACT_HEADROOM:
        raise ValueError(
            f"effective token_budget ({token_budget}) must exceed {MIN_COMPACT_HEADROOM} tokens "
            "to reserve compaction headroom; choose a larger budget/model or set token_budget <= 0 "
            "to disable automatic compaction"
        )


def compact_trigger_tokens(token_budget: int, compact_threshold: float) -> int:
    if token_budget <= 0:
        return 0
    return max(0, min(int(token_budget * compact_threshold), token_budget - MIN_COMPACT_HEADROOM))
