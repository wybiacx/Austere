"""跨会话的输入历史，持久化在 `~/.austere/input_history`。"""

from __future__ import annotations

from pathlib import Path

from prompt_toolkit.history import FileHistory, History, InMemoryHistory

INPUT_HISTORY_PATH = Path.home() / ".austere" / "input_history"
_INPUT_HISTORY_MAX_ENTRIES = 1000


def create_input_history(path: Path | None = None, max_entries: int = _INPUT_HISTORY_MAX_ENTRIES) -> History:
    """Cross-session prompt history persisted under ~/.austere.

    Hardening for pasted secrets: the file is kept private (0600 regardless of
    umask), retention is bounded to the newest ``max_entries`` at startup, and
    the shell ``ignorespace`` convention applies — a line starting with a space
    is never recorded. Falls back to in-memory history when the directory is
    unusable (read-only home, sandboxed environments).
    """
    target = path or INPUT_HISTORY_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch(mode=0o600, exist_ok=True)
        target.chmod(0o600)  # tighten files created before this hardening
    except OSError:
        return InMemoryHistory()
    _trim_history_entries(target, max_entries)
    return _PersistentInputHistory(str(target))


class _PersistentInputHistory(FileHistory):
    """FileHistory with the ``ignorespace`` escape hatch for sensitive input."""

    def append_string(self, string: str) -> None:
        if string.startswith(" "):
            return
        super().append_string(string)


def _trim_history_entries(path: Path, max_entries: int) -> None:
    """Bound retention: keep only the newest entries; degrade silently."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    except OSError:
        return
    # FileHistory entries start with a "# timestamp" comment line.
    starts = [index for index, line in enumerate(lines) if line.startswith("#")]
    if len(starts) <= max_entries:
        return
    try:
        path.write_text("".join(lines[starts[-max_entries] :]), encoding="utf-8")
    except OSError:
        return
