from __future__ import annotations

from typing import Protocol

from austere.core.artifacts.model import Artifact, ArtifactRef


class ArtifactStore(Protocol):
    def put(self, artifact: Artifact) -> Artifact: ...

    def get(self, artifact_id: str) -> Artifact | None: ...

    def ref(self, artifact_id: str) -> ArtifactRef | None: ...

    def list(self) -> list[Artifact]: ...


class InMemoryArtifactStore:
    def __init__(self):
        self._artifacts: dict[str, Artifact] = {}
        self._order: list[str] = []

    def put(self, artifact: Artifact) -> Artifact:
        if artifact.id not in self._artifacts:
            self._order.append(artifact.id)
        self._artifacts[artifact.id] = artifact
        return artifact

    def get(self, artifact_id: str) -> Artifact | None:
        return self._artifacts.get(artifact_id)

    def ref(self, artifact_id: str) -> ArtifactRef | None:
        artifact = self.get(artifact_id)
        return artifact.to_ref() if artifact else None

    def list(self) -> list[Artifact]:
        return [self._artifacts[artifact_id] for artifact_id in self._order]
