from __future__ import annotations


class PersistenceError(Exception):
    """Base error for run persistence failures."""


class SnapshotVersionError(PersistenceError):
    """Raised when a snapshot schema version is not supported."""

