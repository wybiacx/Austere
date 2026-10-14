from __future__ import annotations

from austere.app.model_selection import ModelSelection
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.app.settings_file import ModelEntry, ProviderEntry, SafetyReviewEntry, Settings
from austere.core.instructions import InstructionBundle
from austere.core.llm import LLMFactory, SingleModelRouter, StreamChunk
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.persistence import InMemoryRunStore
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


class FakeLLM:
    def __init__(self, **config):
        self.config = config
        self.model_name = config["model_name"]
        self.capabilities = ModelCapabilities(reasoning=True, vision=True, context_window=200000).merge(
            config.get("capabilities")
        )
        self.closed = 0
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        self.calls.append(messages)
        yield StreamChunk(delta_type="text", text="<summary>retained conversation</summary>")
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 100, "completion_tokens": 10})

    async def close(self):
        self.closed += 1


def _session(tmp_path, monkeypatch, *, fixed_reviewer=False, small_window=64000, small_budget=200000):
    settings = Settings(
        providers={
            "test": ProviderEntry(
                alias="test",
                type="chat_completions",
                api_key="test-only",
                base_url="https://example.invalid/v1",
                models={
                    "large": ModelEntry(
                        alias="large",
                        model_name="large",
                        token_budget=200000,
                        params={"reasoning_effort": "medium"},
                        reasoning_options={"high": {"reasoning_effort": "high"}},
                    ),
                    "small": ModelEntry(
                        alias="small",
                        model_name="small",
                        token_budget=small_budget,
                        capabilities={"context_window": small_window, "vision": False},
                        retry_delays=(0.01,),
                    ),
                },
            )
        },
        safety_review=SafetyReviewEntry("test", "large") if fixed_reviewer else None,
    )
    selection = ModelSelection(settings=settings, provider="test", model="large")
    initial = selection.resolve(selection.current)
    runtime = AgentRuntimeV2(
        llm_config=initial.config,
        model_provider_alias="test",
        token_budget=initial.token_budget,
        instructions=InstructionBundle(),
        memory_enabled=False,
        skills_enabled=False,
        run_store=InMemoryRunStore(),
        run_store_path=tmp_path,
    )
    runtime.models.llm = FakeLLM(**initial.config)
    runtime.models.router = SingleModelRouter(runtime.models.llm)
    runtime.tooling.provider = LocalToolProvider()
    runtime.tooling.executor = ToolExecutor(runtime.provider, policy=runtime.policy)
    created = []

    def create(**config):
        llm = FakeLLM(**config)
        created.append(llm)
        return llm

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(create))
    session = AgentSession(runtime, model="large", reasoning="medium", model_selection=selection)
    return session, created
