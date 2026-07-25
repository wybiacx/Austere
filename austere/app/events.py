"""Platform-neutral run event sink protocol.

This module is the app-layer event boundary for UI adapters, headless callers,
and future non-terminal clients. It intentionally knows nothing about REPL
input, static screens, or status bars.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from austere.core.runtime.event import Event


@runtime_checkable
class RunEventSink(Protocol):
    """Receives graph-level runtime events for a single Austere session.

    Lifecycle: ``reset_run_events()`` → N × ``on_event()`` →
    ``flush_run_events()``。生命周期由 ``AgentSession._run_turn`` 驱动——
    runners 只接收 ``on_event`` 回调（拿不到 sink，类型上就无法驱动生命
    周期）。turn 汇总事件 ``EventKind.TURN_FINISHED``（时长/结局）在图结束
    后、``flush_run_events()`` 之前送达；正常结束（ok/stopped/canceled/
    error）的 turn 它是最后一个事件，但进程级中断（KeyboardInterrupt、非
    用户 stop 的外部取消）会跳过它。**turn 结束的可靠信号是
    ``flush_run_events()``**——事件桥不要把 TURN_FINISHED 当作关流信号。
    """

    def on_event(self, event: Event) -> None: ...

    def reset_run_events(self) -> None:
        """Called before a graph turn starts."""
        ...

    def flush_run_events(self) -> None:
        """Called after a graph turn ends, whether or not a TURN_FINISHED event was emitted."""
        ...


class NullRunEventSink:
    """No-op event sink for SDK/headless callers."""

    def on_event(self, event: Event) -> None:
        return None

    def reset_run_events(self) -> None:
        return None

    def flush_run_events(self) -> None:
        return None


NULL_RUN_EVENT_SINK = NullRunEventSink()
