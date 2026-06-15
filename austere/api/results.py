from __future__ import annotations

import json
from collections import deque
from collections.abc import Iterator
from typing import Any

from austere.api.types import AskResult, SDKArtifact, SDKMessage, SDKToolCall, SDKUsage
from austere.core.artifacts import Artifact, ArtifactRef
from austere.core.context.memory_store import ItemKind, MemoryItem
from austere.core.llm.messages import LLMMessage, llm_message_text
from austere.core.runtime.human import is_awaiting_human
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step
from austere.core.tools.observation import ToolObservation


def _result_from_run(run: Run, *, start_step_index: int = 0) -> AskResult:
    steps = run.state.steps[start_step_index:]
    answer = _latest_answer(run, steps)
    return AskResult(
        answer=answer,
        run_id=run.id,
        status=_status(run, steps, answer),
        messages=_messages(run),
        tool_calls=_tool_calls(steps),
        artifacts=_artifacts(run),
        usage=_usage(steps),
    )


def _latest_answer(run: Run, steps: list[Step] | None = None) -> str:
    step_ids = {step.id for step in steps} if steps else None
    for item in reversed(list(run.memory.items(kind=ItemKind.MESSAGE))):
        if _is_internal(item):
            continue
        if step_ids is not None and item.metadata.get("step_id") not in step_ids:
            continue
        content = item.content
        if isinstance(content, LLMMessage):
            if content.role != "assistant" or content.tool_calls:
                continue
            text = _message_text(content)
            if text:
                return text
            continue
        if not isinstance(content, dict) or content.get("role") != "assistant":
            continue
        if content.get("tool_calls"):
            continue
        text = _message_text(content)
        if text:
            return text
    return ""


def _messages(run: Run) -> list[SDKMessage]:
    messages: list[SDKMessage] = []
    for item in run.memory.items(kind=ItemKind.MESSAGE):
        if _is_internal(item):
            continue
        content = item.content
        if isinstance(content, LLMMessage):
            role = content.role
        elif isinstance(content, dict):
            role = content.get("role")
        else:
            role = None
        if role not in {"user", "assistant"}:
            continue
        messages.append(SDKMessage(role=str(role), content=_message_text(content)))
    return messages


def _is_internal(item: MemoryItem) -> bool:
    return bool(item.metadata.get("plan_internal"))


def _message_text(message: LLMMessage | dict[str, Any]) -> str:
    if isinstance(message, LLMMessage):
        return llm_message_text(message)
    content = message.get("content")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return str(content)


def _tool_calls(steps: list[Step]) -> list[SDKToolCall]:
    observations = _observation_queues(steps)
    used_observation_ids: set[int] = set()
    calls: list[SDKToolCall] = []
    for step in steps:
        for call in step.output.tool_calls:
            observation_id, observation = _pop_observation(observations, call.id)
            if observation_id is not None:
                used_observation_ids.add(observation_id)
            calls.append(
                SDKToolCall(
                    id=call.id,
                    name=call.name,
                    arguments=_decode_arguments(call.arguments),
                    status=observation.result.status if observation else "",
                    result_text=observation.result.text if observation else "",
                    error=observation.result.error if observation else None,
                    node_id=step.node_id,
                )
            )
    for observation_id, step, observation in _iter_observations(steps):
        if observation_id in used_observation_ids:
            continue
        calls.append(
            SDKToolCall(
                id=observation.tool_call_id,
                name=observation.tool_name,
                arguments=observation.arguments,
                status=observation.result.status,
                result_text=observation.result.text,
                error=observation.result.error,
                node_id=step.node_id,
            )
        )
    return calls


def _iter_observations(steps: list[Step]) -> Iterator[tuple[int, Step, ToolObservation]]:
    observation_id = 0
    for step in steps:
        for observation in step.output.tool_observations:
            yield observation_id, step, observation
            observation_id += 1


def _observation_queues(steps: list[Step]) -> dict[str, deque[tuple[int, ToolObservation]]]:
    observations: dict[str, deque[tuple[int, ToolObservation]]] = {}
    for observation_id, _step, observation in _iter_observations(steps):
        observations.setdefault(observation.tool_call_id, deque()).append((observation_id, observation))
    return observations


def _pop_observation(
    observations: dict[str, deque[tuple[int, ToolObservation]]],
    tool_call_id: str,
) -> tuple[int | None, ToolObservation | None]:
    queue = observations.get(tool_call_id)
    if not queue:
        return None, None
    return queue.popleft()


def _decode_arguments(arguments: str) -> dict[str, Any]:
    try:
        decoded = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return {"_raw": arguments}
    return decoded if isinstance(decoded, dict) else {"value": decoded}


def _artifacts(run: Run) -> list[SDKArtifact]:
    return [_artifact_to_sdk(artifact) for artifact in run.artifacts.list()]


def _artifact_to_sdk(artifact: Artifact | ArtifactRef) -> SDKArtifact:
    ref = artifact.to_ref() if isinstance(artifact, Artifact) else artifact
    return SDKArtifact(
        id=ref.id,
        name=ref.name,
        kind=ref.kind,
        mime_type=ref.mime_type,
        uri=ref.uri,
        metadata=dict(ref.metadata),
    )


def _usage(steps: list[Step]) -> SDKUsage:
    return SDKUsage(
        prompt_tokens=sum(step.usage.prompt_tokens for step in steps),
        completion_tokens=sum(step.usage.completion_tokens for step in steps),
        total_tokens=sum(step.usage.total_tokens for step in steps),
    )


def _status(run: Run, steps: list[Step], answer: str) -> str:
    if any(step.output.error for step in steps):
        return "error"
    if run.state.data.get(InterruptStateKey.USER_STOP_REQUESTED.value):
        return "stopped"
    tool_calls = _tool_calls(steps)
    if any(call.status == "denied" for call in tool_calls) and not answer:
        return "stopped"
    if run.state.done:
        return "completed"
    if is_awaiting_human(run.state) and answer:
        return "completed"
    return "paused"
