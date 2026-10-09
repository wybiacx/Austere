from __future__ import annotations

import base64
from pathlib import Path

import pytest

from austere.app.attachments import AttachmentSpec
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.artifacts import Artifact
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import ImageBlock, llm_message_text
from austere.core.persistence import SQLiteRunStore, restore_run


class _UnexpectedLLM:
    def __init__(self):
        self.calls = 0

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        raise AssertionError("failed attachment submission must not invoke the model")
        yield  # pragma: no cover


def _runtime(tmp_path, *, autosave):
    return AgentRuntimeV2(
        llm_config={},
        run_store_path=tmp_path / "runs",
        instruction_cwd=tmp_path,
        instructions=InstructionBundle(),
        memory_enabled=False,
        autosave=autosave,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("autosave", [False, True])
@pytest.mark.parametrize("failure", ["validation", "read", "commit"])
async def test_failed_attachment_batch_cannot_accumulate_or_persist(tmp_path, monkeypatch, autosave, failure):
    runtime = _runtime(tmp_path, autosave=autosave)
    llm = _UnexpectedLLM()
    runtime.model_router = SingleModelRouter(llm)
    existing = runtime.run.artifacts.put(Artifact(name="existing", content=b"existing"))
    session = AgentSession(runtime)
    good = AttachmentSpec(data=b"first image", mime_type="image/png")
    bad = AttachmentSpec(data=b"", mime_type="image/png")
    expected_error = ValueError
    if failure == "read":
        path = tmp_path / "second.png"
        path.write_bytes(b"second image")
        bad = AttachmentSpec(path=path)
        original_read = Path.read_bytes

        def fail_read(target):
            if target == path:
                raise OSError("attachment read failed")
            return original_read(target)

        monkeypatch.setattr(Path, "read_bytes", fail_read)
        expected_error = OSError
    elif failure == "commit":
        bad = AttachmentSpec(data=b"second image", mime_type="image/png")
        original_put_many = runtime.run.artifacts.put_many

        def fail_commit(artifacts):
            def interrupted_batch():
                yield next(iter(artifacts))
                raise OSError("artifact batch failed")

            original_put_many(interrupted_batch())

        monkeypatch.setattr(runtime.run.artifacts, "put_many", fail_commit)
        expected_error = OSError

    for _attempt in range(2):
        with pytest.raises(expected_error):
            await session.submit_message("describe", attachments=[good, bad])
        assert len(runtime.history) == 0
        assert runtime.run.artifacts.list() == [existing]
    assert llm.calls == 0

    fresh_store = SQLiteRunStore(tmp_path / "runs")
    if autosave:
        restored = restore_run(fresh_store.load(runtime.run.id))
        assert len(restored.history) == 0
        assert restored.artifacts.list() == [existing]
    else:
        assert fresh_store.list_records() == []


def test_successful_attachment_batch_survives_reload_without_source_files(tmp_path):
    path = tmp_path / "image.png"
    path.write_bytes(b"file image")
    runtime = _runtime(tmp_path, autosave=True)
    runtime.begin_turn(
        "describe", attachments=[path, AttachmentSpec(data=b"clipboard image", mime_type="image/png")]
    )
    original = runtime.run.artifacts.list()
    runtime.save_run()
    path.unlink()

    restored = restore_run(SQLiteRunStore(tmp_path / "runs").load(runtime.run.id))
    message = next(restored.history.items()).content
    assert llm_message_text(message).startswith("describe")
    assert [artifact.id for artifact in restored.artifacts.list()] == [artifact.id for artifact in original]
    resolved = resolve_artifact_images_for_llm([message], restored.artifacts)
    images = [block for block in resolved[0].content if isinstance(block, ImageBlock)]
    assert [base64.b64decode(image.data) for image in images] == [b"file image", b"clipboard image"]
