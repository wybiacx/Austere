from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from austere.api.errors import AustereConfigurationError, AustereExecutionError
from austere.api.results import result_from_run
from austere.api.types import AskResult
from austere.app.attachments import AttachmentInput
from austere.app.factory import (
    ApprovalSetting,
    HeadlessRuntimeConfig,
    RunStoreSetting,
    ToolMode,
    build_headless_runtime,
)
from austere.app.interactions import DENY_USER_INTERACTION_PORT
from austere.app.runners import run_react_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.tools.providers import ToolSelection


async def ask(
    prompt: str,
    *,
    attachments: Sequence[AttachmentInput] | None = None,
    workspace: str | Path | Sequence[str | Path] | None = None,
    provider: str | None = None,
    model: str | None = None,
    system_prompt: str | None = None,
    tool_mode: ToolMode = "host",
    approval: ApprovalSetting = "manual",
    max_steps: int | None = None,
    token_budget: int | None = None,
    compact_threshold: float | None = None,
    retry_delays: Sequence[float] | None = None,
    minimal_env: bool = False,
    env_allow: Sequence[str] | None = None,
    sandbox_writable: Sequence[str] | None = None,
    mcp_config: str | Path | None = None,
    tool_selection: ToolSelection | None = None,
    run_store: RunStoreSetting = "sqlite",
    run_store_path: str | Path | None = None,
    memory_enabled: bool = True,
    autosave: bool = True,
    env_file: str | Path | None = None,
    llm_options: dict[str, Any] | None = None,
    read_settings: bool = True,
    settings_file: str | Path | None = None,
) -> AskResult:
    async with Client(
        workspace=workspace,
        provider=provider,
        model=model,
        system_prompt=system_prompt,
        tool_mode=tool_mode,
        approval=approval,
        max_steps=max_steps,
        token_budget=token_budget,
        compact_threshold=compact_threshold,
        retry_delays=retry_delays,
        minimal_env=minimal_env,
        env_allow=env_allow,
        sandbox_writable=sandbox_writable,
        mcp_config=mcp_config,
        tool_selection=tool_selection,
        run_store=run_store,
        run_store_path=run_store_path,
        memory_enabled=memory_enabled,
        autosave=autosave,
        env_file=env_file,
        llm_options=llm_options,
        read_settings=read_settings,
        settings_file=settings_file,
    ) as client:
        return await client.ask(prompt, attachments=attachments)


class Client:
    def __init__(
        self,
        *,
        workspace: str | Path | Sequence[str | Path] | None = None,
        provider: str | None = None,
        model: str | None = None,
        system_prompt: str | None = None,
        tool_mode: ToolMode = "host",
        approval: ApprovalSetting = "manual",
        max_steps: int | None = None,
        token_budget: int | None = None,
        compact_threshold: float | None = None,
        retry_delays: Sequence[float] | None = None,
        minimal_env: bool = False,
        env_allow: Sequence[str] | None = None,
        sandbox_writable: Sequence[str] | None = None,
        mcp_config: str | Path | None = None,
        tool_selection: ToolSelection | None = None,
        run_store: RunStoreSetting = "sqlite",
        run_store_path: str | Path | None = None,
        memory_enabled: bool = True,
        autosave: bool = True,
        env_file: str | Path | None = None,
        llm_options: dict[str, Any] | None = None,
        read_settings: bool = True,
        settings_file: str | Path | None = None,
    ) -> None:
        self._config = HeadlessRuntimeConfig(
            workspace=workspace,
            provider=provider,
            model=model,
            system_prompt=system_prompt,
            tool_mode=tool_mode,
            approval=approval,
            max_steps=max_steps,
            token_budget=token_budget,
            compact_threshold=compact_threshold,
            retry_delays=retry_delays,
            minimal_env=minimal_env,
            env_allow=env_allow,
            sandbox_writable=sandbox_writable,
            mcp_config=mcp_config,
            tool_selection=tool_selection,
            run_store=run_store,
            run_store_path=run_store_path,
            memory_enabled=memory_enabled,
            autosave=autosave,
            env_file=env_file,
            llm_options=llm_options,
            read_settings=read_settings,
            settings_file=settings_file,
        )
        self._runtime: AgentRuntimeV2 | None = None
        self._closed = False

    @property
    def run_id(self) -> str | None:
        return self._runtime.run.id if self._runtime is not None else None

    async def __aenter__(self) -> Client:
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def start(self) -> None:
        if self._runtime is not None:
            return
        try:
            runtime = build_headless_runtime(self._config)
        except (RuntimeError, ValueError, OSError) as exc:
            raise AustereConfigurationError(str(exc)) from exc
        try:
            await runtime.start(approval_callback=DENY_USER_INTERACTION_PORT.request_tool_approval)
        except (RuntimeError, ValueError, OSError) as exc:
            await self._safely_close_runtime(runtime)
            raise AustereConfigurationError(str(exc)) from exc
        self._runtime = runtime
        self._closed = False

    @staticmethod
    async def _safely_close_runtime(runtime: AgentRuntimeV2) -> None:
        try:
            await runtime.close()
        except Exception:
            pass

    async def close(self) -> None:
        if self._runtime is None or self._closed:
            return
        try:
            await self._runtime.close()
        finally:
            self._closed = True
            self._runtime = None

    async def ask(self, prompt: str, *, attachments: Sequence[AttachmentInput] | None = None) -> AskResult:
        runtime = self._require_runtime()
        start_step = len(runtime.run.state.steps)
        try:
            run = await run_react_v2(
                runtime,
                prompt,
                interactions=DENY_USER_INTERACTION_PORT,
                attachments=attachments,
            )
        except (KeyboardInterrupt, asyncio.CancelledError):
            raise
        except Exception as exc:
            run_id = runtime.run.id
            raise AustereExecutionError(
                f"Austere SDK run {run_id} failed: {type(exc).__name__}: {exc}",
                run_id=run_id,
            ) from exc
        return result_from_run(run, start_step_index=start_step)

    def _require_runtime(self) -> AgentRuntimeV2:
        if self._runtime is None:
            raise AustereConfigurationError("Austere Client is not started; use 'async with Client(...)'.")
        return self._runtime
