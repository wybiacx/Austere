from __future__ import annotations


class PersistenceError(Exception):
    """Base error for run persistence failures."""


class SnapshotDecodeError(PersistenceError):
    """Raised when a snapshot file cannot be decoded."""


class SnapshotVersionError(PersistenceError):
    """Raised when a snapshot schema version is not supported."""
