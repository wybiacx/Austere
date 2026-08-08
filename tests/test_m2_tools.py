from __future__ import annotations

import asyncio
import importlib
import json
import os
import threading
from contextlib import AsyncExitStack
from types import SimpleNamespace

import httpx
import pytest

import austere.core.tools.implementations.filesystem.common as fs_common
from austere.core.agents import build_react_graph
from austere.core.artifacts import Artifact, ArtifactRef, InMemoryArtifactStore
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.node import NodeContext
from austere.core.orchestration.nodes.tool_node import ToolNode
from austere.core.persistence.plan_file import PlanFileStore
from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.resources import AustereResourceResolver, ResourceCapability, ResourceError
from austere.core.resources.memory import project_index_path_for_memory_uri_path
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import is_awaiting_human
from austere.core.runtime.interrupts import InterruptReason, InterruptStateKey
from austere.core.runtime.run import Run
from austere.core.tools import ToolApprovalResult
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import OutputPersistenceKind, ToolCategory, ToolOutputHandling
from austere.core.tools.contracts.result import (
    FilesystemEffectKind,
    PersistedToolOutput,
    ToolResult,
    ToolResultOutput,
    ToolTerminationKind,
)
from austere.core.tools.flow.execution_context import (
    defer_tool_commit,
    emit_tool_output_delta,
    tool_execution_canceled,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import (
    InMemoryToolInvocationJournal,
    ToolInvocationRecord,
    ToolInvocationStatus,
    build_invocation_id,
)
from austere.core.tools.flow.outcome import ToolAuditKind
from austere.core.tools.flow.policy import (
    ApprovalMode,
    PolicyDecision,
    PolicyRule,
    PolicySet,
    build_default_tool_policy,
    build_open_tool_policy_for_tests,
)
from austere.core.tools.implementations.builtins import ALL_BUILTIN_TOOL_NAMES, build_local_provider
from austere.core.tools.implementations.shared.calc import calculator
from austere.core.tools.implementations.shell.background import MAX_WAIT_SECONDS
from austere.core.tools.implementations.shell.bash_prefix_approval import BASH_APPROVAL_CANCEL_REASON
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_CUSTOM_OPTION_ID,
    ASK_USER_QUESTION_DONE_OPTION_ID,
    ASK_USER_QUESTION_SCHEMA,
    ASK_USER_QUESTION_TOOL,
    AskUserQuestionResult,
    ask_user_question,
    build_user_question_provider,
    normalize_ask_user_question_arguments,
    preflight_ask_user_question,
)
from austere.core.tools.providers import (
    MCPToolProvider,
    RiskLevel,
    ToolDefinition,
    load_mcp_server_configs,
)
from austere.core.tools.providers.composite import CompositeToolProvider
from austere.core.tools.providers.local import LocalToolProvider
from austere.core.tools.providers.mcp import MCPServerConfig
from tests.llm_helpers import llm_from_dict, llm_text

web_fetch_module = importlib.import_module("austere.core.tools.implementations.web.web_fetch")


@pytest.mark.asyncio
async def test_executor_streams_tool_output_delta_with_invocation_identity():
    def streaming_tool() -> str:
        emit_tool_output_delta("stdout", "one\n")
        emit_tool_output_delta("stderr", "two\n")
        return "done"

    provider = LocalToolProvider()
    provider.register("streaming_tool", "Stream output.", {"type": "object", "properties": {}}, streaming_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="streaming_tool",
        arguments={},
        run_id="run_stream",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    events = []

    outcome = await executor.execute(invocation, invocation_id="invocation_1", audit=events.append)

    deltas = [event for event in events if event.kind == ToolAuditKind.TOOL_OUTPUT_DELTA]
    assert outcome.result.text == "done"
    assert [event.payload["sequence"] for event in deltas] == [1, 2]
    assert [event.payload["stream"] for event in deltas] == ["stdout", "stderr"]
    assert [event.payload["text"] for event in deltas] == ["one\n", "two\n"]
    assert all(event.payload["name"] == "streaming_tool" for event in deltas)
    assert all(event.payload["tool_call_id"] == "call_1" for event in deltas)
    assert all(event.payload["invocation_id"] == "invocation_1" for event in deltas)


@pytest.mark.asyncio
async def test_executor_ignores_tool_output_delta_audit_failure():
    def streaming_tool() -> str:
        emit_tool_output_delta("stdout", "one\n")
        return "done"

    provider = LocalToolProvider()
    provider.register("streaming_tool", "Stream output.", {"type": "object", "properties": {}}, streaming_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="streaming_tool",
        arguments={},
        run_id="run_stream",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    events = []

    def audit(event):
        if event.kind == ToolAuditKind.TOOL_OUTPUT_DELTA:
            raise RuntimeError("callback failure")
        events.append(event)

    outcome = await executor.execute(invocation, invocation_id="invocation_1", audit=audit)

    assert outcome.result.text == "done"
    assert outcome.result.status == "ok"
    assert ToolAuditKind.TOOL_INVOCATION_COMPLETED in {event.kind for event in events}
    assert ToolAuditKind.TOOL_CALL_COMPLETED in {event.kind for event in events}


@pytest.mark.asyncio
async def test_executor_dispatches_tool_output_delta_on_event_loop_thread():
    worker_thread_ids = []

    def streaming_tool() -> str:
        worker_thread_ids.append(threading.get_ident())
        emit_tool_output_delta("stdout", "one\n")
        return "done"

    provider = LocalToolProvider()
    provider.register("streaming_tool", "Stream output.", {"type": "object", "properties": {}}, streaming_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="streaming_tool",
        arguments={},
        run_id="run_stream",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    loop_thread_id = threading.get_ident()
    delta_thread_ids = []

    def audit(event):
        if event.kind == ToolAuditKind.TOOL_OUTPUT_DELTA:
            delta_thread_ids.append(threading.get_ident())

    outcome = await executor.execute(invocation, invocation_id="invocation_1", audit=audit)

    assert outcome.result.text == "done"
    assert worker_thread_ids and worker_thread_ids[0] != loop_thread_id
    assert delta_thread_ids == [loop_thread_id]


@pytest.mark.asyncio
async def test_executor_drops_tool_output_delta_after_cancellation():
    first_emitted = threading.Event()
    release_second = threading.Event()
    worker_done = threading.Event()

    def streaming_tool() -> str:
        emit_tool_output_delta("stdout", "before\n")
        first_emitted.set()
        release_second.wait(timeout=5)
        emit_tool_output_delta("stdout", "after\n")
        worker_done.set()
        return "done"

    provider = LocalToolProvider()
    provider.register("streaming_tool", "Stream output.", {"type": "object", "properties": {}}, streaming_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="streaming_tool",
        arguments={},
        run_id="run_stream",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    events = []

    task = asyncio.create_task(executor.execute(invocation, invocation_id="invocation_1", audit=events.append))
    assert await asyncio.to_thread(first_emitted.wait, 5)
    await asyncio.sleep(0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release_second.set()
    assert await asyncio.to_thread(worker_done.wait, 5)
    await asyncio.sleep(0.05)

    deltas = [event for event in events if event.kind == ToolAuditKind.TOOL_OUTPUT_DELTA]
    assert [event.payload["text"] for event in deltas] == ["before\n"]


class ToolThenFinalLLM:
    def __init__(self, tool_name: str, args: str = '{"command": "run"}'):
        self.calls = 0
        self.tool_name = tool_name
        self.args = args
        self.messages_seen = []

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        self.messages_seen.append(messages)
        if self.calls == 1:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=self.tool_name)
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=self.args)
        else:
            yield StreamChunk(delta_type="text", text="replanned")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class RawToolCallLLM:
    def __init__(self, tool_name: str, raw_args: str):
        self.calls = 0
        self.tool_name = tool_name
        self.raw_args = raw_args

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.calls > 1:
            yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
            return
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=self.tool_name)
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=self.raw_args)
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class TwoToolThenFinalLLM:
    def __init__(self):
        self.calls = 0
        self.messages_seen = []

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        self.messages_seen.append(messages)
        if self.calls == 1:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="bash")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"command": "rm output.txt"}')
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_id="call_2")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_name="echo")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_args='{"command": "after"}')
        else:
            assert any(message.role == "tool" and "Do not delete files" in llm_text(message) for message in messages)
            assert any(message.role == "tool" and "skipped" in llm_text(message) for message in messages)
            yield StreamChunk(delta_type="text", text="replanned")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class PreflightErrorBatchLLM:
    def __init__(self):
        self.calls = 0

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.calls == 1:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="edit")
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=0,
                tool_args='{"file_path": "x.txt", "old_string": "missing", "new_string": "replacement"}',
            )
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_id="call_2")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_name="echo")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_args='{"command": "after"}')
        else:
            assert any(message.role == "tool" and "File was not changed" in llm_text(message) for message in messages)
            assert any(message.role == "tool" and llm_text(message) == "after" for message in messages)
            yield StreamChunk(delta_type="text", text="replanned")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        "bash",
        "Run a command.",
        {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        lambda command: f"ran {command}",
        risk=RiskLevel.RUNS_CODE,
    )
    provider.register(
        "echo",
        "Echo text.",
        {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        lambda command: command,
    )
    return provider


async def _run_single_tool_node(
    executor: ToolExecutor,
    *,
    run_id: str = "run-journal",
    step_id: str = "step-tools",
    tool_name: str = "echo",
    arguments: str = '{"command": "hello"}',
):
    run = Run(id=run_id, history=HistoryStore())
    run.state.pending_tool_calls = [ToolCall(id="call_1", name=tool_name, arguments=arguments)]
    node = ToolNode("tools", executor)
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(run.history, node_id="tools", run_id=run.id),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id=step_id,
        node_id="tools",
        emit=lambda _kind, _payload: None,
    )
    return await node.run(ctx)


def _journal_statuses(journal: InMemoryToolInvocationJournal, invocation_id: str) -> list[ToolInvocationStatus]:
    return [status for status, _payload in journal.events[invocation_id]]


def test_calculator_rejects_large_sequence_multiplication():
    assert "multiplication result exceeds limit" in calculator("'x' * 100001")
    assert "multiplication result exceeds limit" in calculator("[1] * 10001")
    assert calculator("'x' * 3") == "xxx"


def test_local_builtin_provider_defaults_to_empty_tool_set():
    provider = build_local_provider()

    assert provider.list() == []


def test_local_builtin_provider_registers_enabled_tools_in_stable_order():
    provider = build_local_provider(enabled_tools={"hash_text", "calculator"})

    assert [definition.name for definition in provider.list()] == ["calculator", "hash_text"]


def test_local_builtin_provider_rejects_unknown_enabled_tool():
    with pytest.raises(ValueError, match="unknown built-in tool"):
        build_local_provider(enabled_tools={"missing_tool"})


@pytest.mark.asyncio
async def test_composite_tool_provider_routes_invocations_and_closes():
    from austere.core.tools.contracts.preview import ToolPreflight

    closed: list[str] = []
    first = LocalToolProvider(provider_name="first")
    first.register(
        "one",
        "First tool.",
        {"type": "object", "properties": {}},
        lambda: "first",
        preflight=lambda: ToolPreflight(tool="one", status="ok"),
    )
    second = LocalToolProvider(provider_name="second")
    second.register(
        "two",
        "Second tool.",
        {"type": "object", "properties": {}},
        lambda: "second",
    )

    async def close_second():
        closed.append("second")

    second.close = close_second
    provider = CompositeToolProvider([first, second])

    assert [definition.name for definition in provider.list()] == ["one", "two"]
    assert await provider.invoke("one", {}) == await first.invoke("one", {})
    assert await provider.preflight("one", {}) == ToolPreflight(tool="one", status="ok")
    assert (await provider.invoke("two", {})).text == "second"
    await provider.close()
    assert closed == ["second"]


@pytest.mark.asyncio
async def test_executor_accepts_provider_without_optional_preview_or_preflight():
    class MinimalProvider:
        def list(self) -> list[ToolDefinition]:
            return [
                ToolDefinition(
                    name="minimal",
                    description="Minimal tool.",
                    schema={"type": "object", "properties": {}},
                    risk=RiskLevel.SAFE,
                    provider="minimal",
                )
            ]

        async def invoke(self, name: str, arguments: dict) -> ToolResult:
            return ToolResult(status="ok", text=f"{name}:{arguments}")

    outcome = await ToolExecutor(MinimalProvider()).execute(
        ToolInvocation(tool_name="minimal", arguments={}, run_id="run_minimal", node_id="tools")
    )

    assert outcome.result.status == "ok"
    assert outcome.result.text == "minimal:{}"


def test_composite_tool_provider_rejects_duplicate_tool_names():
    first = LocalToolProvider()
    second = LocalToolProvider()
    for provider in (first, second):
        provider.register("same", "Duplicate.", {"type": "object", "properties": {}}, lambda: "ok")

    with pytest.raises(RuntimeError, match="Duplicate tool name 'same'"):
        CompositeToolProvider([first, second])


class _FakeHTTPXStream:
    def __init__(self, response: httpx.Response):
        self.response = response

    def __enter__(self):
        return self.response

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeHTTPXClient:
    def __init__(self, handler):
        self.handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def stream(self, method, url, follow_redirects=False):
        return _FakeHTTPXStream(self.handler(method, url, follow_redirects))


def _install_fake_web_fetch_client(monkeypatch, handler):
    monkeypatch.setattr(web_fetch_module.httpx, "Client", lambda headers, timeout: _FakeHTTPXClient(handler))


def _web_response(method: str, url: str, status: int = 200, headers=None, content: bytes = b"") -> httpx.Response:
    return httpx.Response(status, headers=headers or {}, content=content, request=httpx.Request(method, url))


def _web_fetch_text(*args, **kwargs) -> str:
    result = web_fetch_module.web_fetch(*args, **kwargs)
    assert isinstance(result, ToolResult)
    return result.text


def test_web_fetch_rejects_invalid_and_private_urls():
    assert _web_fetch_text("") == "Error: url is required"
    assert _web_fetch_text("file:///tmp/x").startswith("Error: url must use http or https")
    assert "localhost URLs are not allowed" in _web_fetch_text("https://localhost/docs")
    assert "host IP address is not allowed" in _web_fetch_text("https://127.0.0.1/docs")
    for url in (
        "https://100.64.0.1/docs",
        "https://100.127.255.254/docs",
        "https://192.0.2.1/docs",
        "https://198.51.100.1/docs",
        "https://203.0.113.1/docs",
        "https://224.0.0.1/docs",
    ):
        assert "host IP address is not allowed" in _web_fetch_text(url)
    for url in (
        "https://127.1/docs",
        "https://192.168.1/docs",
        "https://0300.0250.0001.0001/docs",
        "https://0x7f.1/docs",
        "https://2130706433/docs",
    ):
        assert "non-standard IPv4-like hosts are not allowed" in _web_fetch_text(url)
    assert "single-label hosts are not allowed" in _web_fetch_text("https://printer/docs")
    assert "local network hostnames are not allowed" in _web_fetch_text("https://service.local/docs")
    assert "url must not include credentials" in _web_fetch_text("https://u:p@example.com/docs")


def test_web_fetch_allows_numeric_domain_labels(monkeypatch):
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/plain"},
            content=b"ok",
        ),
    )

    result = _web_fetch_text("https://v1.2.example.com/docs")

    assert "[Content]\nok" in result


