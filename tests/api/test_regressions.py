from __future__ import annotations

import json
import shlex

import pytest

import austere
from austere.core.llm import LLMFactory, StreamChunk
from tests.api.test_interactions import ToolThenAnswer


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["memory", "sqlite", "reload", "stream"])
@pytest.mark.parametrize("interaction", ["question", "approval"])
@pytest.mark.parametrize("failures", [1, 2])
async def test_resume_does_not_repeat_completed_batch_calls(monkeypatch, tmp_path, mode, interaction, failures):
    counter = tmp_path / "counter.txt"
    commands = [f"printf {value} >> {shlex.quote(str(counter))}" for value in ("x", "y")]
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
                    ("bash", {"command": commands[0], "prefix": "printf", "explanation": "test append x"}),
                    middle,
                    ("bash", {"command": commands[1], "prefix": "printf", "explanation": "test append y"}),
                ]
                for index, (name, arguments) in enumerate(batch):
                    yield StreamChunk(
                        delta_type="tool_call",
                        tool_index=index,
                        tool_id=f"call-{index}",
                        tool_name=name,
                        tool_args=json.dumps(arguments),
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
                with pytest.raises(austere.AustereExecutionError, match="frontend temporarily unavailable"):
                    await client.resume()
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
        first = initial.value.partial_result.tool_calls[0]
        assert first.id == "call-0" and first.status == "ok"
        assert first.invocation_id
        assert [call.id for call in result.tool_calls] == ["call-1", "call-2"]
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["success", "denied", "invalid"])
async def test_stream_and_result_preserve_invocation_identity(monkeypatch, tmp_path, path):
    (tmp_path / "notes.txt").write_text("notes")
    if path == "success":
        name, arguments = "read_file", {"file_path": str(tmp_path / "notes.txt")}
    elif path == "denied":
        name, arguments = "write_file", {"file_path": str(tmp_path / "blocked.txt"), "content": "no"}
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
    async with austere.Client(config) as client:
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
    if path == "invalid":
        assert call.status == "error"
        assert call.error and "old_string not found" in call.error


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
