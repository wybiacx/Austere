"""One-shot turn notices, stashed in-process and delivered at the next injection.

Each mailbox describes the run it was stashed for: every entry point that
replaces the run must call :meth:`TurnNotices.reset`, or the next turn would
inject another run's warning. Never persisted — losing one to a crash costs
only the advisory text (the synthesized observations stay in history).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal


@dataclass(frozen=True)
class LostSubagentNotice:
    """Candidates captured during recovery, filtered again at delivery."""

    cause: Literal["restart", "rollback"]
    task_ids: tuple[str, ...]


@dataclass(frozen=True)
class UserKillNotice:
    """One user-initiated kill, waiting for the next injection point."""

    kind: Literal["shell", "subagent"]
    task_id: str
    # command (shell) or task brief (subagent).
    label: str
    # Shell only: the call's explanation, for the user-facing kill bubble. The
    # model-facing reminder keeps quoting `label` — the command is how the
    # model identifies the task.
    explanation: str = ""
    uri: str = ""
    inline_tail: str = ""
    exit_code: int | None = None
    # Shell spawn identity, used only when a same-run load/rollback replaced
    # the conversation while termination or residual-output IO was pending.
    spawn_invocation_id: str = ""
    # Subagent only: the kill returned before the task confirmed its end.
    # The model is still told (it can never get a completion), but observers
    # such as the SDK must not report the task as finished yet.
    settling: bool = False


UserKillKey = tuple[str, str]


class TurnNotices:
    def __init__(self) -> None:
        self._interrupt: tuple[str, int] | None = None
        self._recovery: str | None = None
        self._lost_subagent: LostSubagentNotice | None = None
        # Keyed by (kind, task_id) so a settling→killed retry stays one notice.
        self._user_kills: dict[UserKillKey, UserKillNotice] = {}

    def reset(self) -> None:
        self._interrupt = None
        self._recovery = None
        self._lost_subagent = None
        self._user_kills.clear()

    # --- turn interruption: (reason, canceled tool-call count) ---

    @property
    def interrupt(self) -> tuple[str, int] | None:
        return self._interrupt

    def stash_interrupt(self, reason: str, canceled_count: int) -> None:
        self._interrupt = (reason, canceled_count)

    def clear_interrupt(self) -> None:
        self._interrupt = None

    # --- crash recovery advice ---

    @property
    def recovery(self) -> str | None:
        return self._recovery

    def stash_recovery(self, text: str) -> None:
        self._recovery = text

    def clear_recovery(self) -> None:
        self._recovery = None

    # --- subagents whose completion can no longer arrive ---

    @property
    def lost_subagent(self) -> LostSubagentNotice | None:
        return self._lost_subagent

    def stash_lost_subagent(self, notice: LostSubagentNotice | None) -> None:
        self._lost_subagent = notice

    def clear_lost_subagent(self) -> None:
        self._lost_subagent = None

    # --- user-initiated background-task kills ---

    @property
    def user_kills(self) -> Mapping[UserKillKey, UserKillNotice]:
        return MappingProxyType(self._user_kills)

    def record_user_kill(self, notice: UserKillNotice) -> None:
        self._user_kills[(notice.kind, notice.task_id)] = notice

    def drop_user_kills(self, keys: Iterable[UserKillKey]) -> None:
        for key in keys:
            self._user_kills.pop(key, None)

    def pending_kill_task_ids(self) -> tuple[str, ...]:
        """Kill notices still waiting, oldest first.

        Read BEFORE a command that replaces the run: :meth:`reset` drops the
        whole mailbox, so anything listed here is about to lose its
        `Killed by user` bubble.
        """
        return tuple(notice.task_id for notice in self._user_kills.values())