def test_web_fetch_allows_global_ip_literal(monkeypatch):
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/plain"},
            content=b"ok",
        ),
    )

    result = _web_fetch_text("https://100.128.0.1/docs")

    assert "[Content]\nok" in result


def test_web_fetch_filters_html_noise(monkeypatch):
    html = b"""
    <html>
      <head><style>.x { display: none; }</style><script>secret()</script></head>
      <body>
        <header>Global nav</header>
        <main>
          <h1>Title</h1>
          <p>Useful paragraph.</p>
          <p><a href="https://example.com/more">More info</a></p>
          <nav>Skip this nav</nav>
          <ul><li>First item</li><li hidden>Hidden item</li></ul>
          <table><tr><th>Name</th><th>Value</th></tr><tr><td>alpha</td><td>1</td></tr></table>
          <pre><code>print("ok")</code></pre>
          <p aria-hidden="true">Hidden paragraph</p>
        </main>
        <footer>Footer links</footer>
      </body>
    </html>
    """
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/html; charset=utf-8"},
            content=html,
        ),
    )

    result = _web_fetch_text("https://example.com/article")

    assert "Status: 200" in result
    assert "Extractor: html_markdown" in result
    assert "# Title" in result
    assert "Useful paragraph." in result
    assert "[More info](https://example.com/more)" in result
    assert "First item" in result
    assert "alpha" in result
    assert 'print("ok")' in result
    assert "secret" not in result
    assert "Global nav" not in result
    assert "Skip this nav" not in result
    assert "Footer links" not in result
    assert "Hidden paragraph" not in result
    assert "Hidden item" not in result


def test_web_fetch_handles_hidden_parent_subtree(monkeypatch):
    html = b"""
    <html>
      <body>
        <div hidden>
          <button><span>Hidden menu item</span></button>
        </div>
        <section aria-hidden="true">
          <p>Hidden panel text</p>
        </section>
        <main><p>Visible repository text.</p></main>
      </body>
    </html>
    """
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/html; charset=utf-8"},
            content=html,
        ),
    )

    result = _web_fetch_text("https://example.com/hidden")

    assert "Visible repository text." in result
    assert "Hidden menu item" not in result
    assert "Hidden panel text" not in result
    assert "web fetch failed" not in result


def test_web_fetch_formats_json_and_plain_text(monkeypatch):
    def handler(method, url, follow_redirects):
        if url.endswith("/json"):
            return _web_response(
                method,
                url,
                headers={"content-type": "application/json"},
                content=b'{"b": 2, "a": 1}',
            )
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"hello\n\nworld")

    _install_fake_web_fetch_client(monkeypatch, handler)

    json_result = _web_fetch_text("https://example.com/json")
    text_result = _web_fetch_text("https://example.com/text")

    assert "Extractor: json" in json_result
    assert "[Content]\n```json" in json_result
    assert '"a": 1' in json_result
    assert '"b": 2' in json_result
    assert "Extractor: text" in text_result
    assert "[Content]\nhello\n\nworld" in text_result


def test_web_fetch_truncates_only_extracted_content(monkeypatch):
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/plain"},
            content=b"abcdefghijklmnopqrstuvwxyz",
        ),
    )

    result = _web_fetch_text("https://example.com/long", max_chars=5)

    assert "Raw-Truncated:" not in result
    assert "Raw-Bytes-Read:" not in result
    assert "Content-Truncated: true" in result
    assert result.endswith("abcde")

    untruncated = _web_fetch_text("https://example.com/long", max_chars=100)
    assert "Content-Truncated: false" in untruncated


def test_web_fetch_rejects_responses_over_internal_size_limit(monkeypatch):
    chunk = b"x" * (web_fetch_module._MAX_RESPONSE_BYTES + 1)
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/plain"},
            content=chunk,
        ),
    )

    result = _web_fetch_text("https://example.com/raw", max_chars=20_000)

    assert result == (
        f"Error: response exceeds web_fetch maximum response size ({web_fetch_module._MAX_RESPONSE_BYTES} bytes)"
    )
    assert "[Content]" not in result


def test_web_fetch_short_html_notice(monkeypatch):
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/html; charset=utf-8"},
            content=b"<html><head><title>Only title</title></head><body></body></html>",
        ),
    )

    result = _web_fetch_text("https://example.com/app")

    assert "Notice: Only a small amount of Markdown was extracted" in result


def test_web_fetch_revalidates_redirect_targets(monkeypatch):
    def handler(method, url, follow_redirects):
        return _web_response(method, url, status=302, headers={"location": "http://127.0.0.1/internal"})

    _install_fake_web_fetch_client(monkeypatch, handler)

    result = _web_fetch_text("https://example.com/redirect")

    assert "Error: host IP address is not allowed" in result


def test_web_fetch_redirect_policy_and_http_upgrade(monkeypatch):
    calls: list[str] = []

    def handler(method, url, follow_redirects):
        calls.append(url)
        if url == "https://example.com/start":
            return _web_response(method, url, status=302, headers={"location": "/final"})
        if url == "https://example.com/final":
            return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"done")
        return _web_response(method, url, status=500)

    _install_fake_web_fetch_client(monkeypatch, handler)

    result = _web_fetch_text("http://example.com/start")

    assert calls == ["https://example.com/start", "https://example.com/final"]
    assert "URL: http://example.com/start" in result
    assert "Final URL: https://example.com/final" in result
    assert "[Content]\ndone" in result


def test_web_fetch_cross_host_redirect_requires_explicit_fetch(monkeypatch):
    calls: list[str] = []

    def handler(method, url, follow_redirects):
        calls.append(url)
        return _web_response(method, url, status=302, headers={"location": "https://other.example/final"})

    _install_fake_web_fetch_client(monkeypatch, handler)

    result = _web_fetch_text("https://example.com/start")

    assert calls == ["https://example.com/start"]
    assert result.startswith("Error: cross-host redirect requires explicit fetch")
    assert "Redirect-To: https://other.example/final" in result


class _SteppingClock:
    """Fake time.monotonic advancing by a fixed step on every call."""

    def __init__(self, step: float):
        self.step = step
        self.now = -step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


class _DrippingResponse:
    """Response whose body arrives in many chunks, each under the read timeout."""

    status_code = 200
    reason_phrase = "OK"

    def __init__(self, url: str, chunks: list[bytes]):
        self.url = url
        self.headers = {"content-type": "text/plain"}
        self._chunks = chunks

    def iter_bytes(self):
        yield from self._chunks


def test_web_fetch_slow_drip_body_hits_total_deadline(monkeypatch):
    # timeout=10 -> total deadline 30s. Each monotonic() call advances 12s:
    # deadline base, redirect-loop check, then the per-chunk checks cross 30s
    # before the byte limit does — exactly the slow-drip scenario the per-read
    # httpx timeout never catches.
    monkeypatch.setattr(web_fetch_module.time, "monotonic", _SteppingClock(step=12.0))
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _DrippingResponse(url, [b"x"] * 10),
    )

    result = web_fetch_module.web_fetch("https://example.com/slow")

    assert result.status == "timeout"
    assert "total time limit" in result.text


def test_web_fetch_redirect_chain_hits_total_deadline(monkeypatch):
    monkeypatch.setattr(web_fetch_module.time, "monotonic", _SteppingClock(step=12.0))

    def handler(method, url, follow_redirects):
        return _web_response(method, url, status=302, headers={"location": "/again"})

    _install_fake_web_fetch_client(monkeypatch, handler)

    result = web_fetch_module.web_fetch("https://example.com/start")

    assert result.status == "timeout"
    assert "total time limit" in result.text


def test_web_fetch_caps_html_parse_input(monkeypatch):
    monkeypatch.setattr(web_fetch_module, "_MAX_HTML_PARSE_CHARS", 100)
    html = "<html><body><p>" + "keep " * 40 + "</p></body></html>"
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/html"},
            content=html.encode(),
        ),
    )

    result = web_fetch_module.web_fetch("https://example.com/huge")

    assert result.status == "ok"
    assert "Source HTML truncated to 100 characters before extraction." in result.text
    assert "keep" in result.text


def test_web_fetch_reports_http_network_and_binary_errors(monkeypatch):
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            status=404,
            headers={"content-type": "text/plain"},
            content=b"missing",
        ),
    )
    assert _web_fetch_text("https://example.com/missing").startswith("Error: web fetch returned HTTP 404")

    def binary_handler(method, url, follow_redirects):
        return _web_response(method, url, headers={"content-type": "application/octet-stream"}, content=b"\x00\x01")

    _install_fake_web_fetch_client(monkeypatch, binary_handler)
    assert "unsupported or binary content type" in _web_fetch_text("https://example.com/file")

    def failing_client(headers, timeout):
        request = httpx.Request("GET", "https://example.com/fail")
        raise httpx.ConnectError("boom", request=request)

    monkeypatch.setattr(web_fetch_module.httpx, "Client", failing_client)
    assert _web_fetch_text("https://example.com/fail").startswith("Error: web fetch failed: boom")


def test_web_fetch_large_error_response_preserves_http_status(monkeypatch):
    content = b"x" * (web_fetch_module._MAX_RESPONSE_BYTES + 1)
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            status=500,
            headers={"content-type": "text/plain", "content-length": str(len(content))},
            content=content,
        ),
    )

    result = _web_fetch_text("https://example.com/error")

    assert result.startswith("Error: web fetch returned HTTP 500")
    assert "response exceeds web_fetch maximum response size" not in result


def test_web_fetch_large_unfollowed_redirect_response_preserves_redirect_status(monkeypatch):
    content = b"x" * (web_fetch_module._MAX_RESPONSE_BYTES + 1)
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            status=302,
            headers={
                "content-type": "text/html",
                "content-length": str(len(content)),
                "location": "/next",
            },
            content=content,
        ),
    )

    result = _web_fetch_text("https://example.com/start", follow_redirects=False)

    assert result.startswith("Error: web fetch returned HTTP 302")
    assert "Redirect-To: see response Location header" in result
    assert "response exceeds web_fetch maximum response size" not in result


def test_first_party_provider_exposes_safe_filesystem_and_execution_tools(tmp_path):
    provider = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)]))
    definitions = {definition.name: definition for definition in provider.list()}
    execution_tool = "shell" if os.name == "nt" else "bash"
    output_tool = "shell_output" if os.name == "nt" else "bash_output"
    kill_tool = "shell_kill" if os.name == "nt" else "bash_kill"

    assert not (ALL_BUILTIN_TOOL_NAMES & set(definitions))
    assert definitions[ASK_USER_QUESTION_TOOL].risk == RiskLevel.USER_INPUT
    assert "answers" not in definitions[ASK_USER_QUESTION_TOOL].schema["properties"]
    assert definitions["web_search"].risk == RiskLevel.NETWORK
    assert definitions["web_search"].category == ToolCategory.WEB
    assert definitions["web_search"].output_handling.persistence == OutputPersistenceKind.INLINE
    assert definitions["web_fetch"].risk == RiskLevel.NETWORK
    assert definitions["web_fetch"].category == ToolCategory.WEB
    assert definitions["web_fetch"].output_handling.persistence == OutputPersistenceKind.WEB_FETCH
    assert definitions["read_file"].risk == RiskLevel.READS_FS
    assert definitions["read_file"].category == ToolCategory.FILESYSTEM
    assert definitions["write_file"].risk == RiskLevel.WRITES_FS
    assert definitions["write_file"].category == ToolCategory.FILESYSTEM
    assert definitions["update_file"].risk == RiskLevel.WRITES_FS
    assert definitions[execution_tool].risk == RiskLevel.RUNS_CODE
    assert definitions[execution_tool].category == ToolCategory.EXECUTION
    assert definitions[execution_tool].output_handling.persistence == OutputPersistenceKind.FOREGROUND
    assert definitions[output_tool].risk == RiskLevel.READS_FS
    assert definitions[output_tool].planning.available is False
    assert definitions[output_tool].category == ToolCategory.EXECUTION
    assert definitions[output_tool].output_handling.persistence == OutputPersistenceKind.BACKGROUND
    assert definitions[kill_tool].risk == RiskLevel.MANAGES_PROCESS
    assert definitions[kill_tool].planning.available is False
    assert definitions[kill_tool].category == ToolCategory.EXECUTION
    assert definitions["git_status"].category == ToolCategory.GIT
    assert definitions[ASK_USER_QUESTION_TOOL].category == ToolCategory.USER_QUESTION
    assert "tool-managed working directory" in definitions[execution_tool].description

    execution_parameters = definitions[execution_tool].schema["properties"]
    command_description = execution_parameters["command"]["description"]
    explanation_description = execution_parameters["explanation"]["description"]
    background_description = execution_parameters["run_in_background"]["description"]
    assert "sandbox" not in execution_parameters
    assert "tool-managed working directory" in command_description
    assert "Use paths relative" in command_description
    assert "Avoid newline-separated commands" in command_description
    assert "Quote paths that contain spaces" in command_description
    assert "Verify parent directories" in command_description
    assert "run_in_background instead of shell-level backgrounding" in command_description
    assert "without cd" not in command_description
    assert "./benchmark" not in command_description
    assert ".\\benchmark.exe" not in command_description
    assert "active-voice" in explanation_description
    assert "same language" in explanation_description
    assert "user's latest request" in explanation_description
    assert "important context or risk" in explanation_description
    assert "do not use shell-level backgrounding inside the command" in background_description
    assert "notified automatically when the task exits" in background_description
    assert "do not poll" in background_description
    if os.name == "nt":
        assert "shell_output" in background_description
        assert "shell_kill" in background_description
        assert "bash_output" not in background_description
        assert "bash_kill" not in background_description
    else:
        assert "bash_output" in background_description
        assert "bash_kill" in background_description
        assert "shell_output" not in background_description
        assert "shell_kill" not in background_description

    # The background reader can block once for a task's result; the cap is what
    # bounds the uncancellable wait.
    output_parameters = definitions[output_tool].schema["properties"]
    wait_parameter = output_parameters["wait"]
    assert wait_parameter["default"] == 0
    assert wait_parameter["minimum"] == 0
    assert wait_parameter["maximum"] == MAX_WAIT_SECONDS
    assert "do not chain waits" in wait_parameter["description"]
    assert "wait" not in definitions[kill_tool].schema["properties"]

    search_tool = "rg" if "rg" in definitions else "grep"
    search_parameters = definitions[search_tool].schema["properties"]
    assert "max_file_size" not in search_parameters

    list_directory_path = definitions["list_directory"].schema["properties"]["path"]["description"]
    assert "Absolute path" in list_directory_path
    assert "directory" in list_directory_path


@pytest.mark.skipif(os.name == "nt", reason="POSIX bash schema test")
def test_first_party_sandbox_provider_exposes_bash_escape_schema(monkeypatch, tmp_path):
    import austere.core.tools.implementations.shell.posix as bash_server

    # Provider construction only checks that a backend exists; this test inspects
    # the schema and never executes a command through the placeholder.
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", object())
    provider = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="sandbox", workspace=[str(tmp_path)])
    )
    bash_definition = next(definition for definition in provider.list() if definition.name == "bash")

    sandbox = bash_definition.schema["properties"]["sandbox"]
    assert sandbox["type"] == "boolean"
    assert sandbox["default"] is True
    assert "sandbox" not in bash_definition.schema["required"]
    assert "genuinely requires host access" in sandbox["description"]
    assert "requires human approval" in sandbox["description"]
    assert "sandbox-compatible alternative" in sandbox["description"]
    assert "user explicitly asked" not in sandbox["description"]
    assert "never set it on your own initiative" not in sandbox["description"]


