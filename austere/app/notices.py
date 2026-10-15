"""Structured one-line notices the REPL hands to its frontend.

The app decides *which* notice to show and with which values; the frontend owns
the wording. A notice is a stable ``code`` plus string ``params`` — the terminal
renders it from its message catalog (``notice.<code>``), so no user-facing
sentence lives in the app layer. Each code's level and parameter names are
registered once in ``NOTICE_SPECS``; ``notice()`` rejects anything else, and a
TUI test keeps the catalog in step with this table.

``SessionCommandResult.message`` is a different channel: it is also SDK-facing
text and stays free-form.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

NoticeLevel = Literal["info", "error", "hint"]


@dataclass(frozen=True)
class NoticeSpec:
    level: NoticeLevel
    params: tuple[str, ...] = ()


@dataclass(frozen=True)
class NoticeView:
    code: str
    level: NoticeLevel = "info"
    params: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


NOTICE_SPECS: Mapping[str, NoticeSpec] = MappingProxyType(
    {
        "command.unknown": NoticeSpec("error", ("command",)),
        "compact.usage": NoticeSpec("error"),
        "approval.mode": NoticeSpec("info", ("mode",)),
        "approval.prefix_store_error": NoticeSpec("error", ("error",)),
        "steer.usage": NoticeSpec("error"),
        "steer.idle_sent": NoticeSpec("info"),
        "plan.usage": NoticeSpec("info"),
        "delete_run.usage": NoticeSpec("info"),
        "prune_runs.usage": NoticeSpec("info"),
        "resume.no_runs": NoticeSpec("info"),
        "resume.canceled": NoticeSpec("info"),
        "skills.reloaded": NoticeSpec("info"),
        "skills.empty": NoticeSpec("info"),
        "skills.title": NoticeSpec("info"),
        "skills.item": NoticeSpec("info", ("name", "source", "description")),
        "attachments.discarded": NoticeSpec("info", ("count",)),
        "attach.unavailable": NoticeSpec("error"),
        "attach.usage": NoticeSpec("info"),
        "attach.invalid": NoticeSpec("error", ("error",)),
        "attach.not_found": NoticeSpec("error", ("path",)),
        "attach.not_a_file": NoticeSpec("error", ("path",)),
        "attach.attached": NoticeSpec("info", ("name",)),
        "rollback.usage": NoticeSpec("info"),
        "rollback.incomplete": NoticeSpec("error"),
        "rollback.checkpoint_not_found": NoticeSpec("error", ("checkpoint",)),
        "rollback.canceled": NoticeSpec("info"),
        "rollback.attachments_not_restored": NoticeSpec("info"),
        "checkpoints.empty": NoticeSpec("info"),
        "checkpoints.title": NoticeSpec("info"),
        "checkpoints.item": NoticeSpec("info", ("label",)),
        "turn.error": NoticeSpec("error", ("error",)),
        "turn.resume_failed_node": NoticeSpec("hint"),
        "turn.step_limit": NoticeSpec("hint"),
        "sandbox.writable_ignored": NoticeSpec("info"),
        "logging.file_unavailable": NoticeSpec("info", ("path",)),
        "sandbox.unavailable": NoticeSpec("info"),
    }
)


def notice(code: str, **params: object) -> NoticeView:
    """Build a registered notice; unknown codes or parameter names are bugs."""
    spec = NOTICE_SPECS.get(code)
    if spec is None:
        raise ValueError(f"unregistered notice code: {code}")
    if set(params) != set(spec.params):
        raise ValueError(f"notice {code} takes params {spec.params}, got {tuple(params)}")
    return NoticeView(code, spec.level, MappingProxyType({key: str(value) for key, value in params.items()}))
