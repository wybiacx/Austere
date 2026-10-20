from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import mcp.client.stdio as stdio
import pytest
import pytest_asyncio

import austere
import austere.core.tools.providers.mcp as mcp_provider_module
from austere.app.factory import build_headless_runtime
from austere.app.runtime import tooling as assembly
from austere.core.llm import LLMFactory, StreamChunk
from austere.core.tools.providers.mcp import MCPToolProvider


@pytest_asyncio.fixture
async def mcp_environment(monkeypatch, tmp_path):
    # `entered` / `exited` record the tasks that enter and exit each stdio
    # transport. AnyIO cancel scopes require them to match; the provider runs
    # each server's transport in its own connection task.
    processes = []
    entered = []
    exited = []
    create_process = stdio._create_platform_compatible_process
    open_stdio = mcp_provider_module.stdio_client

    async def observe_process(**kwargs):
        process = await create_process(**kwargs)
        processes.append(process)
        return process

    @asynccontextmanager
    async def observe_stdio(*args, **kwargs):
        entered.append(asyncio.current_task())
        try:
            async with open_stdio(*args, **kwargs) as streams:
                yield streams
        finally:
            exited.append(asyncio.current_task())

    monkeypatch.setattr(stdio, "_create_platform_compatible_process", observe_process)
    monkeypatch.setattr(mcp_provider_module, "stdio_client", observe_stdio)
    path = tmp_path / "mcp.json"
    path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "lifecycle",
                        "transport": "stdio",
                        "command": sys.executable,
                        "default_risk": "safe",
                        "args": ["-u", str(Path(__file__).parents[1] / "helpers" / "mcp_stdio_server.py")],
                    }
                ]
            }
        )
    )
    config = austere.ClientConfig(
        provider="deepseek",
        workspace=tmp_path,
        mcp_config=path,
        run_store="memory",
        memory_enabled=False,
        read_settings=False,
    )
    try:
        yield config, processes, entered, exited
    finally:
        for process in processes:
            if process.returncode is None:
                process.kill()
                await asyncio.wait_for(process.wait(), 5)


class EchoLLM:
    def __init__(self, use_tool=True):
        self.use_tool = use_tool
        self.calls = 0

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.use_tool and self.calls == 1:
            assert any(tool.name == "sdk_echo" for tool in tools)
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=0,
                tool_id="echo-call",
                tool_name="sdk_echo",
                tool_args='{"value":"hello"}',
            )
        else:
            yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(delta_type="done")


@pytest.mark.asyncio
@pytest.mark.parametrize("one_shot", [False, True])
@pytest.mark.parametrize("use_tool", [False, True])
async def test_real_stdio_mcp_lifecycle(monkeypatch, mcp_environment, one_shot, use_tool):
    config, processes, entered, exited = mcp_environment
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: EchoLLM(use_tool)))

    async def scenario():
        if one_shot:
            return await austere.ask("hello", config=config)
        async with austere.Client(config) as client:
            return await client.ask("hello")

    # Isolate the caller task so a broken MCP cancel scope cannot corrupt the
    # pytest task's scope stack while exercising the pre-fix failure.
    result = await asyncio.wait_for(scenario(), 20)
    assert result.answer == "done"
    if use_tool:
        assert result.tool_calls[0].name == "sdk_echo"
        assert result.tool_calls[0].status == "ok"
        assert result.tool_calls[0].result_text == "mcp:hello"
    assert len(processes) == len(entered) == len(exited) == 1
    assert entered[0] is exited[0]
    assert entered[0].get_name() == "mcp-server:lifecycle"
    assert processes[0].returncode is not None