def test_ask_user_question_preflight_validates_schema():
    assert preflight_ask_user_question([]).status == "invalid"
    assert preflight_ask_user_question([{"id": "q1"}]).status == "invalid"
    assert (
        preflight_ask_user_question(
            [
                {
                    "text": "Choose?",
                    "choices": ["A", "B"],
                }
            ]
        ).status
        == "ok"
    )
    assert (
        preflight_ask_user_question(
            [
                {
                    "text": "Choose?",
                    "choices": ["A", "B"],
                    "multi": True,
                }
            ]
        ).status
        == "ok"
    )
    assert preflight_ask_user_question([{"text": "Choose?", "choices": ["A"]}]).message == (
        "questions[1].choices must contain at least 2 items."
    )
    assert preflight_ask_user_question([{"text": "Choose?", "choices": ["A", 1]}]).message == (
        "questions[1].choices[2] must be a non-empty string."
    )
    assert (
        preflight_ask_user_question(
            [
                {
                    "id": "q1",
                    "question": "Choose?",
                    "mode": "single",
                    "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
                }
            ]
        ).status
        == "ok"
    )


def test_ask_user_question_schema_exposes_compact_shape_to_llm():
    provider = build_user_question_provider()
    tool = next(definition for definition in provider.list() if definition.name == ASK_USER_QUESTION_TOOL)
    question_schema = tool.schema["properties"]["questions"]["items"]

    assert question_schema["required"] == ["text", "choices"]
    assert "choices" in question_schema["properties"]
    assert "options" not in question_schema["properties"]
    assert "mode" not in question_schema["properties"]


def test_ask_user_question_normalizes_compact_arguments():
    normalized = normalize_ask_user_question_arguments(
        {
            "questions": [
                {
                    "text": "Verification?",
                    "choices": ["Unit tests", "Smoke tests"],
                    "multi": True,
                    "why": "Needed for release.",
                }
            ]
        }
    )

    assert normalized == {
        "questions": [
            {
                "id": "q1",
                "question": "Verification?",
                "mode": "multiple",
                "options": [
                    {"id": "1", "label": "Unit tests"},
                    {"id": "2", "label": "Smoke tests"},
                ],
                "why": "Needed for release.",
            }
        ]
    }


@pytest.mark.parametrize("option_id", [ASK_USER_QUESTION_CUSTOM_OPTION_ID, ASK_USER_QUESTION_DONE_OPTION_ID])
def test_ask_user_question_preflight_rejects_reserved_option_ids(option_id):
    preflight = preflight_ask_user_question(
        [
            {
                "id": "q1",
                "question": "Choose?",
                "mode": "multiple",
                "options": [{"id": option_id, "label": "Reserved"}, {"id": "b", "label": "B"}],
            }
        ]
    )

    assert preflight.status == "invalid"
    assert preflight.message == "questions[1].options[1].id is reserved for UI controls."


def _ask_user_question_arguments() -> dict:
    return {
        "questions": [
            {
                "id": "q1",
                "question": "Choose?",
                "mode": "single",
                "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            }
        ]
    }


def _ask_user_question_provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        ASK_USER_QUESTION_TOOL,
        "Ask.",
        ASK_USER_QUESTION_SCHEMA,
        ask_user_question,
        risk=RiskLevel.USER_INPUT,
        preflight=preflight_ask_user_question,
    )
    return provider


@pytest.mark.asyncio
async def test_ask_user_question_executor_requires_callback_even_with_auto_approval():
    provider = _ask_user_question_provider()
    called = []

    async def answer(invocation):
        called.append(invocation)
        return AskUserQuestionResult(
            answered=True,
            answers={
                "q1": {
                    "mode": "single",
                    "selected": ["a"],
                    "custom": "",
                    "text": "A",
                }
            },
        )

    executor = ToolExecutor(
        provider,
        policy=PolicySet(approval_mode=ApprovalMode.AUTO),
        approval_callback=lambda _invocation: False,
        user_question_callback=answer,
    )
    result = await _run_single_tool_node(
        executor,
        tool_name=ASK_USER_QUESTION_TOOL,
        arguments=json.dumps(_ask_user_question_arguments()),
    )

    observation = result.tool_observations[0]
    assert called
    assert observation.result.status == "ok"
    assert observation.result.data["answers"]["q1"]["selected"] == ["a"]
    assert "_answers" not in observation.arguments


@pytest.mark.asyncio
async def test_ask_user_question_tool_node_normalizes_compact_arguments_before_callback():
    seen_arguments = {}

    async def answer(invocation):
        seen_arguments.update(invocation.arguments)
        return AskUserQuestionResult(
            answered=True,
            answers={
                "q1": {
                    "mode": "single",
                    "selected": ["1"],
                    "custom": "",
                    "text": "A",
                }
            },
        )

    result = await _run_single_tool_node(
        ToolExecutor(_ask_user_question_provider(), user_question_callback=answer),
        tool_name=ASK_USER_QUESTION_TOOL,
        arguments=json.dumps({"questions": [{"text": "Choose?", "choices": ["A", "B"]}]}),
    )

    expected_arguments = {
        "questions": [
            {
                "id": "q1",
                "question": "Choose?",
                "mode": "single",
                "options": [{"id": "1", "label": "A"}, {"id": "2", "label": "B"}],
            }
        ]
    }
    assert result.tool_observations[0].arguments == expected_arguments
    assert seen_arguments == expected_arguments


@pytest.mark.asyncio
async def test_ask_user_question_executor_fails_safe_without_callback():
    provider = _ask_user_question_provider()

    journal = InMemoryToolInvocationJournal()
    result = await _run_single_tool_node(
        ToolExecutor(provider, journal=journal),
        tool_name=ASK_USER_QUESTION_TOOL,
        arguments=json.dumps(_ask_user_question_arguments()),
    )

    observation = result.tool_observations[0]
    assert observation.result.status == "denied"
    assert "requires user input" in observation.result.text
    assert result.stop is True
    record = journal.get(
        build_invocation_id(run_id="run-journal", step_id="step-tools", tool_call_id="call_1", batch_index=0)
    )
    assert record is not None
    assert record.continue_batch is False
    assert record.continue_graph is False


@pytest.mark.asyncio
async def test_ask_user_question_direct_execute_events_include_policy_when_denied():
    outcome = await ToolExecutor(_ask_user_question_provider()).execute(
        ToolInvocation(
            tool_name=ASK_USER_QUESTION_TOOL,
            arguments=_ask_user_question_arguments(),
            run_id="run-journal",
            node_id="tools",
        )
    )

    assert [event.kind for event in outcome.events] == [ToolAuditKind.POLICY_DECIDED, ToolAuditKind.TOOL_DENIED]


@pytest.mark.asyncio
async def test_ask_user_question_direct_execute_events_include_policy_when_answered():
    async def answer(_invocation):
        return AskUserQuestionResult(
            answered=True,
            answers={
                "q1": {
                    "mode": "single",
                    "selected": ["a"],
                    "custom": "",
                    "text": "A",
                }
            },
        )

    outcome = await ToolExecutor(
        _ask_user_question_provider(),
        user_question_callback=answer,
    ).execute(
        ToolInvocation(
            tool_name=ASK_USER_QUESTION_TOOL,
            arguments=_ask_user_question_arguments(),
            run_id="run-journal",
            node_id="tools",
        )
    )

    assert outcome.result.status == "ok"
    assert outcome.events[0].kind == ToolAuditKind.POLICY_DECIDED
    assert ToolAuditKind.TOOL_CALL_COMPLETED in {event.kind for event in outcome.events}


@pytest.mark.asyncio
async def test_first_party_filesystem_providers_keep_independent_workspaces(tmp_path):
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()
    first = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(first_root)]))
    second = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(second_root)]))

    await first.invoke("write_file", {"file_path": str(first_root / "note.txt"), "content": "first"})
    await second.invoke("write_file", {"file_path": str(second_root / "note.txt"), "content": "second"})

    first_result = await first.invoke("read_file", {"file_path": str(first_root / "note.txt")})
    second_result = await second.invoke("read_file", {"file_path": str(second_root / "note.txt")})

    assert "first" in first_result.text
    assert "second" not in first_result.text
    assert "second" in second_result.text
    assert "first" not in second_result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["bash", "shell"])
async def test_executor_persists_long_execution_output_and_returns_readable_truncation(tmp_path, tool_name):
    provider = LocalToolProvider()
    full_output = "\n".join(f"line {index:04d} {'x' * 80}" for index in range(700))
    provider.register(
        tool_name,
        "Run command.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command, explanation, prefix: full_output,
        output_handling=ToolOutputHandling(OutputPersistenceKind.FOREGROUND),
    )
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(
        provider,
        journal=journal,
        output_store=ToolOutputStore(tmp_path / "runs"),
    )
    invocation = ToolInvocation(
        tool_name=tool_name,
        arguments={"command": "long", "explanation": "test", "prefix": "echo"},
        run_id="run_long_output",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    invocation_id = build_invocation_id(
        run_id=invocation.run_id,
        step_id=invocation.step_id,
        tool_call_id=invocation.tool_call_id,
        batch_index=0,
    )
    enriched = executor._enrich_invocation(invocation)
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=invocation.run_id,
            step_id=invocation.step_id,
            node_id=invocation.node_id,
            tool_call_id=invocation.tool_call_id,
            batch_index=0,
            tool_name=invocation.tool_name,
            arguments=invocation.arguments,
            risk=enriched.risk,
            provider=enriched.provider,
        )
    )

    events = []
    outcome = await executor.execute(invocation, invocation_id=invocation_id, audit=events.append)

    assert outcome.result.text.startswith(full_output[:50_000])
    assert "[output truncated for context at 50000 chars" in outcome.result.text
    assert f"Full {tool_name} output saved at:" in outcome.result.text
    assert "austere://tool-output/" in outcome.result.text
    output = outcome.result.output
    assert output.context_truncated is True
    assert output.truncation is not None
    assert output.truncation.continue_read_offset == output.truncation.line
    assert f"Output was truncated around line {output.truncation.line}" in outcome.result.text
    assert f"from offset={output.truncation.line}" in outcome.result.text
    assert "limit appropriate to the task" in outcome.result.text
    assert "limit=200" not in outcome.result.text
    assert output.persisted is not None
    full_path = output.persisted.path
    full_uri = output.persisted.uri
    assert full_uri.startswith(f"austere://tool-output/{tool_name}-output-")
    assert len(os.path.basename(full_path)) == len(f"{tool_name}-output-") + 12 + len(".txt")
    assert full_path not in outcome.result.text
    assert os.path.exists(full_path)
    assert open(full_path, encoding="utf-8").read() == full_output
    record = journal.get(invocation_id)
    assert record is not None
    assert record.result is not None
    assert record.result.text == outcome.result.text
    assert record.result.output.persisted is not None
    assert record.result.output.persisted.sha256 == output.persisted.sha256
    assert record.result.data is None
    invocation_completed = next(event for event in events if event.kind == ToolAuditKind.TOOL_INVOCATION_COMPLETED)
    call_completed = next(event for event in events if event.kind == ToolAuditKind.TOOL_CALL_COMPLETED)
    assert invocation_completed.payload["output"]["persisted"]["uri"] == full_uri
    assert invocation_completed.payload["output"]["persisted"]["path"] == full_path
    assert call_completed.payload["output"]["persisted"]["uri"] == full_uri
    assert call_completed.payload["output"]["persisted"]["path"] == full_path


def test_tool_output_store_avoids_sanitized_invocation_id_collisions(tmp_path):
    store = ToolOutputStore(tmp_path / "runs")

    first = store.write_text(run_id="run_collision", invocation_id="run:step:a/b:1", text="first")
    second = store.write_text(run_id="run_collision", invocation_id="run:step:a?b:1", text="second")

    assert first.path != second.path
    assert first.uri.startswith("austere://tool-output/")
    assert second.uri.startswith("austere://tool-output/")
    assert first.path.name.startswith("tool-output-")
    assert second.path.name.startswith("tool-output-")
    assert len(first.path.name) == len("tool-output-") + 12 + len(".txt")
    assert first.path.read_text(encoding="utf-8") == "first"
    assert second.path.read_text(encoding="utf-8") == "second"


@pytest.mark.asyncio
async def test_executor_persists_truncated_web_fetch_content_for_read_file(tmp_path, monkeypatch):
    full_content = "\n".join(f"line {index:03d} {'z' * 20}" for index in range(1, 40))
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/plain"},
            content=full_content.encode(),
        ),
    )
    provider = LocalToolProvider()
    provider.register(
        "web_fetch",
        "Fetch URL.",
        web_fetch_module.WEB_FETCH_SCHEMA,
        web_fetch_module.web_fetch,
        risk=RiskLevel.NETWORK,
        output_handling=ToolOutputHandling(OutputPersistenceKind.WEB_FETCH),
    )
    journal = InMemoryToolInvocationJournal()
    output_store = ToolOutputStore(tmp_path / "runs")
    executor = ToolExecutor(provider, journal=journal, output_store=output_store)
    invocation = ToolInvocation(
        tool_name="web_fetch",
        arguments={"url": "https://example.com/long", "max_chars": 50},
        run_id="run_web_fetch_output",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    invocation_id = build_invocation_id(
        run_id=invocation.run_id,
        step_id=invocation.step_id,
        tool_call_id=invocation.tool_call_id,
        batch_index=0,
    )
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=invocation.run_id,
            step_id=invocation.step_id,
            node_id=invocation.node_id,
            tool_call_id=invocation.tool_call_id,
            batch_index=0,
            tool_name=invocation.tool_name,
            arguments=invocation.arguments,
        )
    )

    outcome = await executor.execute(invocation, invocation_id=invocation_id)

    assert "Content-Truncated: true" in outcome.result.text
    assert "\n\n[Truncation]\n" in outcome.result.text
    assert "Full web_fetch content saved at: austere://tool-output/web-fetch-output-" in outcome.result.text
    assert "Content was truncated around line" in outcome.result.text
    output = outcome.result.output
    assert output.context_truncated is True
    assert output.truncation is not None
    assert output.truncation.continue_read_offset == output.truncation.line
    assert output.persisted is not None
    full_path = output.persisted.path
    full_uri = output.persisted.uri
    assert full_uri.startswith("austere://tool-output/web-fetch-output-")
    assert full_path not in outcome.result.text
    stored_text = open(full_path, encoding="utf-8").read()
    assert stored_text == full_content
    assert "[Fetch]" not in stored_text
    record = journal.get(invocation_id)
    assert record is not None
    assert record.result is not None
    assert record.result.output.full_text is None
    assert record.result.data is None

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=output_store,
        current_run_id=lambda: invocation.run_id,
    )
    filesystem_provider = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="host", workspace=[str(workspace)], resource_resolver=resolver)
    )
    read_result = await filesystem_provider.invoke(
        "read_file",
        {"file_path": full_uri, "offset": output.truncation.continue_read_offset, "limit": 2},
    )
    expected_line = full_content.splitlines()[output.truncation.continue_read_offset - 1]
    assert expected_line in read_result.text


