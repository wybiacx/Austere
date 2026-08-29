from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

# Artifact sources whose byte content lives canonically in run.artifacts and
# can be re-read once from metadata["local_path"]. Two consumers keep the
# contract symmetric: persistence omits these bytes from per-observation and
# journal encodes (codec), and the engine's artifact landing rehydrates
# journal-recovered content-less copies, size-verified
# (store_observation_artifacts). Deliberately a source whitelist, not a
# structural image rule: a future bytes-bearing source must opt in explicitly
# on BOTH sides, or it silently loses its crash-recovery payload.
CONTENT_EXEMPT_ARTIFACT_SOURCES = frozenset({"user_attachment", "read_file"})


@dataclass(frozen=True)
class ArtifactRef:
    id: str
    name: str
    kind: str = "file"
    mime_type: str = ""
    uri: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> str:
        location = self.uri or self.name
        mime = f" ({self.mime_type})" if self.mime_type else ""
        return f"Artifact {self.id}: {location}{mime}"


@dataclass(frozen=True)
class Artifact:
    name: str
    kind: str = "file"
    mime_type: str = ""
    uri: str = ""
    content: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def to_ref(self) -> ArtifactRef:
        return ArtifactRef(
            id=self.id,
            name=self.name,
            kind=self.kind,
            mime_type=self.mime_type,
            uri=self.uri,
            metadata=self.metadata,
        )

    def summary(self) -> str:
        return self.to_ref().summary()
