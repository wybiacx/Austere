"""Shared automatic-compaction trigger for routing and context status."""

MIN_COMPACT_HEADROOM = 40_000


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
