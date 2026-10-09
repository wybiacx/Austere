from __future__ import annotations


class PersistenceError(Exception):
    """Base error for run persistence failures."""


class RollbackProgressConflictError(PersistenceError):
    """Another writer changed the rollback progress before its update."""


class SnapshotDecodeError(PersistenceError):
    """Raised when a snapshot file cannot be decoded."""


class SnapshotVersionError(PersistenceError):
    """Raised when a snapshot schema version is not supported."""