@pytest.mark.asyncio
async def test_cross_task_start_and_non_lifo_clients(monkeypatch, mcp_environment):
    config, processes, entered, exited = mcp_environment
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: EchoLLM()))
    first, second = austere.Client(config), austere.Client(config)
    try:
        await asyncio.wait_for(asyncio.gather(first.start(), second.start()), 20)
        results = await asyncio.wait_for(asyncio.gather(first.ask("one"), second.ask("two")), 20)
        assert all(result.answer == "done" for result in results)
        await asyncio.wait_for(asyncio.create_task(first.close()), 10)
        assert sum(p.returncode is not None for p in processes) == 1
        assert (await second.ask("still open")).answer == "done"
        await asyncio.wait_for(asyncio.gather(second.close(), second.close()), 10)
        await first.close()
        assert len(entered) == len(exited) == 2
        assert set(entered) == set(exited)
        assert all(p.returncode is not None for p in processes)
        with pytest.raises(austere.AustereStateError):
            await first.start()
    finally:
        await asyncio.gather(first.close(), second.close(), return_exceptions=True)


@pytest.mark.asyncio
async def test_close_cancellation_waits_for_real_mcp_cleanup(monkeypatch, mcp_environment):
    config, processes, entered, exited = mcp_environment
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: EchoLLM(False)))
    cleanup_entered, release = asyncio.Event(), asyncio.Event()
    original_close = MCPToolProvider.close

    async def gated_close(provider):
        cleanup_entered.set()
        await release.wait()
        await original_close(provider)

    monkeypatch.setattr(MCPToolProvider, "close", gated_close)
    client = austere.Client(config)
    await client.start()
    closer = asyncio.create_task(client.close())
    joiner = None
    try:
        await asyncio.wait_for(cleanup_entered.wait(), 10)
        closer.cancel()
        # Give the cancellation handler a scheduling turn before repeating it.
        delivered = asyncio.Event()
        asyncio.get_running_loop().call_soon(delivered.set)
        await delivered.wait()
        closer.cancel()
        joiner = asyncio.create_task(client.close())
        assert processes[0].returncode is None
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(closer, 10)
        await asyncio.wait_for(joiner, 10)
        assert len(exited) == 1
        assert entered[0] is exited[0]
        assert processes[0].returncode is not None
    finally:
        release.set()
        await asyncio.gather(closer, *([joiner] if joiner else []), return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("server_count", [1, 2])
async def test_canceled_mcp_startup_closes_in_owner_and_can_retry(monkeypatch, mcp_environment, server_count):
    config, processes, entered, exited = mcp_environment
    path = Path(config.mcp_config)
    original_config = json.loads(path.read_text())
    if server_count == 2:
        data = {"servers": [*original_config["servers"], {**original_config["servers"][0], "name": "second"}]}
        path.write_text(json.dumps(data))
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: EchoLLM(False)))
    discovering, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_discover = MCPToolProvider._discover_tools
    original_close = MCPToolProvider.close

    async def blocked_discover(provider, server_config, session):
        if server_count == 2 and server_config.name == "lifecycle":
            await original_discover(provider, server_config, session)
            return
        discovering.set()
        await asyncio.Event().wait()

    async def gated_close(provider):
        cleaning.set()
        await release.wait()
        await original_close(provider)

    monkeypatch.setattr(MCPToolProvider, "_discover_tools", blocked_discover)
    monkeypatch.setattr(MCPToolProvider, "close", gated_close)
    client = austere.Client(config)
    starter = asyncio.create_task(client.start())
    try:
        await asyncio.wait_for(discovering.wait(), 10)
        with pytest.raises(austere.AustereStateError):
            await client.start()
        with pytest.raises(austere.AustereStateError):
            await client.close()
        starter.cancel()
        await asyncio.wait_for(cleaning.wait(), 10)
        starter.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(starter, 10)
        assert client.run_id is None
        assert len(processes) == server_count
        assert all(p.returncode is not None for p in processes)
        assert len(exited) == server_count
        assert set(entered) == set(exited)
        path.write_text(json.dumps(original_config))
        monkeypatch.setattr(MCPToolProvider, "_discover_tools", original_discover)
        await asyncio.wait_for(client.start(), 10)
        assert (await client.ask("retry startup")).answer == "done"
        await asyncio.wait_for(client.close(), 10)
        assert len(processes) == server_count + 1
        assert len(exited) == server_count + 1
        assert all(p.returncode is not None for p in processes)
        assert entered[-1] is exited[-1]
    finally:
        release.set()
        if not starter.done():
            starter.cancel()
        await asyncio.gather(starter, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_failure", [False, True])
async def test_second_server_failure_closes_both_real_processes(monkeypatch, mcp_environment, cleanup_failure):
    config, processes, entered, exited = mcp_environment
    if cleanup_failure:
        original_close = MCPToolProvider.close

        async def failing_close(provider):
            await original_close(provider)
            raise RuntimeError("secondary cleanup failure")

        monkeypatch.setattr(MCPToolProvider, "close", failing_close)
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: EchoLLM(False)))
    path = Path(config.mcp_config)
    data = json.loads(path.read_text())
    data["servers"].append({**data["servers"][0], "name": "duplicate"})
    path.write_text(json.dumps(data))
    client = austere.Client(config)
    with pytest.raises(austere.AustereConfigurationError, match="Duplicate MCP tool name"):
        await asyncio.wait_for(client.start(), 15)
    assert client.run_id is None
    assert len(processes) == len(exited) == 2
    assert set(entered) == set(exited)
    assert all(p.returncode is not None for p in processes)
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_failure", [False, True])
async def test_cross_provider_duplicate_closes_real_process_in_owner(monkeypatch, mcp_environment, cleanup_failure):
    config, processes, entered, exited = mcp_environment
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: EchoLLM(False)))
    path = Path(config.mcp_config)
    original_config = path.read_text()
    duplicate_server = path.with_name("duplicate_server.py")
    duplicate_server.write_text(
        "from mcp.server import MCPServer\n"
        "server = MCPServer('cross-provider-test')\n"
        "@server.tool()\n"
        "def read_file(path: str) -> str:\n"
        "    return path\n"
        "server.run(transport='stdio')\n"
    )
    data = json.loads(original_config)
    data["servers"][0]["args"] = ["-u", str(duplicate_server)]
    path.write_text(json.dumps(data))
    providers = []
    build_provider = assembly.build_mcp_provider
    close_provider = MCPToolProvider.close

    async def observe_provider(configs, stderr_log=None):
        provider = await build_provider(configs, stderr_log=stderr_log)
        providers.append(provider)
        return provider

    async def failing_close(provider):
        await close_provider(provider)
        raise RuntimeError("secondary cleanup failure")

    monkeypatch.setattr(assembly, "build_mcp_provider", observe_provider)
    if cleanup_failure:
        monkeypatch.setattr(MCPToolProvider, "close", failing_close)

    async def scenario():
        runtime = build_headless_runtime(config.to_runtime_config())
        try:
            with pytest.raises(RuntimeError, match="Duplicate tool name 'read_file'"):
                await runtime.start(approval_callback=None)
            await runtime.close()
            assert runtime.provider is None
            assert not providers[0].connected
            assert processes[0].returncode is not None
            assert entered == exited
        finally:
            # Keep even a pre-fix test failure from leaking scopes/processes.
            # MCP cleanup must run in the same task that opened its scopes.
            for provider in reversed(providers):
                await close_provider(provider)

    await asyncio.wait_for(scenario(), 20)
    monkeypatch.setattr(MCPToolProvider, "close", close_provider)
    path.write_text(original_config)
    async with austere.Client(config) as client:
        assert (await client.ask("retry after failed startup")).answer == "done"
    assert all(process.returncode is not None for process in processes)
    assert entered == exited


