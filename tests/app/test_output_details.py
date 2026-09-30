from types import SimpleNamespace

from austere.app.output_details import OUTPUT_PAGE_BYTES, ToolOutputReference, read_output_page
from austere.app.session import AgentSession
from austere.core.persistence.tool_outputs import ToolOutputStore


def test_output_pages_preserve_utf8_and_all_content(tmp_path):
    store = ToolOutputStore(tmp_path)
    text = "x" * (OUTPUT_PAGE_BYTES - 1) + "中文\n" * 30_000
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


def test_output_reader_rejects_symlink_escape(tmp_path):
    store = ToolOutputStore(tmp_path / "runs")
    directory = store.output_dir("run-1")
    directory.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("not a tool output")
    (directory / "escape.txt").symlink_to(outside)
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
