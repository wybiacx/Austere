from __future__ import annotations

from enum import StrEnum
from typing import Any


class HumanStateKey(StrEnum):
    AWAITING_HUMAN = "awaiting_human"
    HUMAN_INPUT_READY = "human_input_ready"


def is_awaiting_human(state: Any) -> bool:
    return bool(state.data.get(HumanStateKey.AWAITING_HUMAN.value))


def is_human_input_ready(state: Any) -> bool:
    return bool(state.data.get(HumanStateKey.HUMAN_INPUT_READY.value))


def is_waiting_for_human(state: Any) -> bool:
    return is_awaiting_human(state) and not is_human_input_ready(state)


def mark_awaiting_human(state: Any) -> None:
    state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    state.data.pop(HumanStateKey.HUMAN_INPUT_READY.value, None)


def mark_human_input_ready(state: Any) -> None:
    state.data[HumanStateKey.HUMAN_INPUT_READY.value] = True


def clear_human_state(state: Any) -> None:
    state.data.pop(HumanStateKey.AWAITING_HUMAN.value, None)
    state.data.pop(HumanStateKey.HUMAN_INPUT_READY.value, None)
