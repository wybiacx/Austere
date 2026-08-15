from __future__ import annotations

from austere.core.artifacts import Artifact, ArtifactRef, InMemoryArtifactStore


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
