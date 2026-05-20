from __future__ import annotations

import time
from enum import Enum
from typing import Any
from dataclasses import dataclass, field



class EventKind(str, Enum):
    
    # streaming deltas
    THINKING_DELTA = "thinking_delta"
    TEXT_DELTA = "text_delta"
    
    # Tool lifecycle
    TOOL_CALL_STARTED = "tool_call_started"
    TOOL_CALL_COMPLETED = "tool_call_completed"
    TOOL_DENIED = "tool_denied"
    APPROVAL_REQUIRED = "approval_required"
    TOOL_RESULT = "tool_result"
    
    # Node lifecycle
    NODE_STARTED = "node_started"
    NODE_COMPLETED = "node_completed"
    NODE_FAILED = "node_failed"
    
    # Graph level
    PHASE_TRANSITION = "phase_transition"
    RUN_COMPLETED = "run_completed"
    
    # Non-streaming fallback
    CONTENT = "content"
    
@dataclass
class Event:
    run_id: str
    step_id: str
    node_id: str
    kind: EventKind
    payload: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)
    
    
