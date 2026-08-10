from __future__ import annotations

from austere.core.runtime.event import Event, EventKind


def _event(kind: EventKind, *, node_id: str = "llm", **payload) -> Event:
    return Event(run_id="run-1", step_id="step-1", node_id=node_id, kind=kind, payload=payload)


def _bullet_triplet(console):
    for seg in console._record_buffer:
        if seg.text.strip() == "●" and seg.style is not None and seg.style.color is not None:
            return seg.style.color.triplet
    return None
