from __future__ import annotations

from austere.core.artifacts import Artifact
from austere.core.context.history_store import HistoryStore
from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.orchestration.engine import store_observation_artifacts
from austere.core.runtime.run import Run
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult


def _observation(artifact: Artifact) -> ToolObservation:
    return ToolObservation(
        tool_call_id="call_1",
        tool_name="read_file",
        arguments={},
        result=ToolResult(status="ok", text="Read image file", artifacts=[artifact]),
    )


def _image_artifact(metadata: dict, content: bytes | None = None) -> Artifact:
    return Artifact(name="shot.png", kind="image", mime_type="image/png", content=content, metadata=metadata)


def _stored(run: Run, observation: ToolObservation) -> Artifact:
    [ref] = observation.result.artifacts
    assert type(ref).__name__ == "ArtifactRef"
    stored = run.artifacts.get(ref.id)
    assert stored is not None
    return stored


def test_landing_rehydrates_content_exempt_artifact_when_size_matches(tmp_path):
    # Journal-decoded copies arrive content-less; the landing path itself
    # reads the bytes back so no caller can leave a content-less store copy
    # behind for per-request local_path re-reads.
    source = tmp_path / "shot.png"
    source.write_bytes(b"png bytes")
    run = Run(id="r1", history=HistoryStore())
    artifact = _image_artifact({"source": "read_file", "size_bytes": 9, "local_path": str(source)})

    observation = store_observation_artifacts(_observation(artifact), run, node_id="tools", step_id="s1")

    assert _stored(run, observation).content == b"png bytes"


def test_landing_degrades_verification_failures_without_raising(tmp_path):
    # Size-verified, and NEVER raises: this runs inside load_run, and a
    # broken artifact must degrade one image, not kill every resume. The
    # bad_user/nul cases raise RuntimeError/ValueError — not OSError — from
    # expanduser/stat, exactly the shapes that must not escape.
    changed = tmp_path / "changed.png"
    changed.write_bytes(b"regenerated screenshot")
    cases = {
        "changed": str(changed),
        "missing": str(tmp_path / "gone.png"),
        "bad_user": "~nosuchuser_austere_test/shot.png",
        "nul": "/tmp/bad\x00path.png",
    }
    for name, local_path in cases.items():
        run = Run(id=f"r_{name}", history=HistoryStore())
        artifact = _image_artifact({"source": "read_file", "size_bytes": 9, "local_path": local_path})

        observation = store_observation_artifacts(_observation(artifact), run, node_id="tools", step_id="s1")

        stored = _stored(run, observation)
        assert stored.content is None, name
        # The dropped fallback is what makes the degrade honest AND what the
        # persisted ArtifactRef carries (shared metadata dict).
        assert "local_path" not in stored.metadata, name


def test_landing_caps_rehydration_at_the_attachment_limit(tmp_path):
    # Same ceiling as send-time materialization: a recorded size over the cap
    # is never read back (the stat is not even attempted).
    run = Run(id="r1", history=HistoryStore())
    artifact = _image_artifact(
        {"source": "read_file", "size_bytes": MAX_IMAGE_ATTACHMENT_BYTES + 1, "local_path": str(tmp_path / "f.png")}
    )

    observation = store_observation_artifacts(_observation(artifact), run, node_id="tools", step_id="s1")

    stored = _stored(run, observation)
    assert stored.content is None
    assert "local_path" not in stored.metadata


def test_landing_leaves_non_exempt_sources_untouched(tmp_path):
    # The whitelist discipline (CONTENT_EXEMPT_ARTIFACT_SOURCES): a foreign
    # source's local_path is neither read nor destroyed — only sources whose
    # journal encode omits content opted into rehydration semantics.
    local_path = str(tmp_path / "f.png")
    run = Run(id="r1", history=HistoryStore())
    artifact = _image_artifact({"source": "other_tool", "size_bytes": 9, "local_path": local_path})

    observation = store_observation_artifacts(_observation(artifact), run, node_id="tools", step_id="s1")

    stored = _stored(run, observation)
    assert stored.content is None
    assert stored.metadata["local_path"] == local_path


def test_landing_is_a_no_op_for_bytes_bearing_artifacts(tmp_path):
    # The live engine path: artifacts arrive with their bytes and must land
    # verbatim — no re-read, no metadata mutation.
    run = Run(id="r1", history=HistoryStore())
    metadata = {"source": "read_file", "size_bytes": 10, "local_path": str(tmp_path / "gone.png")}
    artifact = _image_artifact(metadata, content=b"live bytes")

    observation = store_observation_artifacts(_observation(artifact), run, node_id="tools", step_id="s1")

    stored = _stored(run, observation)
    assert stored.content == b"live bytes"
    assert stored.metadata["local_path"] == metadata["local_path"]