def test_tool_output_resource_resolver_validates_and_resolves_current_run(tmp_path):
    store = ToolOutputStore(tmp_path / "runs")
    current_run = {"id": "run_resources"}
    stored = store.write_text(run_id=current_run["id"], invocation_id="call_1", text="alpha\n")
    dotted = store.output_dir(current_run["id"]) / "a..b.txt"
    dotted.write_text("dotted\n", encoding="utf-8")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=store,
        current_run_id=lambda: current_run["id"],
    )

    resolved = resolver.resolve(stored.uri, ResourceCapability.READ_TEXT)
    root = resolver.resolve("austere://tool-output/", ResourceCapability.LIST)

    assert resolved.path == stored.path
    assert resolved.readonly is True
    assert root.path == store.output_dir(current_run["id"])
    assert resolver.display_uri_for_path(stored.path) == stored.uri
    assert resolver.resolve("austere://tool-output/a..b.txt", ResourceCapability.READ_TEXT).path == dotted


@pytest.mark.parametrize(
    "uri",
    [
        "file://tool-output/x.txt",
        "austere://memory/x.txt",
        "austere://tool-output/x.txt?download=1",
        "austere://tool-output/x.txt#part",
        "austere://tool-output/",
        "austere://tool-output/a/b.txt",
        "austere://tool-output/a\\b.txt",
        "austere://tool-output/..",
        "austere://tool-output/a\x00b.txt",
    ],
)
def test_tool_output_resource_resolver_rejects_invalid_file_reads(tmp_path, uri):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
    )

    with pytest.raises(ResourceError):
        resolver.resolve(uri, ResourceCapability.READ_TEXT)


def test_plan_resource_resolver_resolves_readonly_named_plans(tmp_path):
    plan_store = PlanFileStore(tmp_path / "runs")
    current_run = {"id": "run_resources"}
    first = plan_store.write_text(current_run["id"], "plan-refactor.md", "# Plan A\n")
    second = plan_store.write_text(current_run["id"], "plan-bug-fix.md", "# Plan B\n")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: current_run["id"],
        plan_file_store=plan_store,
    )

    resolved_first = resolver.resolve("austere://plans/plan-refactor.md", ResourceCapability.READ_TEXT)
    resolved_second = resolver.resolve("austere://plans/plan-bug-fix.md", ResourceCapability.READ_TEXT)
    root = resolver.resolve("austere://plans/", ResourceCapability.LIST)

    assert resolved_first.path == first
    assert resolved_second.path == second
    assert resolved_first.readonly is True
    assert root.path == plan_store.plan_dir(current_run["id"])
    assert root.readonly is True
    assert resolver.display_uri_for_path(first) == "austere://plans/plan-refactor.md"


@pytest.mark.parametrize(
    "uri, capability",
    [
        ("austere://plans/", ResourceCapability.READ_TEXT),
        ("austere://plans/plan.md?x=1", ResourceCapability.READ_TEXT),
        ("austere://plans/plan.md#part", ResourceCapability.READ_TEXT),
        ("austere://plans/../plan.md", ResourceCapability.READ_TEXT),
        ("austere://plans/a/b.md", ResourceCapability.READ_TEXT),
        ("austere://plans/计划.md", ResourceCapability.READ_TEXT),
        # The plans namespace is read-only: write_plan/update_plan are the
        # single write path, never write_file via the resource layer.
        ("austere://plans/plan.md", ResourceCapability.WRITE_TEXT),
        ("austere://plans/plan.md", ResourceCapability.LIST),
        ("austere://plans/", ResourceCapability.WRITE_TEXT),
    ],
)
def test_plan_resource_resolver_rejects_invalid_names_and_writes(tmp_path, uri, capability):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        plan_file_store=PlanFileStore(tmp_path / "runs"),
    )

    with pytest.raises(ResourceError):
        resolver.resolve(uri, capability)


def test_memory_resource_resolver_validates_and_resolves_markdown_resources(tmp_path):
    memory_root = tmp_path / "memory"
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=memory_root,
        current_workspace_id=lambda: "project123",
    )

    global_file = resolver.resolve("austere://memory/global/preferences.md", ResourceCapability.READ_TEXT)
    project_file = resolver.resolve("austere://memory/projects/project123/facts.md", ResourceCapability.WRITE_TEXT)

    assert global_file.path == memory_root / "global" / "preferences.md"
    assert global_file.readonly is True
    assert project_file.path == memory_root / "projects" / "project123" / "facts.md"
    assert project_file.readonly is False
    assert resolver.display_uri_for_path(project_file.path) == "austere://memory/projects/project123/facts.md"


def test_memory_resource_resolver_rejects_other_project_ids(tmp_path):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError, match="does not match the current workspace"):
        resolver.resolve("austere://memory/projects/other/facts.md", ResourceCapability.WRITE_TEXT)

    global_file = resolver.resolve("austere://memory/global/preferences.md", ResourceCapability.WRITE_TEXT)
    assert global_file.path == tmp_path / "memory" / "global" / "preferences.md"


@pytest.mark.parametrize("uri", ["austere://memory/projects", "austere://memory/projects/"])
def test_memory_resource_resolver_rejects_projects_root(tmp_path, uri):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError, match="projects root is not accessible"):
        resolver.resolve(uri, ResourceCapability.LIST)


def test_memory_resource_resolver_rejects_root_search_but_allows_scoped_search(tmp_path):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError, match="root does not support search"):
        resolver.resolve("austere://memory/", ResourceCapability.SEARCH_TEXT)
    with pytest.raises(ResourceError, match="root does not support list"):
        resolver.resolve("austere://memory/", ResourceCapability.LIST)

    project = resolver.resolve("austere://memory/projects/project123/", ResourceCapability.SEARCH_TEXT)
    global_dir = resolver.resolve("austere://memory/global/", ResourceCapability.SEARCH_TEXT)
    assert project.path == tmp_path / "memory" / "projects" / "project123"
    assert global_dir.path == tmp_path / "memory" / "global"


def test_project_index_path_for_memory_uri_path_uses_uri_not_parent_directory_names(tmp_path):
    memory_root = tmp_path / "projects" / "memory"
    facts = memory_root / "projects" / "project123" / "nested" / "facts.md"

    assert (
        project_index_path_for_memory_uri_path(
            facts,
            "austere://memory/projects/project123/nested/facts.md",
        )
        == memory_root / "projects" / "project123" / "index.md"
    )
    assert (
        project_index_path_for_memory_uri_path(facts, "austere://memory/global/preferences.md")
        is None
    )


@pytest.mark.parametrize(
    "uri",
    [
        "austere://memory/global/secrets.txt",
        "austere://memory/global/../secrets.md",
        "austere://memory/global/a\\b.md",
        "austere://memory/global/a\x00b.md",
        "austere://memory/global/preferences.md?raw=1",
        "austere://memory/global/preferences.md#part",
    ],
)
def test_memory_resource_resolver_rejects_invalid_paths(tmp_path, uri):
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError):
        resolver.resolve(uri, ResourceCapability.READ_TEXT)


def test_memory_resource_resolver_rejects_symlink_escape(tmp_path):
    memory_root = tmp_path / "memory"
    outside = tmp_path / "outside"
    outside.mkdir()
    memory_root.mkdir()
    try:
        (memory_root / "link").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink creation requires Developer Mode or elevated privileges")
        raise
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        memory_root=memory_root,
        current_workspace_id=lambda: "project123",
    )

    with pytest.raises(ResourceError, match="escapes the memory root"):
        resolver.resolve("austere://memory/link/secret.md", ResourceCapability.READ_TEXT)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["bash_output", "shell_output"])
async def test_executor_persists_long_background_output_chunk_without_status_header(tmp_path, tool_name):
    provider = LocalToolProvider()
    full_output = "\n".join(f"bg line {index:04d} {'y' * 80}" for index in range(700))
    provider.register(
        tool_name,
        "Read background output.",
        {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        lambda task_id: ToolResult(
            status="ok",
            text=f"status: running\noutput:\n{full_output}",
            data={"background_status": "running", "output": full_output},
            output=ToolResultOutput(full_text=full_output, background_status="running"),
        ),
        output_handling=ToolOutputHandling(OutputPersistenceKind.BACKGROUND),
    )
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(provider, journal=journal, output_store=ToolOutputStore(tmp_path / "runs"))
    invocation = ToolInvocation(
        tool_name=tool_name,
        arguments={"task_id": "task-1"},
        run_id="run_long_background_output",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    invocation_id = build_invocation_id(
        run_id=invocation.run_id,
        step_id=invocation.step_id,
        tool_call_id=invocation.tool_call_id,
        batch_index=0,
    )
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=invocation.run_id,
            step_id=invocation.step_id,
            node_id=invocation.node_id,
            tool_call_id=invocation.tool_call_id,
            batch_index=0,
            tool_name=invocation.tool_name,
            arguments=invocation.arguments,
        )
    )

    outcome = await executor.execute(invocation, invocation_id=invocation_id)

    assert outcome.result.text.startswith("status: running\noutput:\n" + full_output[:50_000])
    assert f"Full {tool_name} output saved at:" in outcome.result.text
    assert "austere://tool-output/" in outcome.result.text
    output = outcome.result.output
    assert output.background_status == "running"
    assert output.context_truncated is True
    assert output.full_text is None
    assert output.persisted is not None
    full_path = output.persisted.path
    full_uri = output.persisted.uri
    assert full_uri.startswith(f"austere://tool-output/{tool_name.replace('_', '-')}-")
    assert len(os.path.basename(full_path)) == len(f"{tool_name.replace('_', '-')}-") + 12 + len(".txt")
    assert full_path not in outcome.result.text
    assert open(full_path, encoding="utf-8").read() == full_output
    assert not open(full_path, encoding="utf-8").read().startswith("status:")
    record = journal.get(invocation_id)
    assert record is not None
    assert record.result is not None
    assert record.result.data is None
    assert record.result.output.full_text is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["bash_output", "shell_output"])
async def test_executor_keeps_short_background_output_status_first_without_persisting(tmp_path, tool_name):
    provider = LocalToolProvider()
    output = "short output\n"
    provider.register(
        tool_name,
        "Read background output.",
        {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        lambda task_id: ToolResult(
            status="ok",
            text=f"status: exited with code 0\noutput:\n{output}",
            data={"background_status": "exited with code 0", "output": output},
            output=ToolResultOutput(full_text=output, background_status="exited with code 0"),
        ),
        output_handling=ToolOutputHandling(OutputPersistenceKind.BACKGROUND),
    )
    executor = ToolExecutor(provider, output_store=ToolOutputStore(tmp_path / "runs"))
    invocation = ToolInvocation(
        tool_name=tool_name,
        arguments={"task_id": "task-1"},
        run_id="run_short_background_output",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )

    outcome = await executor.execute(invocation, invocation_id="run_short_background_output:step_1:call_1:1")

    assert outcome.result.text == f"status: exited with code 0\noutput:\n{output}"
    assert outcome.result.output.background_status == "exited with code 0"
    assert outcome.result.output.full_text is None
    assert outcome.result.output.context_truncated is False
    assert outcome.result.output.persisted is None
    assert not (tmp_path / "runs" / invocation.run_id / "tool_outputs").exists()


@pytest.mark.asyncio
async def test_canceled_tool_call_signals_the_still_running_body():
    # asyncio.to_thread cannot be cancelled: after a user stop the body keeps
    # running with nowhere to return its result. It must be able to find that
    # out, or it goes on mutating durable state no one will ever observe.
    provider = LocalToolProvider()
    entered = threading.Event()
    finished = threading.Event()
    observed_cancel: list[bool] = []

    def slow_tool() -> str:
        entered.set()
        try:
            for _ in range(200):
                if tool_execution_canceled():
                    observed_cancel.append(True)
                    return "canceled"
                threading.Event().wait(0.05)
            observed_cancel.append(False)
            return "finished"
        finally:
            finished.set()

    provider.register("slow_tool", "Slow tool.", {"type": "object", "properties": {}}, slow_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="slow_tool",
        arguments={},
        run_id="run_cancel_signal",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )

    task = asyncio.create_task(executor.execute(invocation, invocation_id="run_cancel_signal:step_1:call_1:0"))
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await asyncio.to_thread(finished.wait, 5) is True
    assert observed_cancel == [True]


def _committing_provider(committed: list[str], *, cancel_after_body: bool) -> LocalToolProvider:
    provider = LocalToolProvider()

    async def committing_tool() -> str:
        assert defer_tool_commit(lambda: committed.append("applied")) is True
        if cancel_after_body:
            # Cancel with the body already finished: the CancelledError lands at
            # the invoker's last suspension point, after this result exists but
            # before anyone accepts it.
            asyncio.current_task().cancel()
        return "done"

    provider.register(
        "committing_tool",
        "Consumes state on success.",
        {"type": "object", "properties": {}},
        committing_tool,
    )
    return provider


def _commit_invocation() -> ToolInvocation:
    return ToolInvocation(
        tool_name="committing_tool",
        arguments={},
        run_id="run_deferred_commit",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )


@pytest.mark.asyncio
async def test_cancel_after_the_body_returns_discards_its_deferred_commit():
    committed: list[str] = []
    executor = ToolExecutor(_committing_provider(committed, cancel_after_body=True))

    with pytest.raises(asyncio.CancelledError):
        await executor.execute(_commit_invocation(), invocation_id="run_deferred_commit:step_1:call_1:0")
    asyncio.current_task().uncancel()

    # The result was discarded, so the state change it stood for must not land.
    assert committed == []


@pytest.mark.asyncio
async def test_deferred_commit_applies_once_the_result_survives():
    committed: list[str] = []
    executor = ToolExecutor(_committing_provider(committed, cancel_after_body=False))

    outcome = await executor.execute(_commit_invocation(), invocation_id="run_deferred_commit:step_1:call_1:0")

    assert outcome.result.text == "done"
    assert committed == ["applied"]


@pytest.mark.asyncio
async def test_filesystem_tools_support_tool_output_resource_uris(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_common, "_RG_PATH", None)  # exercise the grep engine deterministically
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = ToolOutputStore(tmp_path / "runs")
    run_id = "run_uri_fs"
    first = store.write_text(run_id=run_id, invocation_id="bash_one", text="alpha\nneedle one\n")
    second = store.write_text(run_id=run_id, invocation_id="bash_two", text="needle two\n")
    resolver = AustereResourceResolver.for_runtime(tool_output_store=store, current_run_id=lambda: run_id)
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
        )
    )

    read_result = await provider.invoke("read_file", {"file_path": first.uri, "offset": 2, "limit": 1})
    grep_file_result = await provider.invoke("grep", {"path": first.uri, "pattern": "needle", "literal": True})
    grep_root_result = await provider.invoke("grep", {"path": "austere://tool-output/", "pattern": "needle"})
    find_result = await provider.invoke("find_files", {"path": "austere://tool-output/", "include": "*.txt"})
    find_file_result = await provider.invoke("find_files", {"path": first.uri, "include": "*.txt"})
    list_result = await provider.invoke("list_directory", {"path": "austere://tool-output/"})
    list_file_result = await provider.invoke("list_directory", {"path": first.uri})
    info_result = await provider.invoke("file_info", {"file_path": first.uri})

    assert "2\tneedle one" in read_result.text
    assert json.loads(grep_file_result.text)["match_count_returned"] == 1
    assert json.loads(grep_root_result.text)["match_count_returned"] == 2
    assert {item["path"] for item in json.loads(find_result.text)["results"]} == {str(first.path), str(second.path)}
    assert json.loads(find_file_result.text)["results"] == [
        {"path": str(first.path), "relative_path": first.path.name, "type": "file"}
    ]
    assert first.path.name in list_result.text
    assert second.path.name in list_result.text
    assert "not a directory" in list_file_result.text
    assert json.loads(info_result.text)["path"] == str(first.path)


