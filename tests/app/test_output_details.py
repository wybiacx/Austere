from types import SimpleNamespace

import pytest

from austere.app.output_details import OUTPUT_PAGE_BYTES, ToolOutputReference, read_output_page
from austere.app.session import AgentSession
from austere.core.persistence.tool_outputs import ToolOutputStore


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r", "\n\r\n\r"], ids=["lf", "crlf", "cr", "mixed"])
def test_subagent_pages_preserve_utf8_and_are_run_scoped(tmp_path, newline):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    store = SubagentOutputStore(tmp_path)
    text = "x" * (OUTPUT_PAGE_BYTES - 1) + ("中文" + newline) * 30_000
    store.write_text("run-1", "answer", text)
    store.write_text("run-2", "answer", "another run")
    reference = ToolOutputReference("run-1", "austere://subagent/answer.md")
    pieces, offset = [], 0
    while True:
        page = read_output_page(None, "run-1", reference, offset, subagent_store=store)
        assert not page.error
        pieces.append(page.text)
        if page.next_offset is None:
            break
        assert offset < page.next_offset <= offset + OUTPUT_PAGE_BYTES
        offset = page.next_offset
    assert "".join(pieces) == text
    assert read_output_page(None, "run-2", reference, subagent_store=store).error == "wrong_run"
    runtime = SimpleNamespace(run=SimpleNamespace(id="run-1"), tool_output_store=None, subagent_output_store=store)
    assert AgentSession(runtime).read_tool_output(reference).text == pieces[0]


def test_subagent_reader_rejects_escape_and_missing_reads_do_not_create_store(tmp_path, create_symlink):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    store = SubagentOutputStore(None)
    ref = ToolOutputReference("run-1", "austere://subagent/missing.md")
    assert read_output_page(None, "run-1", ref, subagent_store=store).error == "missing"
    assert store._fallback_root is None
    store = SubagentOutputStore(tmp_path / "runs")
    path = store.write_text("run-1", "answer", "answer")
    outside = tmp_path / "outside.md"
    outside.write_text("not an answer")
    create_symlink(path.parent / "escape.md", outside)
    for name in ("../outside.md", "escape.md", "answer.md?x=1", "%2e%2e%2foutside.md"):
        ref = ToolOutputReference("run-1", f"austere://subagent/{name}")
        assert read_output_page(None, "run-1", ref, subagent_store=store).error == "invalid_reference"


@pytest.mark.parametrize("link_component", ["subagents", "run"])
@pytest.mark.parametrize("outside_store", [False, True])
def test_subagent_reader_rejects_directory_symlink_escape(tmp_path, link_component, outside_store, create_symlink):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    store = SubagentOutputStore(tmp_path / "runs")
    target_store = SubagentOutputStore(tmp_path / "outside") if outside_store else store
    target = target_store.write_text("run-2", "answer", "another run's answer")
    run_directory = store.output_dir("run-1").parent
    if link_component == "subagents":
        run_directory.mkdir(parents=True)
        create_symlink(run_directory / "subagents", target.parent, target_is_directory=True)
    else:
        run_directory.parent.mkdir(parents=True, exist_ok=True)
        create_symlink(run_directory, target.parent.parent, target_is_directory=True)
    reference = ToolOutputReference("run-1", "austere://subagent/answer.md")
    runtime = SimpleNamespace(run=SimpleNamespace(id="run-1"), tool_output_store=None, subagent_output_store=store)
    page = AgentSession(runtime).read_tool_output(reference)
    assert page.text == ""
    assert page.error == "invalid_reference"


def test_subagent_reader_allows_file_alias_within_its_output_directory(tmp_path, create_symlink):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore

    store = SubagentOutputStore(tmp_path)
    target = store.write_text("run-1", "answer", "this run's answer")
    create_symlink(target.parent / "alias.md", target.name)
    reference = ToolOutputReference("run-1", "austere://subagent/alias.md")
    page = read_output_page(None, "run-1", reference, subagent_store=store)
    assert not page.error
    assert page.text == "this run's answer"


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r", "\n\r\n\r"], ids=["lf", "crlf", "cr", "mixed"])
def test_output_pages_preserve_utf8_and_all_content(tmp_path, newline):
    store = ToolOutputStore(tmp_path)
    text = "x" * (OUTPUT_PAGE_BYTES - 1) + ("中文" + newline) * 30_000
    saved = store.write_text(run_id="run-1", invocation_id="call-1", text=text)
    reference = ToolOutputReference("run-1", saved.uri)
    pieces = []
    offset = 0
    while True:
        page = read_output_page(store, "run-1", reference, offset)
        assert not page.error
        pieces.append(page.text)
        if page.next_offset is None:
            break
        assert offset < page.next_offset <= offset + OUTPUT_PAGE_BYTES
        offset = page.next_offset
    assert "".join(pieces) == text


def test_new_runtime_reads_resumed_subagent_answer(tmp_path):
    from tests.helpers.runtime_reminders import _runtime

    first = _runtime(tmp_path)
    run_id = first.run.id
    first.subagent_output_store.write_text(run_id, "answer", "answer from the previous runtime")
    first.save_run()
    resumed = _runtime(tmp_path)
    resumed.load_run(run_id)
    page = AgentSession(resumed).read_tool_output(ToolOutputReference(run_id, "austere://subagent/answer.md"))
    assert not page.error
    assert page.text == "answer from the previous runtime"


def test_output_reader_rejects_other_runs_and_arbitrary_paths(tmp_path):
    store = ToolOutputStore(tmp_path)
    for uri in (
        "file:///etc/passwd",
        "austere://tool-output/../outside",
        "austere://memory/foo",
        "austere://tool-output/foo?x=1",
        "austere://[broken",
    ):
        assert read_output_page(store, "run-1", ToolOutputReference("run-1", uri)).error == "invalid_reference"
    assert (
        read_output_page(store, "run-2", ToolOutputReference("run-1", "austere://tool-output/file.txt")).error
        == "wrong_run"
    )
    assert (
        read_output_page(store, "run-1", ToolOutputReference("run-1", "austere://tool-output/missing.txt")).error
        == "missing"
    )
    assert (
        read_output_page(None, "run-1", ToolOutputReference("run-1", "austere://tool-output/missing.txt")).error
        == "unavailable"
    )


def test_output_reader_rejects_symlink_escape(tmp_path, create_symlink):
    store = ToolOutputStore(tmp_path / "runs")
    directory = store.output_dir("run-1")
    directory.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("not a tool output")
    create_symlink(directory / "escape.txt", outside)
    assert (
        read_output_page(store, "run-1", ToolOutputReference("run-1", "austere://tool-output/escape.txt")).error
        == "invalid_reference"
    )


def test_session_port_is_run_scoped_and_does_not_invoke_tools(tmp_path):
    store = ToolOutputStore(tmp_path)
    saved = store.write_text(run_id="run-1", invocation_id="call-1", text="complete")
    runtime = SimpleNamespace(run=SimpleNamespace(id="run-1"), tool_output_store=store)
    session = AgentSession(runtime)
    reference = ToolOutputReference("run-1", saved.uri)
    assert session.read_tool_output(reference).text == "complete"
    runtime.run.id = "run-2"
    assert session.read_tool_output(reference).error == "wrong_run"