class ToolThenAnswerLLM:
    """Each turn: call the tool named by the user message, then answer."""

    def __init__(self):
        self.calls = 0

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.calls % 2:
            tool = "slow" if self.calls == 1 else "echo"
            args = '{"seconds": 3}' if tool == "slow" else '{"value": "after"}'
            yield StreamChunk(
                delta_type="tool_call", tool_index=0, tool_id=f"call-{self.calls}", tool_name=tool, tool_args=args
            )
        else:
            yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(delta_type="done")


@pytest.mark.asyncio
async def test_slow_http_mcp_tool_fails_alone_and_the_session_continues(monkeypatch, tmp_path):
    from tests.helpers.mcp_http_server import running_http_server

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: ToolThenAnswerLLM()))
    async with running_http_server() as server:
        path = tmp_path / "mcp.json"
        path.write_text(
            json.dumps(
                {
                    "servers": [
                        {
                            "name": "http",
                            "transport": "streamable-http",
                            "url": server.url,
                            "default_risk": "safe",
                            "timeout": {"read": 1},
                        }
                    ]
                }
            )
        )
        config = austere.ClientConfig(
            provider="deepseek",
            workspace=tmp_path,
            mcp_config=path,
            run_store="memory",
            memory_enabled=False,
            read_settings=False,
        )
        client = austere.Client(config)
        try:
            await asyncio.wait_for(client.start(), 15)
            first = await asyncio.wait_for(client.ask("slow"), 15)
            assert (first.status, first.finish_reason) == ("completed", "final_answer")
            assert first.tool_calls[0].name == "slow"
            assert first.tool_calls[0].status == "error"
            assert "was lost during 'slow'" in first.tool_calls[0].result_text
            assert "may have started on the server" in first.tool_calls[0].result_text

            second = await asyncio.wait_for(client.ask("echo"), 15)
            assert second.finish_reason == "final_answer"
            assert (second.tool_calls[0].status, second.tool_calls[0].result_text) == ("ok", "mcp:after")
        finally:
            await asyncio.wait_for(client.close(), 15)