@pytest.mark.skipif(not fs_common.ripgrep_available(), reason="ripgrep (rg) not on PATH")
@pytest.mark.asyncio
async def test_ripgrep_tool_maps_memory_resource_uris_back_to_display(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    memory_root = tmp_path / "memory"
    facts_dir = memory_root / "projects" / "project123"
    facts_dir.mkdir(parents=True)
    (facts_dir / "facts.md").write_text("alpha\nneedle\n", encoding="utf-8")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_memory_rg",
        memory_root=memory_root,
        current_workspace_id=lambda: "project123",
    )
    provider = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="host", workspace=[str(workspace)], resource_resolver=resolver)
    )

    rg_result = await provider.invoke("rg", {"path": "austere://memory/projects/project123/", "pattern": "needle"})

    rg_data = json.loads(rg_result.text)
    assert rg_data["match_count_returned"] == 1
    assert rg_data["matches"][0]["file"] == "austere://memory/projects/project123/facts.md"
    assert str(memory_root) not in rg_result.text


@pytest.mark.asyncio
async def test_filesystem_tools_reject_tool_output_resource_writes(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = ToolOutputStore(tmp_path / "runs")
    run_id = "run_uri_write"
    stored = store.write_text(run_id=run_id, invocation_id="bash_one", text="alpha\n")
    resolver = AustereResourceResolver.for_runtime(tool_output_store=store, current_run_id=lambda: run_id)
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
        )
    )

    write_result = await provider.invoke("write_file", {"file_path": stored.uri, "content": "changed"})
    update_result = await provider.invoke(
        "update_file",
        {"file_path": stored.uri, "old_string": "alpha", "new_string": "changed"},
    )
    preview_write = await provider.preview("write_file", {"file_path": stored.uri, "content": "changed"})
    preflight_write = await provider.preflight("write_file", {"file_path": stored.uri, "content": "changed"})
    preflight = await provider.preflight(
        "update_file",
        {"file_path": stored.uri, "old_string": "alpha", "new_string": "changed"},
    )

    assert "does not support write_text" in write_result.text
    assert "does not support write_text" in update_result.text
    assert preview_write is not None
    assert "does not support write_text" in preview_write.error
    assert preflight_write is not None
    assert preflight_write.status == "invalid"
    assert "does not support write_text" in preflight_write.message
    assert preflight is not None
    assert preflight.status == "invalid"
    assert "does not support write_text" in preflight.message
    assert stored.path.read_text(encoding="utf-8") == "alpha\n"


class _RecordingMutationRecorder:
    def __init__(self):
        self.mutations = []

    def record_workspace_mutation(self, mutation) -> None:
        self.mutations.append(mutation)


@pytest.mark.asyncio
async def test_filesystem_tools_support_memory_resource_uris_without_workspace_rollback(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_common, "_RG_PATH", None)  # exercise the grep engine deterministically
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    memory_root = tmp_path / "memory"
    (memory_root / "global").mkdir(parents=True)
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_memory_fs",
        memory_root=memory_root,
        current_workspace_id=lambda: "project123",
    )
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
        )
    )
    recorder = _RecordingMutationRecorder()
    executor = ToolExecutor(
        provider,
        mutation_recorder=recorder,
        checkpoint_id_provider=lambda: "checkpoint_1",
        display_path_mapper=resolver.display_uri_for_path,
    )
    uri = "austere://memory/projects/project123/facts.md"
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": uri, "content": "alpha\nneedle\n"},
        run_id="run_memory_fs",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )

    outcome = await executor.execute(invocation, invocation_id="invocation_1")
    read_result = await provider.invoke("read_file", {"file_path": uri})
    update_result = await provider.invoke(
        "update_file",
        {"file_path": uri, "old_string": "alpha", "new_string": "beta"},
    )
    grep_result = await provider.invoke("grep", {"path": "austere://memory/projects/project123/", "pattern": "needle"})
    find_result = await provider.invoke(
        "find_files",
        {"path": "austere://memory/projects/project123/", "include": "*.md"},
    )
    list_result = await provider.invoke("list_directory", {"path": "austere://memory/projects/project123/"})
    global_list_result = await provider.invoke("list_directory", {"path": "austere://memory/global/"})
    root_list_result = await provider.invoke("list_directory", {"path": "austere://memory/"})
    root_find_result = await provider.invoke("find_files", {"path": "austere://memory/"})
    info_result = await provider.invoke("file_info", {"file_path": uri})

    assert outcome.result.status == "ok"
    assert outcome.result.filesystem_effect is not None
    assert outcome.result.filesystem_effect.kind == FilesystemEffectKind.MEMORY_MUTATION
    assert outcome.result.filesystem_effect.path == uri
    assert recorder.mutations == []
    assert (memory_root / "projects" / "project123" / "facts.md").read_text(encoding="utf-8") == "beta\nneedle\n"
    assert (memory_root / "projects" / "project123" / "index.md").is_file()
    assert "2\tneedle" in read_result.text
    assert "austere://memory/projects/project123/facts.md" in update_result.text
    assert str(memory_root) not in outcome.result.text
    assert str(memory_root) not in update_result.text
    grep_data = json.loads(grep_result.text)
    assert grep_data["matches"][0]["file"] == uri
    find_data = json.loads(find_result.text)
    assert find_data["results"] == [
        {"path": uri, "relative_path": "facts.md", "type": "file"},
        {
            "path": "austere://memory/projects/project123/index.md",
            "relative_path": "index.md",
            "type": "file",
        },
    ]
    assert list_result.text.startswith("austere://memory/projects/project123/")
    assert global_list_result.text.startswith("austere://memory/global/")
    assert "memory root does not support list" in root_list_result.text
    assert "memory root does not support list" in root_find_result.text
    assert json.loads(info_result.text)["path"] == uri


@pytest.mark.asyncio
async def test_write_file_preflight_rejects_invalid_memory_extension_before_approval(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_memory_invalid",
        memory_root=tmp_path / "memory",
        current_workspace_id=lambda: "project123",
    )
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
        )
    )
    preflight = await provider.preflight(
        "write_file",
        {"file_path": "austere://memory/global/preferences.json", "content": "{}"},
    )

    def fail_approval(_invocation):
        raise AssertionError("invalid memory write must not request approval")

    executor = ToolExecutor(provider, policy=_writes_and_runs_policy(), approval_callback=fail_approval)
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "austere://memory/global/preferences.json", "content": "{}"},
        run_id="run_memory_invalid",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )

    outcome = await executor.execute(invocation, invocation_id="invocation_invalid_memory")

    assert preflight is not None
    assert preflight.status == "invalid"
    assert "memory resource files must use the .md extension" in preflight.message
    assert outcome.result.status == "error"
    assert outcome.result.filesystem_effect is not None
    assert outcome.result.filesystem_effect.kind == FilesystemEffectKind.NO_CHANGE
    assert "memory resource files must use the .md extension" in outcome.result.text


@pytest.mark.asyncio
async def test_filesystem_readonly_roots_are_readable_but_not_writable(tmp_path):
    workspace = tmp_path / "workspace"
    output_root = tmp_path / "runs" / "run_1" / "tool_outputs"
    workspace.mkdir(parents=True)
    output_root.mkdir(parents=True)
    output_file = output_root / "bash.txt"
    output_file.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            readonly_roots_provider=lambda: [str(output_root)],
        )
    )

    read_result = await provider.invoke("read_file", {"file_path": str(output_file), "offset": 2, "limit": 1})
    info_result = await provider.invoke("file_info", {"file_path": str(output_file)})
    write_result = await provider.invoke(
        "write_file",
        {"file_path": str(output_file), "content": "changed"},
    )
    update_result = await provider.invoke(
        "update_file",
        {"file_path": str(output_file), "old_string": "beta", "new_string": "changed"},
    )

    assert "2\tbeta" in read_result.text
    assert '"exists": true' in info_result.text
    assert "read-only managed store" in write_result.text
    assert "read-only managed store" in update_result.text
    assert output_file.read_text(encoding="utf-8") == "alpha\nbeta\ngamma\n"


@pytest.mark.asyncio
async def test_plan_file_is_readable_everywhere_but_writable_only_via_plan_tools(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    plan_store = PlanFileStore(tmp_path / "runs")
    plan_path = plan_store.write_text("run_1", "plan-fix.md", "# The plan\n")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_1",
        plan_file_store=plan_store,
    )
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            resource_resolver=resolver,
            readonly_roots_provider=lambda: [str(plan_store.plan_dir("run_1"))],
        )
    )

    uri_read = await provider.invoke("read_file", {"file_path": "austere://plans/plan-fix.md"})
    path_read = await provider.invoke("read_file", {"file_path": str(plan_path)})
    uri_write = await provider.invoke("write_file", {"file_path": "austere://plans/plan-fix.md", "content": "x"})
    path_write = await provider.invoke("write_file", {"file_path": str(plan_path), "content": "x"})
    path_update = await provider.invoke(
        "update_file",
        {"file_path": str(plan_path), "old_string": "The plan", "new_string": "changed"},
    )

    assert "# The plan" in uri_read.text
    assert "# The plan" in path_read.text
    # The plans namespace has no WRITE_TEXT capability...
    assert "does not support write_text" in uri_write.text
    # ...and the real path sits under a read-only managed root, so write_file/
    # update_file can never bypass the plan-mode tools.
    assert "read-only managed store" in path_write.text
    assert "read-only managed store" in path_update.text
    assert plan_path.read_text(encoding="utf-8") == "# The plan\n"


@pytest.mark.asyncio
async def test_tool_node_user_stop_preserves_completed_and_cancels_pending_tools():
    provider = LocalToolProvider()
    slow_started = asyncio.Event()

    async def slow_tool(command: str) -> str:
        slow_started.set()
        await asyncio.sleep(30)
        return command

    provider.register(
        "fast",
        "Fast tool.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command: f"done {command}",
    )
    provider.register(
        "slow",
        "Slow tool.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        slow_tool,
    )
    provider.register(
        "later",
        "Later tool.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command: command,
    )

    run = Run(id="run-stop-tools", history=HistoryStore())
    run.state.pending_tool_calls = [
        ToolCall(id="call_fast", name="fast", arguments='{"command": "one"}'),
        ToolCall(id="call_slow", name="slow", arguments='{"command": "two"}'),
        ToolCall(id="call_later", name="later", arguments='{"command": "three"}'),
    ]
    node = ToolNode("tools", ToolExecutor(provider))
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(run.history, node_id="tools", run_id=run.id),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id="step-tools",
        node_id="tools",
        emit=lambda _kind, _payload: None,
    )

    task = asyncio.create_task(node.run(ctx))
    await slow_started.wait()
    run.state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    run.state.data[InterruptStateKey.CANCEL_REASON.value] = InterruptReason.USER_STOP.value
    task.cancel()

    result = await task

    assert result.stop is True
    assert [observation.tool_call_id for observation in result.tool_observations] == [
        "call_fast",
        "call_slow",
        "call_later",
    ]
    assert result.tool_observations[0].result.status == "ok"
    assert result.tool_observations[1].result.status == "denied"
    assert result.tool_observations[2].result.status == "denied"
    assert result.tool_observations[1].result.termination is not None
    assert result.tool_observations[1].result.termination.reason == InterruptReason.USER_STOP.value


def test_default_tool_policy_requires_approval_for_risky_tools():
    policy = build_default_tool_policy()
    invocation = ToolInvocation(
        tool_name="bash",
        arguments={"command": "echo hi"},
        run_id="run_policy",
        node_id="tools",
        risk=RiskLevel.RUNS_CODE,
    )

    decision = policy.decide(invocation)

    assert decision.decision == PolicyDecision.REQUIRE_APPROVAL
    assert decision.rule_name == "manual_approval_for_risky_tools"


def test_open_tool_policy_for_tests_allows_risky_tools():
    policy = build_open_tool_policy_for_tests()
    invocation = ToolInvocation(
        tool_name="bash",
        arguments={"command": "echo hi"},
        run_id="run_policy",
        node_id="tools",
        risk=RiskLevel.RUNS_CODE,
    )

    assert policy.decide(invocation).decision == PolicyDecision.ALLOW


def _approval_policy() -> PolicySet:
    return PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.RUNS_CODE}),
                reason="code execution needs approval",
                name="code_approval",
            )
        ]
    )


def _writes_and_runs_policy(*, approval_mode: ApprovalMode = ApprovalMode.MANUAL) -> PolicySet:
    return PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.WRITES_FS, RiskLevel.RUNS_CODE}),
                reason="state changes and code execution need approval",
                name="risky_approval",
            )
        ],
        approval_mode=approval_mode,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("execution_sandboxed", "arguments", "expected"),
    [
        (True, {"command": "echo hi"}, True),
        (True, {"command": "echo hi", "sandbox": False}, False),
        (False, {"command": "echo hi"}, False),
    ],
)
async def test_executor_attaches_actual_sandbox_state_to_shell_approval(
    execution_sandboxed, arguments, expected
):
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        "bash",
        "Run a command.",
        {"type": "object", "properties": {"command": {"type": "string"}}},
        lambda command, sandbox=True: f"ran {command}",
        risk=RiskLevel.RUNS_CODE,
        category=ToolCategory.EXECUTION,
    )
    approvals = []

    async def approve(invocation):
        approvals.append(invocation)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = ToolExecutor(
        provider,
        policy=_approval_policy(),
        approval_callback=approve,
        execution_sandboxed=execution_sandboxed,
    )

    await executor.execute(
        ToolInvocation(tool_name="bash", arguments=arguments, run_id="run", node_id="tools")
    )

    assert len(approvals) == 1
    assert approvals[0].execution_sandboxed is expected


@pytest.mark.asyncio
async def test_executor_leaves_non_first_party_sandbox_state_unknown():
    approvals = []

    async def approve(invocation):
        approvals.append(invocation)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = ToolExecutor(
        _provider(),
        policy=_approval_policy(),
        approval_callback=approve,
        execution_sandboxed=True,
    )

    await executor.execute(
        ToolInvocation(tool_name="bash", arguments={"command": "echo hi"}, run_id="run", node_id="tools")
    )

    assert len(approvals) == 1
    assert approvals[0].execution_sandboxed is None


@pytest.mark.asyncio
async def test_m2_tool_completed_event_preserves_arguments_for_tui_rendering():
    executor = ToolExecutor(_provider())
    events = []

    await executor.execute(
        ToolInvocation(
            tool_name="echo",
            arguments={"command": "hello"},
            run_id="run-1",
            node_id="tools",
        ),
        audit=events.append,
    )

    completed = [event for event in events if event.kind.value == EventKind.TOOL_CALL_COMPLETED.value]
    assert completed
    assert completed[-1].payload["arguments"] == {"command": "hello"}
    assert completed[-1].payload["display_arguments"] == {"command": "hello"}


def test_executor_display_arguments_maps_paths_without_mutating(tmp_path):
    original = {"file_path": str(tmp_path / "out.txt"), "content": "body"}
    executor = ToolExecutor(
        _provider(),
        display_path_mapper=lambda path: "austere://tool-output/out.txt" if path == original["file_path"] else None,
    )

    display = executor.display_arguments("write_file", original)

    assert display == {"file_path": "austere://tool-output/out.txt", "content": "body"}
    assert original == {"file_path": str(tmp_path / "out.txt"), "content": "body"}


