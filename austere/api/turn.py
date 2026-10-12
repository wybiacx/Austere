from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from austere.api.errors import AustereExecutionError
from austere.api.results import ResultCursor, result_from_run
from austere.api.types import FinishReason, SDKError, TurnResult, TurnStatus, TurnTrigger
from austere.app.session import AgentSession
from austere.core.orchestration.engine import StepLimitExceeded

if TYPE_CHECKING:
    from austere.app.session import SessionCommandResult


async def await_cleanup(task: asyncio.Task[None]) -> None:
    """Finish owned cleanup before propagating cancellation, including repeated cancels."""
    canceled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            canceled = True
    task.result()
    if canceled:
        raise asyncio.CancelledError


class TurnExecution:
    """One owned task; both buffered and streaming callers await this outcome."""

    def __init__(
        self,
        session: AgentSession,
        factory: Callable[[], Awaitable[SessionCommandResult]],
        *,
        timeout: float | None,
        on_done: Callable[[], None],
        decision_reason: Callable[[], FinishReason | None],
        trigger: TurnTrigger = "message",
    ) -> None:
        self.session = session
        self.factory = factory
        self.trigger = trigger
        self.timeout = timeout
        self.on_done = on_done
        self.decision_reason = decision_reason
        self.id = str(uuid.uuid4())
        self.run_id = session.runtime.run.id
        self.external_error: Exception | None = None
        self.cursor = ResultCursor.capture(session.runtime.run)
        self.result: TurnResult | None = None
        self.failure: AustereExecutionError | None = None
        self.stop_reason: FinishReason | None = None
        self.task: asyncio.Task[None] | None = None

    def start(self) -> None:
        # Eager: the session takes turn ownership (and opens the steer inbox)
        # before this returns, so a host that sees "running" can steer at once.
        self.task = asyncio.Task(self._drive(), loop=asyncio.get_running_loop(), eager_start=True)

    def request_stop(self, reason: str, *, finish_reason: FinishReason = "user_stop") -> bool:
        if self.task is not None and self.task.done():
            return False
        if self.stop_reason is None:
            self.stop_reason = finish_reason
            self.session.request_stop(reason)
        return True

    async def wait(self) -> TurnResult:
        assert self.task is not None
        try:
            await asyncio.shield(self.task)
        except asyncio.CancelledError:
            self.request_stop("SDK caller canceled execution")
            await await_cleanup(self.task)
            raise
        return self.outcome()

    def outcome(self) -> TurnResult:
        if self.failure is not None:
            raise self.failure
        assert self.result is not None
        return self.result

    async def _drive(self) -> None:
        started = time.monotonic()
        timer = None
        cause: Exception | None = None
        status: TurnStatus | None = None
        reason: FinishReason | None = None
        runtime = self.session.runtime
        try:
            if self.timeout is not None:
                timer = asyncio.get_running_loop().call_later(
                    self.timeout,
                    lambda: self.request_stop("SDK execution timed out", finish_reason="timeout"),
                )
            if self.stop_reason is None:
                await self.factory()
        except StepLimitExceeded:
            status, reason = "paused", "step_limit"
        except Exception as exc:
            cause = exc
            status = "error"
            reason = (
                "interaction_error"
                if isinstance(exc, AustereExecutionError) and exc.code == "interaction_error"
                else "execution_error"
            )
        finally:
            if timer is not None:
                timer.cancel()
            try:
                if cause is None and self.decision_reason() is not None:
                    status, reason = "stopped", self.decision_reason()
                if self.external_error is not None:
                    cause = self.external_error
                if self.stop_reason is not None:
                    reason = self.stop_reason
                    status = "error" if reason in {"event_buffer_overflow", "execution_error"} else "stopped"
                self.result = result_from_run(
                    runtime.run,
                    cursor=self.cursor,
                    turn_id=self.id,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    can_resume=runtime.can_resume(),
                    status=status,
                    finish_reason=reason,
                    error=SDKError(reason or "execution_error", str(cause)) if cause else None,
                    # The session drained its inbox before the factory returned.
                    returned_steers=self.session.take_returned_steers(),
                )
                if self.result.status == "error":
                    error = self.result.error or SDKError(self.result.finish_reason, self.result.finish_reason)
                    self.result = replace(self.result, error=error)
                    self.failure = AustereExecutionError(
                        error.message,
                        run_id=runtime.run.id,
                        turn_id=self.id,
                        code=error.code,
                        partial_result=self.result,
                    )
                    self.failure.__cause__ = cause
            finally:
                self.on_done()
