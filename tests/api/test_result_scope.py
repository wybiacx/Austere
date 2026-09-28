from austere.api.results import ResultCursor, history_from_run, result_from_run
from austere.core.artifacts import Artifact
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.llm.messages import ImageBlock, LLMMessage, TextBlock
from austere.core.runtime.run import Run


def test_empty_turn_never_reuses_previous_answer():
    run = Run(id="scope", history=HistoryStore())
    run.history.append_message(LLMMessage(role="assistant", content=[TextBlock("old")]))
    cursor = ResultCursor.capture(run)
    result = result_from_run(run, cursor=cursor)
    assert result.answer == ""
    assert result.messages == []
    assert history_from_run(run).messages[0].content == "old"


def test_messages_artifacts_and_attachments_are_scoped_and_detached():
    run = Run(id="scope", history=HistoryStore())
    old = run.artifacts.put(Artifact(name="old", content=b"old"))
    cursor = ResultCursor.capture(run)
    new = run.artifacts.put(Artifact(name="new", kind="image", mime_type="image/png", content=b"image"))
    run.history.append_message(LLMMessage(role="user", content=[ImageBlock(source="artifact", artifact_id=new.id)]))
    run.history.append_message(
        LLMMessage(role="user", content=[TextBlock("internal")]),
        metadata=HistoryMetadata(runtime_reminder=True),
    )
    result = result_from_run(run, cursor=cursor)
    assert [a.id for a in result.artifacts] == [new.id]
    assert result.messages[0].attachments[0].id == new.id
    assert len(result.messages) == 1
    assert [a.id for a in history_from_run(run).artifacts] == [old.id, new.id]


def test_interrupted_response_is_not_completed():
    from austere.core.context.window import ContextWindow
    from austere.core.runtime.event import Event, EventKind
    from austere.core.runtime.step import Step, StepOutput, Usage

    run = Run(id="scope", history=HistoryStore())
    run.state.done = True
    run.state.steps.append(
        Step(
            id="s",
            node_id="llm",
            inputs=ContextWindow(),
            output=StepOutput(),
            usage=Usage(),
            events=[Event(run_id=run.id, step_id="s", node_id="llm", kind=EventKind.LLM_STREAM_INTERRUPTED)],
        )
    )
    run.history.append_message(LLMMessage(role="assistant", content=[TextBlock("partial")]))
    result = result_from_run(run, cursor=ResultCursor())
    assert result.status == "error"
    assert result.finish_reason == "stream_interrupted"
    assert result.answer == "partial"
