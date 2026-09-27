from __future__ import annotations

import contextvars
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class FakeTimer:
    due_at: float
    callback: Callable[[], None]
    context: contextvars.Context
    canceled: bool = False
    fired: bool = False

    def cancel(self) -> None:
        self.canceled = True

    def fire(self) -> None:
        self.fired = True
        self.context.run(self.callback)


class ReminderClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.timers: list[FakeTimer] = []

    def time(self) -> float:
        return self.now

    def call_later(self, delay: float, callback: Callable[[], None], *, context: contextvars.Context) -> FakeTimer:
        timer = FakeTimer(self.now + delay, callback, context)
        self.timers.append(timer)
        return timer

    def advance(self, seconds: float) -> None:
        self.now += seconds
        for timer in tuple(self.timers):
            if not timer.canceled and not timer.fired and timer.due_at <= self.now:
                timer.fire()