@pytest.mark.asyncio
async def test_tool_events_include_display_arguments_and_metadata(tmp_path):
    output_path = str(tmp_path / "output.txt")
    provider = LocalToolProvider()
    provider.register(
        "read_file",
        "Read file.",
        {"type": "object", "properties": {"file_path": {"type": "string"}}},
        lambda file_path: ToolResult(
            status="ok",
            text="contents",
            output=ToolResultOutput(
                persisted=PersistedToolOutput(
                    path=output_path,
                    uri="austere://tool-output/output.txt",
                    chars=8,
                    sha256="",
                )
            ),
        ),
    )
    executor = ToolExecutor(
        provider,
        display_path_mapper=lambda path: "austere://tool-output/output.txt" if path == output_path else None,
    )
    events = []

    await executor.execute(
        ToolInvocation(
            tool_name="read_file",
            arguments={"file_path": output_path},
            run_id="run-display",
            node_id="tools",
            step_id="step-display",
            tool_call_id="call-display",
        ),
        audit=events.append,
    )

    invocation_completed = next(event for event in events if event.kind == ToolAuditKind.TOOL_INVOCATION_COMPLETED)
    call_completed = next(event for event in events if event.kind == ToolAuditKind.TOOL_CALL_COMPLETED)
    assert call_completed.payload["arguments"] == {"file_path": output_path}
    assert call_completed.payload["display_arguments"] == {"file_path": "austere://tool-output/output.txt"}
    assert invocation_completed.payload["output"]["persisted"]["path"] == output_path
    assert call_completed.payload["output"]["persisted"]["path"] == output_path


@pytest.mark.asyncio
async def test_denied_tool_event_includes_display_arguments(tmp_path):
    output_path = str(tmp_path / "output.txt")
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"read_file"}),
                reason="blocked",
                name="deny_read_file",
            )
        ]
    )
    executor = ToolExecutor(
        _provider(),
        policy=policy,
        display_path_mapper=lambda path: "austere://tool-output/output.txt" if path == output_path else None,
    )
    events = []

    await executor.execute(
        ToolInvocation(
            tool_name="read_file",
            arguments={"file_path": output_path},
            run_id="run-display",
            node_id="tools",
            step_id="step-display",
            tool_call_id="call-display",
        ),
        audit=events.append,
    )

    denied = next(event for event in events if event.kind == ToolAuditKind.TOOL_DENIED)
    policy_decided = next(event for event in events if event.kind == ToolAuditKind.POLICY_DECIDED)
    assert denied.payload["arguments"] == {"file_path": output_path}
    assert denied.payload["display_arguments"] == {"file_path": "austere://tool-output/output.txt"}
    assert policy_decided.payload["rule"] == "deny_read_file"


@pytest.mark.asyncio
async def test_tool_node_started_event_includes_display_arguments(tmp_path):
    output_path = str(tmp_path / "output.txt")
    provider = LocalToolProvider()
    provider.register(
        "read_file",
        "Read file.",
        {"type": "object", "properties": {"file_path": {"type": "string"}}},
        lambda file_path: "contents",
    )
    executor = ToolExecutor(
        provider,
        display_path_mapper=lambda path: "austere://tool-output/output.txt" if path == output_path else None,
    )
    events = []
    run = Run(id="run-display", history=HistoryStore())
    run.state.pending_tool_calls = [
        ToolCall(id="call_1", name="read_file", arguments=json.dumps({"file_path": output_path}))
    ]
    ctx = NodeContext(
        window=await GraphEngine().context_builder.build(run.history, node_id="tools", run_id=run.id),
        history=run.history,
        state=run.state,
        run_id=run.id,
        step_id="step-display",
        node_id="tools",
        emit=lambda kind, payload: events.append((kind, payload)),
    )

    await ToolNode("tools", executor).run(ctx)

    started_payload = next(payload for kind, payload in events if kind == EventKind.TOOL_CALL_STARTED)
    assert started_payload["arguments"] == {"file_path": output_path}
    assert started_payload["display_arguments"] == {"file_path": "austere://tool-output/output.txt"}


@pytest.mark.asyncio
async def test_m2_tool_journal_records_successful_invocation_lifecycle():
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(_provider(), journal=journal)

    result = await _run_single_tool_node(executor)

    invocation_id = build_invocation_id(
        run_id="run-journal",
        step_id="step-tools",
        tool_call_id="call_1",
        batch_index=0,
    )
    assert result.tool_observations[0].result.status == "ok"
    assert _journal_statuses(journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.STARTED,
        ToolInvocationStatus.COMPLETED,
    ]


@pytest.mark.asyncio
async def test_m2_tool_journal_records_policy_deny_without_started():
    journal = InMemoryToolInvocationJournal()
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"echo"}),
                reason="blocked",
                name="deny_echo",
            )
        ]
    )
    executor = ToolExecutor(_provider(), policy=policy, journal=journal)

    result = await _run_single_tool_node(executor)

    invocation_id = build_invocation_id(
        run_id="run-journal",
        step_id="step-tools",
        tool_call_id="call_1",
        batch_index=0,
    )
    assert result.tool_observations[0].result.status == "denied"
    assert _journal_statuses(journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.DENIED,
    ]


@pytest.mark.asyncio
async def test_m2_tool_journal_records_approval_approve_and_deny_paths():
    approve_journal = InMemoryToolInvocationJournal()
    approve_executor = ToolExecutor(
        _provider(),
        policy=_approval_policy(),
        approval_callback=lambda _invocation: ToolApprovalResult(
            approved=True,
            continue_batch=True,
            continue_graph=True,
        ),
        journal=approve_journal,
    )

    await _run_single_tool_node(approve_executor, tool_name="bash", arguments='{"command": "run"}')

    invocation_id = build_invocation_id(
        run_id="run-journal",
        step_id="step-tools",
        tool_call_id="call_1",
        batch_index=0,
    )
    assert _journal_statuses(approve_journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.APPROVAL_REQUIRED,
        ToolInvocationStatus.APPROVED,
        ToolInvocationStatus.STARTED,
        ToolInvocationStatus.COMPLETED,
    ]

    deny_journal = InMemoryToolInvocationJournal()
    deny_executor = ToolExecutor(
        _provider(),
        policy=_approval_policy(),
        approval_callback=lambda _invocation: ToolApprovalResult(
            approved=False,
            reason="no",
            continue_batch=False,
            continue_graph=True,
        ),
        journal=deny_journal,
    )

    result = await _run_single_tool_node(deny_executor, tool_name="bash", arguments='{"command": "run"}')

    assert result.tool_observations[0].result.status == "denied"
    assert _journal_statuses(deny_journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.APPROVAL_REQUIRED,
        ToolInvocationStatus.DENIED,
        ToolInvocationStatus.DENIED,
    ]


@pytest.mark.asyncio
async def test_m2_tool_journal_records_provider_exception_as_failed():
    provider = LocalToolProvider()

    def boom(command: str):
        raise RuntimeError(f"boom {command}")

    provider.register(
        "boom",
        "Raise.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        boom,
    )
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(provider, journal=journal)

    result = await _run_single_tool_node(executor, tool_name="boom", arguments='{"command": "now"}')

    invocation_id = build_invocation_id(
        run_id="run-journal",
        step_id="step-tools",
        tool_call_id="call_1",
        batch_index=0,
    )
    assert result.tool_observations[0].result.status == "error"
    assert _journal_statuses(journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.STARTED,
        ToolInvocationStatus.FAILED,
    ]
    assert journal.get(invocation_id).policy.decision == PolicyDecision.ALLOW


@pytest.mark.asyncio
async def test_m2_tool_journal_does_not_start_invalid_json_arguments():
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(_provider(), journal=journal)

    result = await _run_single_tool_node(executor, arguments="{bad json")

    assert result.tool_observations[0].result.status == "error"
    assert journal.records == {}


@pytest.mark.asyncio
async def test_m2_approval_with_feedback_skips_remaining_tools_and_replans():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "clean files"}))
    approvals = []

    async def deny_with_feedback(invocation):
        approvals.append(invocation)
        return ToolApprovalResult(
            approved=False,
            feedback="Do not delete files; list candidates first.",
            continue_batch=False,
            continue_graph=True,
        )

    executor = ToolExecutor(_provider(), policy=_approval_policy(), approval_callback=deny_with_feedback)
    run = Run(id="run_m2_feedback", history=history)
    events = []

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(TwoToolThenFinalLLM()), executor),
        run,
        on_event=events.append,
    )

    assert [approval.tool_name for approval in approvals] == ["bash"]
    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert run.state.steps[-2].output.text == "replanned"
    tool_observations = run.state.steps[2].output.tool_observations
    assert tool_observations[0].result.status == "denied"
    assert "Do not delete files" in tool_observations[0].result.text
    assert tool_observations[1].result.termination is not None
    assert tool_observations[1].result.termination.kind == ToolTerminationKind.SKIPPED_AFTER_DENIAL
    assert EventKind.APPROVAL_REQUIRED in {event.kind for event in events}
    assert EventKind.POLICY_DECIDED in {event.kind for event in events}
    assert EventKind.TOOL_DENIED in {event.kind for event in events}


@pytest.mark.asyncio
async def test_m2_approval_required_event_is_emitted_before_approval_callback():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    events = []
    seen_before_callback = {}

    def deny(_invocation):
        seen_before_callback["approval_required"] = EventKind.APPROVAL_REQUIRED in {event.kind for event in events}
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    executor = ToolExecutor(_provider(), policy=_approval_policy(), approval_callback=deny)
    run = Run(id="run_m2_event_timing", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
        on_event=events.append,
    )

    assert seen_before_callback == {"approval_required": True}


@pytest.mark.asyncio
async def test_m2_preflight_invalid_returns_error_observation_without_stopping_batch():
    from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview

    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "edit then continue"}))
    approvals = []
    provider = LocalToolProvider()

    def edit_tool(file_path, old_string, new_string, replace_all=False):
        raise AssertionError("preflight invalid edit must not invoke provider")

    provider.register(
        "edit",
        "Edit a file.",
        {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
                "replace_all": {"type": "boolean"},
            },
            "required": ["file_path", "old_string", "new_string"],
        },
        edit_tool,
        risk=RiskLevel.WRITES_FS,
        preflight=lambda file_path, old_string, new_string, replace_all=False: ToolPreflight(
            tool="edit",
            status="invalid",
            preview=ToolPreview(tool="edit", path=file_path, kind="error", error="expected 1 replacement(s), found 0"),
            message=(
                "Error: update_file could not apply because "
                "old_string not found in file (0 matches). "
                "File was not changed."
            ),
        ),
    )
    provider.register(
        "echo",
        "Echo text.",
        {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        lambda command: command,
    )
    executor = ToolExecutor(
        provider,
        policy=_writes_and_runs_policy(),
        approval_callback=lambda inv: approvals.append(inv) or False,
    )
    run = Run(id="run_m2_preflight_error", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(PreflightErrorBatchLLM()), executor),
        run,
    )

    observations = run.state.steps[2].output.tool_observations
    assert [observation.result.status for observation in observations] == ["error", "ok"]
    assert "File was not changed" in observations[0].result.text
    assert "old_string not found" in observations[0].result.text
    assert observations[1].result.text == "after"
    assert approvals == []
    assert run.state.current_node == "human"


@pytest.mark.asyncio
async def test_m2_auto_edits_approval_mode_auto_approves_filesystem_writes():
    provider = LocalToolProvider()
    provider.register(
        "write_file",
        "Write a file.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
        lambda path, content: f"wrote {path}: {content}",
        risk=RiskLevel.WRITES_FS,
    )
    approvals = []
    executor = ToolExecutor(
        provider,
        policy=_writes_and_runs_policy(approval_mode=ApprovalMode.AUTO_EDITS),
        approval_callback=lambda inv: approvals.append(inv) or False,
    )

    outcome = await executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"path": "x.py", "content": "print(1)"},
            run_id="run-fs-auto",
            node_id="tools",
        )
    )

    assert approvals == []
    assert outcome.result.status == "ok"
    assert outcome.result.text == "wrote x.py: print(1)"
    event_kinds = {event.kind for event in outcome.events}
    assert ToolAuditKind.APPROVAL_REQUIRED not in event_kinds
    policy_event = next(event for event in outcome.events if event.kind == ToolAuditKind.POLICY_DECIDED)
    assert policy_event.payload["auto_approved"] is True
    assert policy_event.payload["approval_mode"] == "auto_edits"


@pytest.mark.asyncio
async def test_m2_auto_edits_approval_mode_still_requires_code_execution_approval():
    approvals = []
    executor = ToolExecutor(
        _provider(),
        policy=_writes_and_runs_policy(approval_mode=ApprovalMode.AUTO_EDITS),
        approval_callback=lambda inv: approvals.append(inv) or False,
    )

    outcome = await executor.execute(
        ToolInvocation(
            tool_name="bash",
            arguments={"command": "echo hi"},
            run_id="run-fs-auto",
            node_id="tools",
        )
    )

    assert [approval.tool_name for approval in approvals] == ["bash"]
    assert approvals[0].risk == RiskLevel.RUNS_CODE
    assert outcome.result.status == "denied"
    event_kinds = {event.kind for event in outcome.events}
    assert ToolAuditKind.APPROVAL_REQUIRED in event_kinds
    policy_event = next(event for event in outcome.events if event.kind == ToolAuditKind.POLICY_DECIDED)
    assert policy_event.payload["auto_approved"] is False
    assert policy_event.payload["approval_mode"] == "auto_edits"


@pytest.mark.asyncio
async def test_m2_approval_denial_without_feedback_stops_graph_after_tool_node():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))

    executor = ToolExecutor(_provider(), policy=_approval_policy(), approval_callback=lambda _inv: False)
    run = Run(id="run_m2_stop", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
    )

    assert run.state.done is True
    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "tools"]
    observation = run.state.steps[-1].output.tool_observations[0]
    assert observation.result.status == "denied"
    assert observation.result.text == "User denied execution of tool 'bash'."


@pytest.mark.asyncio
async def test_m2_approval_feedback_does_not_force_graph_to_continue():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))

    def deny_with_feedback_and_stop(_invocation):
        return ToolApprovalResult(
            approved=False,
            feedback="Explain this to the user.",
            continue_batch=False,
            continue_graph=False,
        )

    executor = ToolExecutor(_provider(), policy=_approval_policy(), approval_callback=deny_with_feedback_and_stop)
    run = Run(id="run_m2_stop_with_feedback", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
    )

    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "tools"]
    observation = run.state.steps[-1].output.tool_observations[0]
    assert "Explain this to the user" in observation.result.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "policy"),
    [
        ("bash", _approval_policy()),
        (
            "echo",
            PolicySet(
                [
                    PolicyRule(
                        decision=PolicyDecision.REQUIRE_APPROVAL,
                        tool_names=frozenset({"echo"}),
                        reason="echo approval",
                        name="echo_approval",
                    )
                ]
            ),
        ),
    ],
)
async def test_m2_tool_approval_cancel_routes_directly_to_human(tool_name, policy):
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    llm = ToolThenFinalLLM(tool_name)

    def cancel_to_human(_invocation):
        return ToolApprovalResult(
            approved=False,
            reason=BASH_APPROVAL_CANCEL_REASON,
            continue_batch=False,
            continue_graph=True,
        )

    executor = ToolExecutor(_provider(), policy=policy, approval_callback=cancel_to_human)
    run = Run(id="run_m2_cancel_to_human", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(llm), executor),
        run,
    )

    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "tools", "human"]
    assert llm.calls == 1
    observation = run.state.steps[2].output.tool_observations[0]
    assert observation.result.status == "denied"
    assert BASH_APPROVAL_CANCEL_REASON in observation.result.text


