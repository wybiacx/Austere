"""Process-local caches that keep SQLite checkpoints from re-encoding the whole run.

A checkpoint stores content-addressed entity rows plus ordered refs to them.
Re-deriving every row (codec encoding, JSON dumps, sha256) on each save made
the pre-LLM checkpoints grow linearly with history. Two caches remove that:

- ``EntityEncodingCache`` memoizes the encoded row of each live entity object
  by identity. It relies on the persistence contract that history items,
  artifacts, steps and events are never mutated in place once persisted
  (steps may still gain events, which is part of their cache key). Set
  ``EntityEncodingCache.verify`` to re-encode on every hit and fail loudly when
  that contract is broken; the test suite runs with it enabled.
- ``CurrentRefs`` remembers what this process last wrote to a run's
  ``current_*_refs`` tables, tagged with the random token written alongside.
  A matching token proves no other writer touched the refs since, so only the
  changed tail needs rewriting.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar


@dataclass(frozen=True, slots=True)
class EncodedEntity:
    """An entity-table row (``entity_hash`` first) and the id its ref carries.

    ``ref_id`` is the item/artifact/step id; for events it is the ref scope
    (``"step"`` or ``"run"``). ``object_hash`` names an artifact's content object.
    """

    ref_id: str
    entity_hash: str
    row: tuple[Any, ...]
    object_hash: str = ""


@dataclass(frozen=True, slots=True)
class EncodedRun:
    history: list[EncodedEntity]
    artifacts: list[EncodedEntity]
    steps: list[EncodedEntity]
    events: list[EncodedEntity]


@dataclass(frozen=True, slots=True)
class CurrentRefs:
    token: str
    history: tuple[tuple[str, str], ...]
    artifacts: tuple[tuple[str, str], ...]
    steps: tuple[tuple[str, str], ...]
    events: dict[str, tuple[str, ...]]

    @classmethod
    def from_encoded(cls, token: str, encoded: EncodedRun) -> CurrentRefs:
        return cls(
            token=token,
            history=id_refs(encoded.history),
            artifacts=id_refs(encoded.artifacts),
            steps=id_refs(encoded.steps),
            events=scoped_refs(encoded.events),
        )


def id_refs(entities: list[EncodedEntity]) -> tuple[tuple[str, str], ...]:
    return tuple((entity.ref_id, entity.entity_hash) for entity in entities)


def scoped_refs(events: list[EncodedEntity]) -> dict[str, tuple[str, ...]]:
    scopes: dict[str, list[str]] = {"step": [], "run": []}
    for event in events:
        scopes[event.ref_id].append(event.entity_hash)
    return {scope: tuple(hashes) for scope, hashes in scopes.items()}


def common_prefix(old: tuple[Any, ...], new: tuple[Any, ...]) -> int:
    limit = min(len(old), len(new))
    index = 0
    while index < limit and old[index] == new[index]:
        index += 1
    return index


class EntityEncodingCache:
    verify: ClassVar[bool] = False

    def __init__(self) -> None:
        self._entries: dict[int, tuple[weakref.ref[Any], Any, EncodedEntity | None]] = {}

    def encoded(
        self,
        obj: Any,
        key: Any,
        encode: Callable[[], EncodedEntity | None],
        *,
        usable: Callable[[EncodedEntity], bool] | None = None,
    ) -> EncodedEntity | None:
        oid = id(obj)
        entry = self._entries.get(oid)
        if entry is not None and entry[0]() is obj and entry[1] == key:
            cached = entry[2]
            if cached is not None and usable is not None and not usable(cached):
                return self._store(obj, oid, key, encode())
            if self.verify:
                fresh = encode()
                if fresh != cached:
                    ref = cached.ref_id if cached is not None else "?"
                    raise AssertionError(f"persisted {type(obj).__name__} {ref!r} was mutated in place")
            return cached
        return self._store(obj, oid, key, encode())

    def _store(self, obj: Any, oid: int, key: Any, value: EncodedEntity | None) -> EncodedEntity | None:
        entries = self._entries

        def evict(ref: weakref.ref[Any]) -> None:
            current = entries.get(oid)
            if current is not None and current[0] is ref:
                del entries[oid]

        entries[oid] = (weakref.ref(obj, evict), key, value)
        return value

    def __len__(self) -> int:
        return len(self._entries)


@dataclass
class ProjectionCache:
    """Per-``SQLiteRunStore`` cache shared by the run data stores it opens."""

    entities: EntityEncodingCache = field(default_factory=EntityEncodingCache)
    current_refs: dict[str, CurrentRefs] = field(default_factory=dict)
