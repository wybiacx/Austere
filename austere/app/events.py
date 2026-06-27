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
    """Receives graph-level runtime events for a single Austere session."""

    def on_event(self, event: Event) -> None: ...

    def reset_run_events(self) -> None:
        """Called before a graph turn starts."""
        ...

    def flush_run_events(self) -> None:
        """Called after a graph turn ends."""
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
