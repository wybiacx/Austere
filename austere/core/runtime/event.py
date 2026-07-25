from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class EventKind(StrEnum):
    # streaming deltas
    THINKING_DELTA = "thinking_delta"
    TEXT_DELTA = "text_delta"
    LLM_RETRYING = "llm_retrying"
    LLM_STREAM_INTERRUPTED = "llm_stream_interrupted"

    # Tool lifecycle
    TOOL_CALL_STARTED = "tool_call_started"
    TOOL_CALL_COMPLETED = "tool_call_completed"
    TOOL_DENIED = "tool_denied"
    APPROVAL_REQUIRED = "approval_required"
    TOOL_RESULT = "tool_result"
    TOOL_OUTPUT_DELTA = "tool_output_delta"
    POLICY_DECIDED = "policy_decided"
    SAFETY_REVIEWED = "safety_reviewed"
    TOOL_INVOCATION_STARTED = "tool_invocation_started"
    TOOL_INVOCATION_COMPLETED = "tool_invocation_completed"
    TOOL_INVOCATION_FAILED = "tool_invocation_failed"
    TOOL_INVOCATION_UNKNOWN = "tool_invocation_unknown"

    # Node lifecycle
    NODE_STARTED = "node_started"
    NODE_COMPLETED = "node_completed"
    NODE_FAILED = "node_failed"

    # Graph level
    PHASE_TRANSITION = "phase_transition"
    RUN_PAUSED = "run_paused"
    RUN_COMPLETED = "run_completed"
    # 每个图 turn 结束时由 app 层发射一次（step_id=="", node_id==""）。
    # payload 约定: {"duration_ms": int, "outcome": "ok"|"stopped"|"canceled"|"error"}；
    # ts 用构造默认的 time.time()——回放按 ts 排序定位该标记。
    TURN_FINISHED = "turn_finished"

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