@pytest.mark.asyncio
async def test_real_mcp_close_stops_active_turn(monkeypatch, mcp_environment):
    from tests.helpers.sdk_api import BlockingLLM

    config, processes, entered, exited = mcp_environment
    llm = BlockingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    client = austere.Client(config)
    await client.start()
    turn = asyncio.create_task(client.ask("wait"))
    try:
        await asyncio.wait_for(llm.entered.wait(), 10)
        await asyncio.wait_for(client.close(), 10)
        assert (await turn).finish_reason == "client_closed"
        assert llm.exited.is_set()
        assert entered[0] is exited[0]
        assert processes[0].returncode is not None
    finally:
        await client.close()
        await asyncio.gather(turn, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancel_as_startup_becomes_ready_closes_without_canceling_owner(monkeypatch, mcp_environment):
    import austere.api.client as client_module

    config, processes, entered, exited = mcp_environment
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: EchoLLM(False)))
    original_session = client_module.AgentSession
    cancel_once = True

    def cancel_at_ready(*args, **kwargs):
        nonlocal cancel_once
        session = original_session(*args, **kwargs)
        if cancel_once:
            cancel_once = False
            asyncio.get_running_loop().call_soon(starter.cancel)
        return session

    monkeypatch.setattr(client_module, "AgentSession", cancel_at_ready)
    client = austere.Client(config)
    starter = asyncio.create_task(client.start())
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(starter, 15)
        assert client.run_id is None
        assert processes[0].returncode is not None
        assert entered[0] is exited[0]
        await asyncio.wait_for(client.start(), 10)
        await asyncio.wait_for(client.close(), 10)
        assert len(processes) == len(exited) == 2
        assert entered[-1] is exited[-1]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_genuine_mcp_close_error_is_observed_without_repeated_release(monkeypatch, mcp_environment):
    config, processes, entered, exited = mcp_environment
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: EchoLLM(False)))
    original_close = MCPToolProvider.close

    async def failing_close(provider):
        await original_close(provider)
        raise RuntimeError("test release failure")

    monkeypatch.setattr(MCPToolProvider, "close", failing_close)
    client = austere.Client(config)
    await asyncio.wait_for(client.start(), 10)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="test release failure"):
            await asyncio.wait_for(client.close(), 10)
    assert len(exited) == 1
    assert entered[0] is exited[0]
    assert processes[0].returncode is not None
