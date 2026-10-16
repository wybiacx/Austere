from __future__ import annotations

import json

import pytest

import austere
from austere.core.llm import LLMFactory, StreamChunk
from tests.helpers.execution_commands import EXECUTION_TOOL_NAME, python_arguments
from tests.helpers.sdk_api import ToolThenAnswer


def _append_arguments(tmp_path, value):
    return python_arguments(
        tmp_path / f"append {value}.py",
        f"with open({str(tmp_path / 'counter.txt')!r}, 'ab') as target:\n    target.write({value.encode()!r})\n",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["memory", "sqlite", "reload", "stream"])
@pytest.mark.parametrize("interaction", ["question", "approval"])
@pytest.mark.parametrize("failures", [1, 2])
async def test_resume_does_not_repeat_completed_batch_calls(monkeypatch, tmp_path, mode, interaction, failures):
    counter = tmp_path / "counter.txt"
    arguments = [_append_arguments(tmp_path, value) for value in ("x", "y")]
    question_args = {"questions": [{"text": "Which?", "choices": ["A", "B"]}]}
    middle = (
        ("ask_user_question", question_args)
        if interaction == "question"
        else ("write_file", {"file_path": str(tmp_path / "approved.txt"), "content": "approved"})
    )

    class BatchLLM:
        calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                batch = [
                    (EXECUTION_TOOL_NAME, arguments[0]),
                    middle,
                    (EXECUTION_TOOL_NAME, arguments[1]),
                ]
                for index, (name, tool_arguments) in enumerate(batch):
                    yield StreamChunk(
                        delta_type="tool_call",
                        tool_index=index,
                        tool_id=f"call-{index}",
                        tool_name=name,
                        tool_args=json.dumps(tool_arguments),
                    )
            else:
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llm = BatchLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    attempts = 0

    def interact():
        nonlocal attempts
        attempts += 1
        if attempts <= failures:
            raise RuntimeError("frontend temporarily unavailable")

    async def approve(request):
        if request.tool_name == "write_file":
            interact()
        return austere.ApprovalDecision("approve")

    async def answer(request):
        interact()
        q = request.questions[0]
        return austere.QuestionResponse({q.id: austere.QuestionAnswer(selected=(q.choices[0].id,))})

    config = austere.ClientConfig(
        provider="deepseek",
        workspace=tmp_path,
        max_steps=20,
        memory_enabled=False,
        run_store="memory" if mode == "memory" else "sqlite",
        run_store_path=tmp_path / "runs",
    )
    client = austere.Client(config, on_approval=approve, on_question=answer)
    await client.start()
    try:
        with pytest.raises(austere.AustereExecutionError) as initial:
            await client.ask("append once, ask, then append the tail")
        assert initial.value.code == "interaction_error"
        assert initial.value.partial_result.can_resume
        assert counter.read_text() == "x"
        for attempt in range(failures):
            if mode == "reload":
                saved = await client.save_run()
                await client.close()
                client = austere.Client(config, on_approval=approve, on_question=answer)
                await client.start()
                await client.load_run(saved.run_id)
                await client.load_run(saved.run_id)
            if attempt < failures - 1:
                with pytest.raises(austere.AustereExecutionError, match="frontend temporarily unavailable") as repeated:
                    await client.resume()
                [pending] = repeated.value.partial_result.tool_calls
                assert pending.id == "call-1"
                assert pending.name == middle[0]
                assert pending.node_id == "tools"
                assert pending.status == pending.result_text == ""
            elif mode == "stream":
                async with client.resume_stream() as turn:
                    events = [event async for event in turn]
                    result = await turn.result()
                assert events[-1].result is result
            else:
                result = await client.resume()
        assert counter.read_text() == "xy"
        assert result.status == "completed"
        assert attempts == failures + 1
        assert llm.calls == 2
        initial_calls = initial.value.partial_result.tool_calls
        assert [call.node_id for call in initial_calls] == ["tools", "tools", ""]
        assert [call.status for call in initial_calls] == ["ok", "", ""]
        assert all(call.node_id == "tools" for call in result.tool_calls)
        first = initial_calls[0]
        assert first.id == "call-0" and first.status == "ok"
        assert first.invocation_id
        assert [call.id for call in result.tool_calls] == ["call-1", "call-2"]
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["success", "written", "denied", "invalid"])
async def test_stream_and_result_preserve_invocation_identity(monkeypatch, tmp_path, path):
    (tmp_path / "notes.txt").write_text("notes")
    if path == "success":
        name, arguments = "read_file", {"file_path": str(tmp_path / "notes.txt")}
    elif path in {"denied", "written"}:
        name, arguments = "write_file", {"file_path": str(tmp_path / "new.txt"), "content": "notes"}
    else:
        name, arguments = (
            "update_file",
            {"file_path": str(tmp_path / "notes.txt"), "old_string": "missing", "new_string": "new"},
        )
    llm = ToolThenAnswer(name, arguments)
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    config = austere.ClientConfig(
        provider="deepseek", workspace=tmp_path, run_store="sqlite", run_store_path=tmp_path / "runs"
    )

    async def approve(request):
        return austere.ApprovalDecision("approve")

    async with austere.Client(config, on_approval=approve if path == "written" else None) as client:
        async with client.stream("test") as turn:
            events = [event async for event in turn]
            result = await turn.result()
    [event] = [e for e in events if e.type == "tool_completed"]
    [call] = result.tool_calls
    assert call.invocation_id
    assert event.tool_call.invocation_id == call.invocation_id
    assert event.tool_call.status == call.status
    assert event.tool_call.result_text == call.result_text
    assert event.tool_call.error == call.error
    assert event.tool_call == call
    assert call.node_id == "tools"
    if path == "invalid":
        assert call.status == "error"
        assert call.error and "old_string not found" in call.error
    if path == "written":
        assert call.filesystem_effect.kind == "tracked"
        assert (tmp_path / "new.txt").read_text() == "notes"


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_arguments", ['{"file_path":', '{"file_path": "notes.txt",}'])
async def test_invalid_json_stream_matches_final_tool_result(monkeypatch, tmp_path, raw_arguments):
    class InvalidArgumentsLLM:
        calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_id="invalid-call",
                    tool_name="update_file",
                    tool_args=raw_arguments,
                )
            else:
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done")

    llm = InvalidArgumentsLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    path = tmp_path / "notes.txt"
    path.write_text("unchanged")
    config = austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    async with austere.Client(config) as client:
        async with client.stream("test malformed tool arguments") as turn:
            events = [event async for event in turn]
            result = await turn.result()

    [event] = [event for event in events if event.type == "tool_completed"]
    [call] = result.tool_calls
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(raw_arguments)
    assert event.tool_call.error == call.error == str(caught.value)
    assert event.tool_call.arguments == call.arguments == {"_raw": raw_arguments}
    assert event.tool_call.status == call.status == "error"
    assert event.tool_call.result_text == call.result_text
    assert event.tool_call.id == call.id == "invalid-call"
    assert event.tool_call.invocation_id == call.invocation_id == ""
    assert path.read_text() == "unchanged"
    assert event.tool_call == call
    assert call.node_id == "tools"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["memory", "sqlite", "reload", "stream"])
