from __future__ import annotations

from pathlib import Path

import pytest

from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import OutputPersistenceKind, ToolOutputHandling
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.result_preparer import EXECUTION_CONTEXT_OUTPUT_LIMIT, ToolResultPreparer


def _prepare_answer(store, *, chars, invocation_id="query_1"):
    source = "https://example.com/page"
    note = "Note: Some source content was unavailable.\n\n"
    suffix = f"\n\nSource: {source}"
    text = note + "answer\n" * ((chars - len(note) - len(suffix)) // 7)
    text += "x" * (chars - len(text) - len(suffix)) + suffix
    result = ToolResult(
        status="ok",
        text=text,
        display_metadata={"web_fetch": {"final_url": source, "partial": True, "limitation": note.strip()}},
    )
    invocation = ToolInvocation(
        tool_name="web_fetch",
        arguments={"query": "Read", "url": source},
        run_id="run_web_output",
        node_id="tools",
        output_handling=ToolOutputHandling(OutputPersistenceKind.WEB_FETCH),
    )
    context, journal = ToolResultPreparer(store).prepare(invocation, result, invocation_id=invocation_id)
    return result, context, journal


@pytest.mark.parametrize("status", ["error", "timeout"])
def test_web_acquisition_error_metadata_does_not_trigger_answer_storage(tmp_path, monkeypatch, status):
    def unexpected_write(*args, **kwargs):
        pytest.fail("acquisition errors must not be saved as answers")

    monkeypatch.setattr(ToolOutputStore, "write_text", unexpected_write)
    result = ToolResult(
        status=status,
        text="Error: original diagnostic",
        error="original diagnostic",
        display_metadata={
            "web_fetch_error": {"url": "https://example.com/", "reason": "original diagnostic", "duration_ms": 1}
        },
    )
    invocation = ToolInvocation(
        tool_name="web_fetch",
        arguments={"query": "Read", "url": "https://example.com/"},
        run_id="run_web_output",
        node_id="tools",
        output_handling=ToolOutputHandling(OutputPersistenceKind.WEB_FETCH),
    )
    context, journal = ToolResultPreparer(ToolOutputStore(tmp_path)).prepare(
        invocation, result, invocation_id="failure_1"
    )
    assert context == journal == result
    assert context.output.persisted is None


@pytest.mark.parametrize("chars", [100, 50_000, 50_001, 150_000])
def test_web_answer_preserves_full_output_but_bounds_context_and_journal(tmp_path, chars):
    original, context, journal = _prepare_answer(ToolOutputStore(tmp_path), chars=chars)

    assert context.output.persisted is not None
    assert Path(context.output.persisted.path).read_text() == original.text
    assert context.display_metadata["web_fetch"]["answer_uri"] == context.output.persisted.uri
    assert journal == context
    assert context.output.full_text is None
    if chars <= EXECUTION_CONTEXT_OUTPUT_LIMIT:
        assert context.text == original.text
        assert not context.output.context_truncated
        assert context.output.persisted.uri not in context.text
    else:
        assert context.output.context_truncated
        assert context.output.visible_output_chars == EXECUTION_CONTEXT_OUTPUT_LIMIT
        assert context.text.startswith(original.text[:EXECUTION_CONTEXT_OUTPUT_LIMIT])
        assert context.text.endswith("Source: https://example.com/page")
        assert "output truncated for context at 50000 chars" in context.text
        assert context.output.persisted.uri in context.text
        assert len(context.text) < EXECUTION_CONTEXT_OUTPUT_LIMIT + 1000
        offset = context.output.truncation.continue_read_offset
        assert offset == original.text[:EXECUTION_CONTEXT_OUTPUT_LIMIT].count("\n") + 1
        assert f"read_file from offset={offset}" in context.text


@pytest.mark.parametrize("unavailable", ["no_store", "no_invocation_id", "write_failure"])
def test_web_answer_stays_bounded_when_full_output_cannot_be_saved(tmp_path, monkeypatch, unavailable):
    store = ToolOutputStore(tmp_path) if unavailable != "no_store" else None
    invocation_id = None if unavailable == "no_invocation_id" else "query_1"
    if unavailable == "write_failure":

        def fail_write(self, **kwargs):
            raise OSError("output store unavailable")

        monkeypatch.setattr(ToolOutputStore, "write_text", fail_write)
    _, context, journal = _prepare_answer(store, chars=150_000, invocation_id=invocation_id)

    assert context.output.context_truncated
    assert context.output.persisted is None
    assert "output could not be saved" in context.text
    assert "austere://tool-output/" not in context.text
    assert context.text.endswith("Source: https://example.com/page")
    assert len(context.text) < EXECUTION_CONTEXT_OUTPUT_LIMIT + 1000
    assert journal == context
    if unavailable == "write_failure":
        assert context.output.persist_error == "output store unavailable"
        assert context.display_metadata["web_fetch"]["persist_error"] == "output store unavailable"
