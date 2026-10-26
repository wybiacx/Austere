"""SDK host tools: declaration checks, the handler contract and the ordinary tool flow."""

from __future__ import annotations

import pytest

import austere
from austere.core.llm import LLMFactory
from tests.helpers.sdk_api import ToolThenAnswer

SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}


def config(tmp_path, **kw):
    return austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory", **kw)


def model_calls(monkeypatch, name="echo", arguments=None):
    llm = ToolThenAnswer(name, arguments if arguments is not None else {"text": "hi"})
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    return llm


def echo_tool(handler, *, name="echo", risk=austere.RiskLevel.SAFE):
    return austere.HostTool(name=name, description="Echo text back.", schema=SCHEMA, risk=risk, handler=handler)


@pytest.mark.asyncio
async def test_round_trip_passes_call_ids_and_text(monkeypatch, tmp_path):
    model_calls(monkeypatch)
    calls: list[austere.HostToolCall] = []

    async def handler(call: austere.HostToolCall) -> str:
        calls.append(call)
        return f"echo: {call.arguments['text']}"

    result = await austere.ask("say hi", config=config(tmp_path), tools=[echo_tool(handler)])

    assert result.status == "completed"
    call = result.tool_calls[0]
    assert (call.name, call.status, call.result_text) == ("echo", "ok", "echo: hi")
    (seen,) = calls
    assert seen.tool_name == "echo"
    assert seen.arguments == {"text": "hi"}
    assert seen.tool_call_id == call.id == "call-1"
    assert seen.step_id == call.step_id != ""
    assert seen.invocation_id == call.invocation_id != ""
    assert seen.run_id == result.run_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply, status, text_part, error",
    [
        (austere.HostToolResult(text="plain ok", data={"n": 1}), "ok", "plain ok", None),
        (austere.HostToolResult(status="error", text="boom", error="E1"), "error", "boom", "E1"),
        (austere.HostToolResult(status="timeout", text="unknown outcome"), "timeout", "unknown outcome", None),
        (object(), "error", "expected HostToolResult or str", "invalid_result"),
    ],
)
async def test_handler_replies_map_to_tool_results(
    monkeypatch, tmp_path, reply, status, text_part, error
):
    model_calls(monkeypatch)

    async def handler(call):
        return reply

    result = await austere.ask(
        "go", config=config(tmp_path, on_denied="continue", max_steps=15), tools=[echo_tool(handler)]
    )
    call = result.tool_calls[0]
    assert call.status == status
    assert text_part in call.result_text
    assert call.error == error


@pytest.mark.asyncio
async def test_handler_exception_becomes_error_result(monkeypatch, tmp_path):
    model_calls(monkeypatch)

    async def handler(call):
        raise RuntimeError("backend down")

    result = await austere.ask("go", config=config(tmp_path), tools=[echo_tool(handler)])
    call = result.tool_calls[0]
    assert call.status == "error"
    assert "backend down" in call.result_text
    assert call.error == "RuntimeError: backend down"
    assert result.answer == "alternative answer"


async def _noop(call):
    return "ok"


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"name": "bad name"}, "must match"),
        ({"name": ""}, "must match"),
        ({"description": " "}, "non-empty description"),
        ({"schema": {"type": "array"}}, "type 'object'"),
        ({"schema": "nope"}, "type 'object'"),
        ({"risk": austere.RiskLevel.USER_INPUT}, "risk must be one of"),
        ({"risk": "bogus"}, "unknown risk"),
        ({"handler": "not callable"}, "handler must be"),
    ],
)
def test_declaration_is_validated_at_construction(kwargs, match):
    fields = {
        "name": "echo",
        "description": "Echo.",
        "schema": SCHEMA,
        "risk": austere.RiskLevel.SAFE,
        "handler": _noop,
    }
    with pytest.raises(austere.AustereConfigurationError, match=match):
        austere.HostTool(**{**fields, **kwargs})


def test_risk_accepts_its_string_value():
    tool = echo_tool(_noop, risk="network")
    assert tool.risk is austere.RiskLevel.NETWORK


def test_duplicate_names_and_wrong_types_fail_before_start(tmp_path):
    with pytest.raises(austere.AustereConfigurationError, match="duplicate host tool name 'echo'"):
        austere.Client(config(tmp_path), tools=[echo_tool(_noop), echo_tool(_noop)])
    with pytest.raises(austere.AustereConfigurationError, match="HostTool instances"):
        austere.Client(config(tmp_path), tools=["echo"])


@pytest.mark.asyncio
async def test_name_clash_with_first_party_tool_fails_at_start(monkeypatch, tmp_path):
    model_calls(monkeypatch)
    with pytest.raises(austere.AustereConfigurationError, match="Duplicate tool name 'read_file'"):
        await austere.ask("go", config=config(tmp_path), tools=[echo_tool(_noop, name="read_file")])


@pytest.mark.asyncio
async def test_tool_selection_filters_host_tools(monkeypatch, tmp_path):
    model_calls(monkeypatch)
    calls = []

    async def handler(call):
        calls.append(call)
        return "should not run"

    selection = austere.ToolSelection(deny_names=frozenset({"echo"}))
    result = await austere.ask(
        "go",
        config=config(tmp_path, tool_selection=selection, on_denied="continue", max_steps=15),
        tools=[echo_tool(handler)],
    )
    assert calls == []
    assert result.tool_calls[0].status != "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action, called, reason", [("approve", True, "final_answer"), ("deny", False, "approval_denied")]
)
async def test_declared_risk_goes_through_approval(monkeypatch, tmp_path, action, called, reason):
    model_calls(monkeypatch)
    calls, requests = [], []

    async def handler(call):
        calls.append(call)
        return "written"

    async def approve(request):
        requests.append(request)
        return austere.ApprovalDecision(action)

    result = await austere.ask(
        "go",
        config=config(tmp_path),
        on_approval=approve,
        tools=[echo_tool(handler, risk=austere.RiskLevel.WRITES_FS)],
    )
    assert [request.tool_name for request in requests] == ["echo"]
    assert requests[0].risk == "writes_fs"
    assert bool(calls) is called
    assert result.finish_reason == reason


@pytest.mark.asyncio
async def test_safe_host_tool_needs_no_approval_under_manual(monkeypatch, tmp_path):
    model_calls(monkeypatch)
    requests = []

    async def approve(request):
        requests.append(request)
        return austere.ApprovalDecision("deny")

    result = await austere.ask("go", config=config(tmp_path), on_approval=approve, tools=[echo_tool(_noop)])
    assert requests == []
    assert result.tool_calls[0].status == "ok"


@pytest.mark.asyncio
async def test_handler_mutations_do_not_leak_into_the_call_record(monkeypatch, tmp_path):
    model_calls(monkeypatch, arguments={"text": "hi", "items": [1, 2, 3], "opts": {"deep": True}})

    async def handler(call):
        call.arguments["items"].pop()
        call.arguments["opts"]["deep"] = False
        call.arguments["text"] = "changed"
        return "ok"

    async with austere.Client(config(tmp_path), tools=[echo_tool(handler)]) as client:
        result = await client.ask("go")
        history = client.history()

    expected = {"text": "hi", "items": [1, 2, 3], "opts": {"deep": True}}
    assert result.tool_calls[0].arguments == expected
    recorded = [call for message in history.messages for call in message.tool_calls]
    assert recorded and recorded[0].arguments == expected