async def test_resume_reused_id_keeps_completed_and_pending_calls(monkeypatch, tmp_path, mode):
    counter = tmp_path / "counter.txt"
    arguments = [_append_arguments(tmp_path, value) for value in ("x", "y")]

    class ReusingLLM:
        calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls <= 2:
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_id="reused",
                    tool_name=EXECUTION_TOOL_NAME,
                    tool_args=json.dumps(arguments[self.calls - 1]),
                )
            else:
                yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done")

    llm = ReusingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    attempts = 0

    async def approve(request):
        nonlocal attempts
        attempts += 1
        if attempts in {1, 3}:
            raise RuntimeError("approval unavailable")
        return austere.ApprovalDecision("approve")

    config = austere.ClientConfig(
        provider="deepseek",
        workspace=tmp_path,
        run_store="memory" if mode == "memory" else "sqlite",
        run_store_path=tmp_path / "runs",
        memory_enabled=False,
        max_steps=20,
    )
    client = austere.Client(config, on_approval=approve)
    await client.start()
    try:
        with pytest.raises(austere.AustereExecutionError) as initial:
            await client.ask("append twice")
        assert initial.value.code == "interaction_error"
        assert not counter.exists()
        if mode == "reload":
            saved = await client.save_run()
            await client.close()
            client = austere.Client(config, on_approval=approve)
            await client.start()
            await client.load_run(saved.run_id)
        events = []
        with pytest.raises(austere.AustereExecutionError) as failed:
            if mode == "stream":
                async with client.resume_stream() as turn:
                    async for event in turn:
                        events.append(event)
            else:
                await client.resume()
        partial = failed.value.partial_result
        assert failed.value.code == "interaction_error"
        assert partial.can_resume
        assert counter.read_text() == "x"
        assert len(partial.tool_calls) == 2
        completed, pending = partial.tool_calls
        assert completed.id == pending.id == "reused"
        assert completed.arguments == arguments[0]
        assert pending.arguments == arguments[1]
        assert completed.status == "ok"
        assert completed.invocation_id
        assert pending.status == pending.result_text == ""
        assert completed.node_id == pending.node_id == "tools"
        [remaining] = client._runtime.run.state.pending_tool_calls
        assert json.loads(remaining.arguments) == arguments[1]
        if mode == "stream":
            assert events[-1].result is partial
            [completed_event] = [e for e in events if e.type == "tool_completed"]
            assert completed_event.tool_call == completed
        resumed = await client.resume()
        assert resumed.status == "completed"
        assert counter.read_text() == "xy"
        [second] = resumed.tool_calls
        assert second.arguments == arguments[1]
        assert second.node_id == "tools"
        assert second.invocation_id != completed.invocation_id
        assert attempts == 4
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_repeated_resume_approval_failure_keeps_started_call(monkeypatch, tmp_path, backend):
    counter = tmp_path / "counter.txt"
    arguments = _append_arguments(tmp_path, "x")
    llm = ToolThenAnswer(EXECUTION_TOOL_NAME, arguments)
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    attempts = 0

    async def approve(request):
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            raise RuntimeError("approval unavailable")
        return austere.ApprovalDecision("approve")

    config = austere.ClientConfig(
        provider="deepseek", workspace=tmp_path, run_store=backend, run_store_path=tmp_path / "runs"
    )
    async with austere.Client(config, on_approval=approve) as client:
        with pytest.raises(austere.AustereExecutionError):
            await client.ask("append once")
        for _ in range(2):
            events = []
            with pytest.raises(austere.AustereExecutionError) as caught:
                async with client.resume_stream() as turn:
                    async for event in turn:
                        events.append(event)
            partial = caught.value.partial_result
            assert caught.value.code == "interaction_error"
            assert partial.can_resume
            assert events[-1].result is partial
            [started] = [event for event in events if event.type == "tool_started"]
            assert not any(event.type == "tool_completed" for event in events)
            [pending] = partial.tool_calls
            assert pending.id == started.tool_call_id == "call-1"
            assert pending.name == started.name == EXECUTION_TOOL_NAME
            assert pending.arguments == started.arguments == arguments
            assert pending.node_id == "tools"
            assert pending.status == pending.result_text == ""
            assert pending.error is pending.termination is pending.filesystem_effect is None
            [remaining] = client._runtime.run.state.pending_tool_calls
            assert remaining.id == pending.id
            assert not counter.exists()
        async with client.resume_stream() as turn:
            events = [event async for event in turn]
            result = await turn.result()
        [completed] = result.tool_calls
        [completed_event] = [event for event in events if event.type == "tool_completed"]
        assert completed == completed_event.tool_call
        assert completed.status == "ok"
        assert result.status == "completed"
        assert counter.read_text() == "x"
        assert attempts == 4
        assert llm.count == 2