@pytest.mark.asyncio
async def test_m2_policy_deny_does_not_request_approval_and_replans():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    approvals = []
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"bash"}),
                reason="blocked by policy",
            )
        ]
    )
    executor = ToolExecutor(_provider(), policy=policy, approval_callback=lambda inv: approvals.append(inv) or True)
    run = Run(id="run_m2_policy_deny", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
    )

    assert approvals == []
    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert run.state.steps[-2].output.text == "replanned"
    observation = run.state.steps[2].output.tool_observations[0]
    assert observation.result.status == "denied"


@pytest.mark.asyncio
async def test_m2_policy_deny_can_stop_graph():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"bash"}),
                reason="hard block",
                continue_graph=False,
            )
        ]
    )
    executor = ToolExecutor(_provider(), policy=policy)
    run = Run(id="run_m2_policy_stop", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
    )

    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "tools"]


@pytest.mark.asyncio
async def test_m2_invalid_json_tool_call_emits_failure_event():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "bad args"}))
    executor = ToolExecutor(_provider())
    run = Run(id="run_m2_bad_json", history=history)
    events = []

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(RawToolCallLLM("echo", "{bad json")), executor),
        run,
        on_event=events.append,
    )

    assert EventKind.TOOL_INVOCATION_FAILED in {event.kind for event in events}
    assert EventKind.TOOL_CALL_COMPLETED in {event.kind for event in events}
    observation = run.state.steps[2].output.tool_observations[0]
    assert observation.result.status == "error"
    assert "Invalid JSON" in observation.result.text


@pytest.mark.asyncio
async def test_m2_tool_artifacts_are_stored_and_projected_as_summaries():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "make artifact"}))
    provider = LocalToolProvider()
    artifact = Artifact(name="report.txt", mime_type="text/plain", uri="/tmp/report.txt")
    provider.register(
        "make_artifact",
        "Create an artifact.",
        {"type": "object", "properties": {}, "required": []},
        lambda: artifact,
    )
    executor = ToolExecutor(provider)
    llm = ToolThenFinalLLM("make_artifact", "{}")
    run = Run(id="run_m2_artifact", history=history)
    events = []

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(llm), executor),
        run,
        on_event=events.append,
    )

    artifact_items = list(history.items(kind=HistoryItemKind.ARTIFACT))
    tool_items = list(history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(artifact_items) == 1
    assert artifact_items[0].content == artifact.to_ref()
    assert tool_items[-1].content.result.artifacts == [artifact.to_ref()]
    assert not hasattr(tool_items[-1].content.result.artifacts[0], "content")
    assert run.artifacts.get(artifact.id) == artifact
    projected_tool_result = llm_text(llm.messages_seen[-1][-1])
    assert "Artifacts:" in projected_tool_result
    assert "report.txt" in projected_tool_result
    event_kinds = [event.kind for event in events]
    assert EventKind.POLICY_DECIDED in event_kinds
    assert EventKind.TOOL_INVOCATION_STARTED in event_kinds
    assert EventKind.TOOL_INVOCATION_COMPLETED in event_kinds


class FakeMCPSession:
    def __init__(self):
        self.calls = []

    async def list_tools(self):
        return SimpleNamespace(
            tools=[
                SimpleNamespace(
                    name="calculate",
                    description="Calculate.",
                    inputSchema={
                        "type": "object",
                        "properties": {"expression": {"type": "string"}},
                        "required": ["expression"],
                    },
                )
            ]
        )

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        return SimpleNamespace(content=[SimpleNamespace(text="4")], isError=False)


@pytest.mark.asyncio
async def test_m2_mcp_provider_discovers_tools_and_invokes_session():
    session = FakeMCPSession()
    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="safe",
                command="unused",
                risk_overrides={"calculate": RiskLevel.SAFE},
            )
        ],
    )
    provider._exit_stack = AsyncExitStack()
    provider._sessions["safe"] = session
    await provider._discover_tools(provider.server_configs[0], session)

    definitions = provider.list()
    result = await provider.invoke("calculate", {"expression": "2 + 2"})

    assert definitions[0].name == "calculate"
    assert definitions[0].provider == "mcp"
    assert definitions[0].description == "Calculate."
    assert definitions[0].schema == {
        "type": "object",
        "properties": {"expression": {"type": "string"}},
        "required": ["expression"],
    }
    assert provider.filtered_list(allowlist=["calculate"]) == definitions
    assert provider.filtered_list(exclude=["calculate"]) == []
    assert result.status == "ok"
    assert result.text == "4"
    assert session.calls == [("calculate", {"expression": "2 + 2"})]


def test_m2_mcp_provider_requires_connect_before_use():
    provider = MCPToolProvider([{"name": "safe", "command": "unused"}])

    with pytest.raises(RuntimeError, match="connect"):
        provider.list()


def test_m2_mcp_server_config_from_mapping_ignores_unknown_fields():
    config = MCPServerConfig.from_mapping(
        {
            "name": "bash",
            "command": "python",
            "minimal_env": True,
            "env_allow": ["FOO", "BAR"],
        }
    )

    assert config.name == "bash"
    assert config.command == "python"


@pytest.mark.parametrize(
    ("legacy_name", "replacement"),
    [
        ("metadata", "provider_metadata"),
        ("tool_metadata_overrides", "tool_provider_metadata_overrides"),
    ],
)
def test_m2_mcp_server_config_from_mapping_rejects_legacy_metadata_fields(
    legacy_name: str,
    replacement: str,
):
    with pytest.raises(ValueError, match=f"{legacy_name}.*{replacement}"):
        MCPServerConfig.from_mapping(
            {
                "name": "bash",
                "command": "python",
                legacy_name: {},
            }
        )


def test_m2_mcp_server_config_from_mapping_allows_http_without_command():
    config = MCPServerConfig.from_mapping(
        {
            "name": "remote-filesystem",
            "transport": "streamable-http",
            "url": "http://127.0.0.1:8081/mcp",
        }
    )

    assert config.command == ""
    assert config.transport == "streamable-http"
    assert config.url == "http://127.0.0.1:8081/mcp"


def test_m2_mcp_server_config_from_mapping_allows_sse_without_command():
    config = MCPServerConfig.from_mapping(
        {
            "name": "remote-bash",
            "transport": "sse",
            "url": "http://127.0.0.1:9020/sse",
        }
    )

    assert config.command == ""
    assert config.transport == "sse"
    assert config.url == "http://127.0.0.1:9020/sse"
    assert config.trust_env is False


def test_m2_mcp_server_config_from_mapping_rejects_non_bool_trust_env():
    with pytest.raises(ValueError, match="trust_env"):
        MCPServerConfig.from_mapping(
            {
                "name": "remote-bash",
                "transport": "sse",
                "url": "http://127.0.0.1:9020/sse",
                "trust_env": "false",
            }
        )


@pytest.mark.asyncio
async def test_m2_mcp_provider_uses_server_default_risk_for_discovered_tools():
    session = FakeMCPSession()
    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote",
                command="unused",
                default_risk=RiskLevel.RUNS_CODE,
            )
        ],
    )
    provider._exit_stack = AsyncExitStack()
    provider._sessions["remote"] = session

    await provider._discover_tools(provider.server_configs[0], session)

    assert provider.list()[0].risk == RiskLevel.RUNS_CODE


@pytest.mark.asyncio
async def test_m2_mcp_provider_uses_provider_default_risk_when_server_default_is_unset():
    session = FakeMCPSession()
    provider = MCPToolProvider(
        [MCPServerConfig(name="remote", command="unused")],
        default_risk=RiskLevel.DANGEROUS,
    )
    provider._exit_stack = AsyncExitStack()
    provider._sessions["remote"] = session

    await provider._discover_tools(provider.server_configs[0], session)

    assert provider.list()[0].risk == RiskLevel.DANGEROUS


@pytest.mark.asyncio
async def test_m2_mcp_provider_risk_overrides_server_default_risk():
    session = FakeMCPSession()
    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote",
                command="unused",
                default_risk=RiskLevel.DANGEROUS,
                risk_overrides={"calculate": RiskLevel.SAFE},
            )
        ],
    )
    provider._exit_stack = AsyncExitStack()
    provider._sessions["remote"] = session

    await provider._discover_tools(provider.server_configs[0], session)

    assert provider.list()[0].risk == RiskLevel.SAFE


@pytest.mark.asyncio
async def test_m2_mcp_provider_rejects_duplicate_discovered_tool_names():
    provider = MCPToolProvider(
        [
            MCPServerConfig(name="first", command="unused"),
            MCPServerConfig(name="second", command="unused"),
        ],
    )
    provider._exit_stack = AsyncExitStack()

    await provider._discover_tools(provider.server_configs[0], FakeMCPSession())

    with pytest.raises(RuntimeError, match="Duplicate MCP tool name 'calculate'.*'first'.*'second'"):
        await provider._discover_tools(provider.server_configs[1], FakeMCPSession())


@pytest.mark.asyncio
async def test_m2_mcp_provider_connect_discovers_tools_and_closes(monkeypatch):
    captured = {}
    closed = {"stdio": False, "session": False}

    class FakeStdioContext:
        async def __aenter__(self):
            return "read", "write"

        async def __aexit__(self, exc_type, exc, tb):
            closed["stdio"] = True

    class FakeClientSession:
        def __init__(self, read, write):
            captured["session_args"] = (read, write)
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            closed["session"] = True

        async def initialize(self):
            captured["initialized"] = True

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="calculate",
                        description="Calculate.",
                        inputSchema={"type": "object", "properties": {}},
                    )
                ]
            )

        async def call_tool(self, name: str, arguments: dict):
            self.calls.append((name, arguments))
            return SimpleNamespace(content=[SimpleNamespace(text="ok")], isError=False)

    def fake_stdio_client(params):
        captured["params"] = params
        return FakeStdioContext()

    monkeypatch.setattr("austere.core.tools.providers.mcp.stdio_client", fake_stdio_client)
    monkeypatch.setattr("austere.core.tools.providers.mcp.ClientSession", FakeClientSession)

    provider = MCPToolProvider([MCPServerConfig(name="safe", command="python", args=["-m", "server"])])
    await provider.connect()

    assert provider.list()[0].name == "calculate"
    assert captured["params"].command == "python"
    assert captured["session_args"] == ("read", "write")
    assert captured["initialized"] is True
    result = await provider.invoke("calculate", {})
    assert result.status == "ok"

    await provider.close()
    assert closed == {"stdio": True, "session": True}


@pytest.mark.asyncio
async def test_m2_mcp_provider_connects_to_sse_server_and_discovers_tools(monkeypatch):
    captured = {}
    closed = {"sse": False, "session": False}

    class FakeSSEContext:
        async def __aenter__(self):
            return "sse-read", "sse-write"

        async def __aexit__(self, exc_type, exc, tb):
            closed["sse"] = True

    class FakeClientSession:
        def __init__(self, read, write):
            captured["session_args"] = (read, write)
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            closed["session"] = True

        async def initialize(self):
            captured["initialized"] = True

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="execute_command",
                        description="Execute command.",
                        inputSchema={"type": "object", "properties": {"command": {"type": "string"}}},
                    )
                ]
            )

        async def call_tool(self, name: str, arguments: dict):
            self.calls.append((name, arguments))
            return SimpleNamespace(content=[SimpleNamespace(text="remote-ok")], isError=False)

    def fake_sse_client(url, *, headers=None, httpx_client_factory=None):
        captured["sse_args"] = (url, headers)
        captured["httpx_client_factory"] = httpx_client_factory
        return FakeSSEContext()

    monkeypatch.setattr("austere.core.tools.providers.mcp.sse_client", fake_sse_client)
    monkeypatch.setattr("austere.core.tools.providers.mcp.ClientSession", FakeClientSession)

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-bash",
                transport="sse",
                url="http://127.0.0.1:9020/sse",
                headers={"Authorization": "Bearer test"},
                default_risk=RiskLevel.RUNS_CODE,
            )
        ]
    )
    await provider.connect()

    definitions = provider.list()
    assert definitions[0].name == "execute_command"
    assert definitions[0].risk == RiskLevel.RUNS_CODE
    assert captured["sse_args"] == ("http://127.0.0.1:9020/sse", {"Authorization": "Bearer test"})
    assert captured["session_args"] == ("sse-read", "sse-write")
    assert captured["initialized"] is True
    client = captured["httpx_client_factory"](headers={"Authorization": "Bearer test"})
    try:
        assert client.trust_env is False
    finally:
        await client.aclose()
    result = await provider.invoke("execute_command", {"command": "echo ok"})
    assert result.status == "ok"
    assert result.text == "remote-ok"

    await provider.close()
    assert closed == {"sse": True, "session": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "message"),
    [
        (
            ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ConnectError("refused")]),
            "Cannot reach MCP server 'remote-bash'",
        ),
        (
            ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ReadTimeout("timed out")]),
            "Timed out connecting to MCP server 'remote-bash'",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [
                    httpx.HTTPStatusError(
                        "Unauthorized",
                        request=httpx.Request("GET", "http://127.0.0.1:9020/sse"),
                        response=httpx.Response(
                            401,
                            request=httpx.Request("GET", "http://127.0.0.1:9020/sse"),
                        ),
                    )
                ],
            ),
            "requires authentication",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [
                    httpx.HTTPStatusError(
                        "Bad Gateway",
                        request=httpx.Request("GET", "http://127.0.0.1:9020/sse"),
                        response=httpx.Response(
                            502,
                            request=httpx.Request("GET", "http://127.0.0.1:9020/sse"),
                        ),
                    )
                ],
            ),
            "returned HTTP 502",
        ),
    ],
)
async def test_m2_mcp_provider_normalizes_sse_connect_errors(monkeypatch, exc, message):
    class FailingSSEContext:
        async def __aenter__(self):
            raise exc

        async def __aexit__(self, exc_type, exc, tb):
            return None

    monkeypatch.setattr(
        "austere.core.tools.providers.mcp.sse_client",
        lambda *args, **kwargs: FailingSSEContext(),
    )

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-bash",
                transport="sse",
                url="http://127.0.0.1:9020/sse",
            )
        ]
    )

    with pytest.raises(RuntimeError, match=message):
        await provider.connect()

    assert provider.connected is False


@pytest.mark.asyncio
async def test_m2_mcp_provider_streamable_http_honors_trust_env(monkeypatch):
    captured = {}

    class FailingHTTPContext:
        async def __aenter__(self):
            raise ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ConnectError("refused")])

        async def __aexit__(self, exc_type, exc, tb):
            return None

    def fake_streamable_http_client(url, *, http_client=None):
        captured["url"] = url
        captured["trust_env"] = http_client.trust_env
        return FailingHTTPContext()

    monkeypatch.setattr(
        "austere.core.tools.providers.mcp.streamable_http_client",
        fake_streamable_http_client,
    )

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-filesystem",
                transport="streamable-http",
                url="http://127.0.0.1:59999/mcp",
                trust_env=True,
            )
        ]
    )

    with pytest.raises(RuntimeError, match="Cannot reach MCP server 'remote-filesystem'"):
        await provider.connect()

    assert captured == {
        "url": "http://127.0.0.1:59999/mcp",
        "trust_env": True,
    }


