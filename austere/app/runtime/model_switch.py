"""Prepare model-only replacements without disturbing the running tool surface."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from austere.app.model_selection import ResolvedModelChoice
from austere.app.runtime.assembly import close_llm_client, llm_config_for_create
from austere.core.context.compaction import validate_compaction_budget
from austere.core.llm.factory import LLMFactory
from austere.core.llm.messages import ImageBlock
from austere.core.llm.router import SingleModelRouter

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2


class ModelSwitchRejected(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class PreparedModel:
    llm: object
    router: SingleModelRouter
    token_budget: int
    vision_unknown: bool


async def prepare_model(rt: AgentRuntimeV2, resolved: ResolvedModelChoice) -> PreparedModel:
    llm = LLMFactory.create_llm(**llm_config_for_create(rt, resolved.config))
    try:
        caps = getattr(llm, "capabilities", None)
        if resolved.option != "default" and getattr(caps, "reasoning", None) is False:
            raise ModelSwitchRejected("reasoning_unavailable")
        vision = getattr(caps, "vision", None)
        if vision is False:
            builder, _ = rt.build_context_builders()
            window = await builder.build(rt.history, node_id="llm", run_id=rt.run.id)
            if any(
                message.role == "user" and any(isinstance(block, ImageBlock) for block in message.content)
                for message in window.llm_messages
            ):
                raise ModelSwitchRejected("images")
        budget = resolved.token_budget
        context_window = getattr(caps, "context_window", None)
        if context_window is not None and int(context_window) > 0:
            budget = min(budget, int(context_window))
        try:
            validate_compaction_budget(budget)
        except ValueError as exc:
            raise ModelSwitchRejected("context_budget") from exc
        return PreparedModel(llm, SingleModelRouter(llm), budget, vision is None)
    except BaseException:
        if not await close_llm_client(llm):
            rt._retired_llms.append(llm)
        raise


def commit_model(rt: AgentRuntimeV2, resolved: ResolvedModelChoice, prepared: PreparedModel) -> object:
    """Commit without yielding; the session owns the exclusivity and UI state."""
    old_llm = rt._llm if rt._llm is not prepared.llm else None
    if old_llm is not None:
        rt._retired_llms.append(old_llm)
    rt.llm_config = resolved.config
    rt.model_provider_alias = resolved.choice.provider
    rt._llm = prepared.llm
    rt.model_router = prepared.router
    rt.token_budget = prepared.token_budget
    rt.compact_threshold = resolved.compact_threshold
    rt.max_auto_steps = resolved.max_steps
    rt.retry_delays = resolved.retry_delays
    rt.discard_unknown_reasoning = True
    return old_llm
