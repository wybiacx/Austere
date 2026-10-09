from __future__ import annotations

from dataclasses import replace

import pytest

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


def test_put_many_preserves_order_and_replaces_existing_ids():
    store = InMemoryArtifactStore()
    first = store.put(Artifact(name="first.txt"))
    second = store.put(Artifact(name="second.txt"))
    updated_first = replace(first, content="updated")
    third = Artifact(name="third.txt")
    updated_third = replace(third, content="final")

    store.put_many([updated_first, third, updated_third])

    assert store.list() == [updated_first, second, updated_third]
    assert store.get(first.id) is updated_first
    assert store.ref(third.id) == updated_third.to_ref()
    store.put_many([])
    assert store.list() == [updated_first, second, updated_third]


def test_put_many_failure_preserves_existing_content_and_order():
    store = InMemoryArtifactStore()
    first = store.put(Artifact(name="first.txt", content="original"))
    second = store.put(Artifact(name="second.txt"))
    new = Artifact(name="new.txt")

    def failing_batch():
        yield replace(first, content="replacement")
        yield new
        raise OSError("batch source failed")

    with pytest.raises(OSError, match="batch source failed"):
        store.put_many(failing_batch())

    assert store.list() == [first, second]
    assert store.get(first.id) is first
    assert store.get(new.id) is None
