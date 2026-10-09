from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from austere.core.artifacts.model import Artifact, ArtifactRef


class ArtifactStore(Protocol):
    def put(self, artifact: Artifact) -> Artifact: ...

    def put_many(self, artifacts: Iterable[Artifact]) -> None:
        """Store the entire batch unchanged, or leave the store unchanged on error.

        Existing IDs retain their insertion position; the last batch entry for
        an ID wins. Iterating the input is part of the atomic operation.
        """
        ...

    def get(self, artifact_id: str) -> Artifact | None: ...

    def ref(self, artifact_id: str) -> ArtifactRef | None: ...

    def list(self) -> list[Artifact]: ...


class InMemoryArtifactStore:
    def __init__(self):
        self._artifacts: dict[str, Artifact] = {}

    def put(self, artifact: Artifact) -> Artifact:
        self._artifacts[artifact.id] = artifact
        return artifact

    def put_many(self, artifacts: Iterable[Artifact]) -> None:
        # Dict insertion order also preserves replacement semantics. Stage all
        # changes before publishing one state reference; payload bytes are not
        # copied. This store, like put(), is used synchronously by one owner.
        updated = self._artifacts.copy()
        for artifact in artifacts:
            updated[artifact.id] = artifact
        self._artifacts = updated

    def get(self, artifact_id: str) -> Artifact | None:
        return self._artifacts.get(artifact_id)

    def ref(self, artifact_id: str) -> ArtifactRef | None:
        artifact = self.get(artifact_id)
        return artifact.to_ref() if artifact else None

    def list(self) -> list[Artifact]:
        return list(self._artifacts.values())