@pytest.mark.asyncio
async def test_m2_mcp_provider_unwraps_http_connect_error_from_exception_group(monkeypatch):
    class FailingHTTPContext:
        async def __aenter__(self):
            raise ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ConnectError("refused")])

        async def __aexit__(self, exc_type, exc, tb):
            return None

    monkeypatch.setattr(
        "austere.core.tools.providers.mcp.streamable_http_client",
        lambda *args, **kwargs: FailingHTTPContext(),
    )

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-filesystem",
                transport="streamable-http",
                url="http://127.0.0.1:59999/mcp",
            )
        ]
    )

    with pytest.raises(RuntimeError, match="Cannot reach MCP server 'remote-filesystem'"):
        await provider.connect()

    assert provider.connected is False


@pytest.mark.asyncio
async def test_m2_mcp_provider_unwraps_http_timeout_from_exception_group(monkeypatch):
    class FailingHTTPContext:
        async def __aenter__(self):
            raise ExceptionGroup("unhandled errors in a TaskGroup", [httpx.ReadTimeout("timed out")])

        async def __aexit__(self, exc_type, exc, tb):
            return None

    monkeypatch.setattr(
        "austere.core.tools.providers.mcp.streamable_http_client",
        lambda *args, **kwargs: FailingHTTPContext(),
    )

    provider = MCPToolProvider(
        [
            MCPServerConfig(
                name="remote-filesystem",
                transport="streamable-http",
                url="http://127.0.0.1:59999/mcp",
            )
        ]
    )

    with pytest.raises(RuntimeError, match="Timed out connecting to MCP server 'remote-filesystem'"):
        await provider.connect()

    assert provider.connected is False


@pytest.mark.asyncio
async def test_m2_mcp_provider_close_resets_state_even_when_aclose_raises():
    provider = MCPToolProvider([MCPServerConfig(name="safe", command="python")])

    class FailingStack:
        async def aclose(self):
            raise RuntimeError("boom")

    provider._exit_stack = FailingStack()
    provider._sessions["safe"] = object()
    provider._tool_map["t"] = "safe"
    provider._definitions["t"] = ToolDefinition(name="t", description="", schema={})

    with pytest.raises(RuntimeError, match="boom"):
        await provider.close()

    assert provider._exit_stack is None
    assert provider._sessions == {}
    assert provider._tool_map == {}
    assert provider._definitions == {}

    # Second close on a now-reset provider is a no-op (not a double exception).
    await provider.close()


def test_m2_load_mcp_server_configs_loads_multiple_servers_with_independent_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_FS_TOKEN", "fs-token")
    monkeypatch.setenv("MCP_BASH_TOKEN", "bash-token")
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "filesystem",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8081/mcp",
                        "default_risk": "writes_fs",
                        "auth": {"type": "bearer", "token_env": "MCP_FS_TOKEN"},
                    },
                    {
                        "name": "bash",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8082/mcp",
                        "default_risk": "runs_code",
                        "auth": {"type": "bearer", "token_env": "MCP_BASH_TOKEN"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert [config.name for config in configs] == ["filesystem", "bash"]
    assert [config.headers for config in configs] == [
        {"Authorization": "Bearer fs-token"},
        {"Authorization": "Bearer bash-token"},
    ]
    assert configs[0].default_risk == RiskLevel.WRITES_FS
    assert configs[1].default_risk == RiskLevel.RUNS_CODE


def test_m2_load_mcp_server_configs_loads_sse_server_with_bearer_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_BASH_TOKEN", "bash-token")
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "remote-bash",
                        "transport": "sse",
                        "url": "http://127.0.0.1:9020/sse",
                        "default_risk": "runs_code",
                        "trust_env": True,
                        "auth": {"type": "bearer", "token_env": "MCP_BASH_TOKEN"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert configs[0].name == "remote-bash"
    assert configs[0].transport == "sse"
    assert configs[0].url == "http://127.0.0.1:9020/sse"
    assert configs[0].headers == {"Authorization": "Bearer bash-token"}
    assert configs[0].default_risk == RiskLevel.RUNS_CODE
    assert configs[0].trust_env is True


def test_m2_load_mcp_server_configs_loads_mixed_stdio_and_http(monkeypatch, tmp_path):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "safe",
                        "transport": "stdio",
                        "command": "python",
                        "args": ["-m", "example_mcp_server"],
                        "default_risk": "safe",
                        "env": {"TAVILY_API_KEY": "${TAVILY_API_KEY}", "OMITTED": "${MISSING_VAR}"},
                        "risk_overrides": {"web_search": "network", "web_fetch": "network"},
                    },
                    {
                        "name": "remote",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8083/mcp",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert configs[0].transport == "stdio"
    assert configs[0].env == {"TAVILY_API_KEY": "tvly-test"}
    assert configs[0].risk_overrides["web_search"] == RiskLevel.NETWORK
    assert configs[0].risk_overrides["web_fetch"] == RiskLevel.NETWORK
    assert configs[1].transport == "streamable-http"
    assert configs[1].default_risk == RiskLevel.DANGEROUS


def test_m2_load_mcp_server_configs_expands_current_python_placeholder(tmp_path):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "safe",
                        "transport": "stdio",
                        "command": "${AUSTERE_PYTHON}",
                        "args": ["-m", "example_mcp_server"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert configs[0].command
    assert configs[0].command.endswith("python") or "python" in configs[0].command


def test_m2_load_mcp_server_configs_expands_scalar_env_placeholders(monkeypatch, tmp_path):
    monkeypatch.setenv("REMOTE_MCP_URL", "http://127.0.0.1:8081/mcp")
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "remote",
                        "transport": "streamable-http",
                        "url": "${REMOTE_MCP_URL}",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    configs = load_mcp_server_configs(config_path)

    assert configs[0].url == "http://127.0.0.1:8081/mcp"


def test_m2_load_mcp_server_configs_rejects_missing_scalar_env_placeholder(tmp_path):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "remote",
                        "transport": "streamable-http",
                        "url": "${MISSING_REMOTE_MCP_URL}",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="MISSING_REMOTE_MCP_URL"):
        load_mcp_server_configs(config_path)


def test_m2_load_mcp_server_configs_requires_json_file(tmp_path):
    config_path = tmp_path / "mcp.servers.toml"
    config_path.write_text("", encoding="utf-8")

    with pytest.raises(ValueError, match="JSON"):
        load_mcp_server_configs(config_path)


def test_m2_load_mcp_server_configs_rejects_missing_auth_env(monkeypatch, tmp_path):
    monkeypatch.delenv("MCP_FS_TOKEN", raising=False)
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "filesystem",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8081/mcp",
                        "auth": {"type": "bearer", "token_env": "MCP_FS_TOKEN"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="MCP_FS_TOKEN"):
        load_mcp_server_configs(config_path)


def test_m2_load_mcp_server_configs_rejects_duplicate_server_names(tmp_path):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {"name": "remote", "transport": "streamable-http", "url": "http://127.0.0.1:8081/mcp"},
                    {"name": "remote", "transport": "streamable-http", "url": "http://127.0.0.1:8082/mcp"},
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Duplicate MCP server name"):
        load_mcp_server_configs(config_path)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"servers": []},
        {"servers": "remote"},
    ],
)
def test_m2_load_mcp_server_configs_requires_non_empty_servers_list(tmp_path, payload):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="servers"):
        load_mcp_server_configs(config_path)


def test_m2_load_mcp_server_configs_rejects_unsupported_auth_type(tmp_path):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "remote",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8081/mcp",
                        "auth": {"type": "basic", "token_env": "MCP_TOKEN"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="unsupported auth.type"):
        load_mcp_server_configs(config_path)


@pytest.mark.parametrize(
    ("server", "error"),
    [
        ({"name": "remote", "transport": "websocket", "url": "http://127.0.0.1:8081/mcp"}, "unsupported transport"),
        ({"name": "safe", "transport": "stdio"}, "must define 'command'"),
        ({"name": "remote", "transport": "streamable-http"}, "must define 'url'"),
        ({"name": "remote", "transport": "sse"}, "must define 'url'"),
        (
            {"name": "remote", "transport": "sse", "url": "http://127.0.0.1:9020/sse", "trust_env": "false"},
            "trust_env",
        ),
    ],
)
def test_m2_load_mcp_server_configs_validates_server_shape(tmp_path, server, error):
    config_path = tmp_path / "mcp.servers.json"
    config_path.write_text(json.dumps({"servers": [server]}), encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        load_mcp_server_configs(config_path)


def test_m2_in_memory_artifact_store_preserves_insertion_order():
    store = InMemoryArtifactStore()
    first = Artifact(name="first.txt")
    second = Artifact(name="second.txt")

    store.put(first)
    store.put(second)

    assert store.get(first.id) == first
    assert store.ref(first.id) == first.to_ref()
    assert store.list() == [first, second]


def test_m2_artifact_ref_keeps_large_content_out_of_memory_items():
    artifact = Artifact(name="large.txt", content="x" * 10_000)
    ref = artifact.to_ref()

    assert isinstance(ref, ArtifactRef)
    assert ref.id == artifact.id
    assert not hasattr(ref, "content")


@pytest.mark.asyncio
async def test_executor_carries_display_diff_on_completed_event():
    # The diff-less update_file result carries its diff on result.display_diff;
    # the executor mirrors it onto the completed event so live/replay render it.
    diff = "--- x.py\n+++ x.py\n@@ -1 +1 @@\n-old\n+new"
    provider = LocalToolProvider()
    provider.register(
        "update_file",
        "Update.",
        {"type": "object", "properties": {}},
        lambda: ToolResult(status="ok", text="Successfully updated x.py: 3 -> 3 chars", display_diff=diff),
    )
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="update_file",
        arguments={},
        run_id="run_update",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    events: list = []

    outcome = await executor.execute(invocation, invocation_id="invocation_1", audit=events.append)

    assert outcome.result.text == "Successfully updated x.py: 3 -> 3 chars"
    completed = [event for event in events if event.kind == ToolAuditKind.TOOL_CALL_COMPLETED]
    assert len(completed) == 1
    assert completed[0].payload["display_diff"] == diff
    assert "---" not in completed[0].payload["text"]


def _foreground_invocation(command: str = "npm i") -> ToolInvocation:
    return ToolInvocation(
        tool_name="bash",
        arguments={"command": command},
        run_id="r",
        node_id="tools",
        output_handling=ToolOutputHandling(OutputPersistenceKind.FOREGROUND),
    )


def test_result_preparer_preserves_sandbox_denial_hint_across_truncation():
    # Real providers use preserve_full_output=True, so the runner does NOT
    # truncate — the >50k output with its trailing sandbox-denial hint reaches
    # ToolResultPreparer, whose head-truncation would otherwise drop the hint
    # (and the marker) exactly when the model most needs the guidance.
    from austere.core.tools.flow.result_preparer import ToolResultPreparer
    from austere.core.tools.implementations.shell.runner import SANDBOX_DENIAL_DATA_KEY, SANDBOX_DENIAL_HINT

    big_output = "npm error EACCES\n" * 4000  # > 50k
    text = big_output + "[exit code: 1]\n" + SANDBOX_DENIAL_HINT
    result = ToolResult(status="ok", text=text, exit_code=1, data={SANDBOX_DENIAL_DATA_KEY: True})

    context_result, journal_result = ToolResultPreparer(output_store=None).prepare(
        _foreground_invocation(), result, invocation_id="inv1"
    )

    # Head-truncated, but the hint survived at the tail of both projections.
    assert "[output truncated for context at 50000 chars" in context_result.text
    assert context_result.text.rstrip().endswith(SANDBOX_DENIAL_HINT)
    assert journal_result.text.rstrip().endswith(SANDBOX_DENIAL_HINT)
    # The machine-readable audit marker survives on the JOURNAL projection (the
    # context projection drops data as usual — the LLM projection never reads it).
    assert journal_result.data == {SANDBOX_DENIAL_DATA_KEY: True}
    assert context_result.data is None


def test_result_preparer_does_not_add_hint_without_denial_marker():
    from austere.core.tools.flow.result_preparer import ToolResultPreparer
    from austere.core.tools.implementations.shell.runner import SANDBOX_DENIAL_HINT

    result = ToolResult(status="ok", text="line\n" * 15000, exit_code=0)  # > 50k, no marker

    context_result, _ = ToolResultPreparer(output_store=None).prepare(
        _foreground_invocation(), result, invocation_id="inv1"
    )

    assert "[output truncated for context at 50000 chars" in context_result.text
    assert SANDBOX_DENIAL_HINT not in context_result.text


# ---------------------------------------------------------------------------
# subagent answer resources (austere://subagent/)


def test_subagent_resource_resolver_resolves_readonly_answers(tmp_path):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    store = SubagentOutputStore(tmp_path / "runs")
    current_run = {"id": "run_resources"}
    answer = store.write_text(current_run["id"], "aaaabbbbcccc", "paths.py:88 resolves\n")
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: current_run["id"],
        subagent_output_store=store,
    )

    resolved = resolver.resolve("austere://subagent/aaaabbbbcccc.md", ResourceCapability.READ_TEXT)
    grep = resolver.resolve("austere://subagent/aaaabbbbcccc.md", ResourceCapability.SEARCH_TEXT)
    root = resolver.resolve("austere://subagent/", ResourceCapability.LIST)
    root_grep = resolver.resolve("austere://subagent/", ResourceCapability.SEARCH_TEXT)

    assert resolved.path == answer
    assert resolved.readonly is True
    assert grep.path == answer
    assert root.path == store.output_dir(current_run["id"])
    assert root_grep.readonly is True
    assert resolver.display_uri_for_path(answer) == "austere://subagent/aaaabbbbcccc.md"
    # 无扩展名的 task id 归一化到 .md。
    bare = resolver.resolve("austere://subagent/aaaabbbbcccc", ResourceCapability.READ_TEXT)
    assert bare.path == answer


@pytest.mark.parametrize(
    "uri, capability",
    [
        ("austere://subagent/", ResourceCapability.READ_TEXT),
        ("austere://subagent/a.md?x=1", ResourceCapability.READ_TEXT),
        ("austere://subagent/../a.md", ResourceCapability.READ_TEXT),
        ("austere://subagent/a/b.md", ResourceCapability.READ_TEXT),
        ("austere://subagent/UPPER.md", ResourceCapability.READ_TEXT),
        # 只读命名空间:唯一写入方是 registry 的完成路径。
        ("austere://subagent/a.md", ResourceCapability.WRITE_TEXT),
        ("austere://subagent/", ResourceCapability.WRITE_TEXT),
    ],
)
def test_subagent_resource_resolver_rejects_invalid_names_and_writes(tmp_path, uri, capability):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=ToolOutputStore(tmp_path / "runs"),
        current_run_id=lambda: "run_resources",
        subagent_output_store=SubagentOutputStore(tmp_path / "runs"),
    )

    with pytest.raises(ResourceError):
        resolver.resolve(uri, capability)


def test_subagent_output_store_memory_mode_uses_temp_root(tmp_path):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    store = SubagentOutputStore(None)
    # 读不落地:没写过就查询绝不物化临时目录。
    assert store.read_text("run_x", "aaaabbbbcccc.md") is None
    assert store.list_names("run_x") == []

    path = store.write_text("run_x", "aaaabbbbcccc", "answer body")
    assert path.is_file()
    assert store.read_text("run_x", "aaaabbbbcccc.md") == "answer body"
    assert store.list_names("run_x") == ["aaaabbbbcccc.md"]
    assert (tmp_path / "runs").exists() is False
