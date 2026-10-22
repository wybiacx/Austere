"""Model clients and the session-switchable model settings of one runtime.

ModelService owns the live LLM client, clients retired by a switch that
could not be closed yet, the router handed to the graph, the command safety
reviewer, and the model settings a session can switch (the construction
options only carry their initial values).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from austere.app.model_selection import ResolvedModelChoice, model_source_id
from austere.app.runtime.options import RuntimeOptions
from austere.app.runtime.state import RunSlot
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.builders.base import ContextBuilder
from austere.core.context.compaction import validate_compaction_budget
from austere.core.llm import LLMFactory, ModelRouter, SingleModelRouter
from austere.core.llm.messages import ImageBlock
from austere.core.tools.flow.execution_context import get_tool_execution_context
from austere.core.tools.flow.safety_review import (
    DEFAULT_SAFETY_REVIEW_TIMEOUT_SECONDS,
    CommandSafetyReviewer,
)

ContextBuildersFactory = Callable[[], tuple[ContextBuilder, AdaptiveHistoryBuilder]]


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


async def close_llm_client(llm: object) -> bool:
    close_client = getattr(llm, "close", None)
    if close_client is None:
        return True
    try:
        result = close_client()
        if inspect.isawaitable(result):
            await result
    except Exception:
        # SDK exception text can contain connection/authentication data.
        return False
    return True


class ModelService:
    def __init__(self, options: RuntimeOptions, slot: RunSlot) -> None:
        self._options = options
        self._slot = slot
        self.llm_config: dict = options.llm_config
        self.model_provider_alias: str = options.model_provider_alias
        self.token_budget: int = options.token_budget
        self.compact_threshold: float = options.compact_threshold
        self.max_auto_steps: int | None = options.max_auto_steps
        self.retry_delays: tuple[float, ...] | None = options.retry_delays
        # Set once a session switches models: history may then carry reasoning
        # blocks the new provider cannot interpret.
        self.discard_unknown_reasoning = False
        self.llm: object = None
        self.router: ModelRouter | None = None
        self.retired: list[object] = []
        self.safety_reviewer: CommandSafetyReviewer | None = None

    # --- client construction ---

    def config_for_create(self, llm_config: dict | None = None) -> dict:
        config = dict(self.llm_config if llm_config is None else llm_config)
        slot = self._slot
        if config.get("provider") == "openrouter" and config.get("openrouter_session"):
            config["current_run_id"] = lambda: slot.run.id
        if config.get("provider") == "openai_responses":
            config["current_run_id"] = lambda: slot.run.id
        return config

    def create_client(self) -> object:
        return LLMFactory.create_llm(**self.config_for_create())

    async def start_client(self) -> None:
        self.llm = self.create_client()
        try:
            self.apply_context_window()
        except ValueError:
            if not await close_llm_client(self.llm):
                self.retired.append(self.llm)
            self.llm = None
            raise
        self.router = SingleModelRouter(self.llm)

    def apply_context_window(self) -> None:
        capabilities = getattr(self.llm, "capabilities", None)
        context_window = getattr(capabilities, "context_window", None)
        try:
            limit = int(context_window)
        except (TypeError, ValueError):
            limit = 0
        budget = min(self.token_budget, limit) if limit > 0 else self.token_budget
        validate_compaction_budget(budget)
        self.token_budget = budget

    def create_web_reader_llm(self) -> object:
        source = self._options.web_fetch_llm_config
        resolved = source() if callable(source) else source
        config = deepcopy(self.llm_config if resolved is None else resolved)
        context = get_tool_execution_context()
        run_id = context.run_id if context is not None else self._slot.run.id
        if config.get("provider") == "openai_responses" or config.get("openrouter_session"):
            config["current_run_id"] = lambda: f"{run_id}:web"
        return LLMFactory.create_llm(**config)

    def build_safety_reviewer(
        self,
        workspace_roots: Sequence[Path],
        extra_writable_roots: Sequence[str] = (),
    ) -> CommandSafetyReviewer:
        # Lazy factory: config resolution AND client construction both happen
        # on the first command review, so a missing reviewer API key (or any
        # resolve error) surfaces there as `unavailable` — never as a startup
        # failure for sessions that never trigger a review. The fallback
        # builds a second client from the main llm_config instead of sharing
        # the live client, so a review can never interleave with an in-flight
        # session stream.
        options = self._options

        def _create_reviewer_llm() -> object:
            source = options.safety_review_llm_config
            config = source() if callable(source) else source
            return LLMFactory.create_llm(**dict(config or self.config_for_create()))

        return CommandSafetyReviewer(
            llm_factory=_create_reviewer_llm,
            timeout_seconds=options.safety_review_timeout or DEFAULT_SAFETY_REVIEW_TIMEOUT_SECONDS,
            # Trusted scope context for the review prompt: lets the reviewer
            # judge in-workspace vs out-of-workspace reads.
            workspace_roots=[str(path) for path in workspace_roots],
            extra_writable_roots=list(extra_writable_roots),
        )

    # --- capabilities of the live client ---

    def model_source(self) -> str:
        config = dict(self.llm_config)
        config["model_name"] = getattr(self.llm, "model_name", None) or config.get("model_name", "")
        return model_source_id(config, self.model_provider_alias)

    def vision_enabled(self) -> bool:
        # read_file's vision gate: only an explicit resolved vision=True opens
        # it. None (the chat-completions default, e.g. DeepSeek) stays closed —
        # fail-closed beats a whole-request provider rejection after the model
        # already spent a turn reading the image.
        return getattr(getattr(self.llm, "capabilities", None), "vision", None) is True

    # --- in-session switch ---

    async def prepare(self, resolved: ResolvedModelChoice, context_builders: ContextBuildersFactory) -> PreparedModel:
        """Build and vet the replacement client without touching the live one.

        `context_builders` projects the current history, so an image-bearing
        window can reject a model without vision.
        """
        llm = LLMFactory.create_llm(**self.config_for_create(resolved.config))
        try:
            caps = getattr(llm, "capabilities", None)
            if resolved.option != "default" and getattr(caps, "reasoning", None) is False:
                raise ModelSwitchRejected("reasoning_unavailable")
            vision = getattr(caps, "vision", None)
            if vision is False:
                builder, _ = context_builders()
                window = await builder.build(self._slot.history, node_id="llm", run_id=self._slot.run.id)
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
                self.retired.append(llm)
            raise

    def commit(self, resolved: ResolvedModelChoice, prepared: PreparedModel) -> object:
        """Commit without yielding; the session owns the exclusivity and UI state."""
        old_llm = self.llm if self.llm is not prepared.llm else None
        if old_llm is not None:
            self.retired.append(old_llm)
        self.llm_config = resolved.config
        self.model_provider_alias = resolved.choice.provider
        self.llm = prepared.llm
        self.router = prepared.router
        self.token_budget = prepared.token_budget
        self.compact_threshold = resolved.compact_threshold
        self.max_auto_steps = resolved.max_steps
        self.retry_delays = resolved.retry_delays
        self.discard_unknown_reasoning = True
        return old_llm

    async def close_after_switch(self, old_llm: object, *, close_reviewer: bool) -> bool:
        """Release what a committed switch replaced; True when the old client closed.

        Errors propagate: the switch is already committed, the caller only
        reports a cleanup warning.
        """
        if close_reviewer and self.safety_reviewer is not None:
            await self.safety_reviewer.close()
        closed = await close_llm_client(old_llm)
        if closed and old_llm is not None:
            self.retired.remove(old_llm)
        return closed

    # --- shutdown ---

    async def close_auxiliary(self) -> None:
        """Close the reviewer and every retired client that closes cleanly."""
        if self.safety_reviewer is not None:
            await self.safety_reviewer.close()
        for retired in tuple(self.retired):
            if await close_llm_client(retired):
                self.retired.remove(retired)

    async def close_client(self) -> None:
        llm_close = getattr(self.llm, "close", None)
        if llm_close is not None:
            result = llm_close()
            if inspect.isawaitable(result):
                await result
