from __future__ import annotations

from austere.app.attachments import AttachmentSpec, ingest_user_attachments
from austere.app.runtime import AgentRuntimeV2
from austere.app.views import (
    RollbackDraft,
    build_rollback_draft,
)
from austere.core.context.history_metadata import HistoryMetadata
from tests.helpers.app_views import (
    _runtime,
)
from tests.helpers.llm_messages import llm_from_dict


def _turn_checkpoint(runtime: AgentRuntimeV2):
    """A turn_start checkpoint plus the RunCheckpoint carrying its snapshot."""
    runtime.options.autosave = True
    record = runtime.create_run_checkpoint(kind="turn_start")
    assert record is not None
    return runtime.preview_rollback(record.checkpoint_id).checkpoint


def test_rollback_draft_restores_the_boundary_input_verbatim(tmp_path):
    # 回填源必须是原文（含换行），不是被折行/截断的 checkpoint summary。
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "earlier turn"}))
    checkpoint = _turn_checkpoint(runtime)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "第一行\n第二行  末尾"}))
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "done"}))
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "later turn"}))

    draft = build_rollback_draft(checkpoint, runtime.history)

    assert draft.text == "第一行\n第二行  末尾"
    assert draft.has_attachments is False


def test_rollback_draft_skips_reminders_and_keeps_the_prompt_only(tmp_path):
    runtime = _runtime(tmp_path)
    checkpoint = _turn_checkpoint(runtime)
    message = ingest_user_attachments(
        "看这张图",
        [AttachmentSpec(data=b"png bytes", mime_type="image/png")],
        runtime.run.artifacts,
    )
    runtime.history.append_message(message)
    runtime.history.append_message(
        llm_from_dict({"role": "user", "content": "<runtime-reminder>noise</runtime-reminder>"}),
        metadata=HistoryMetadata(runtime_reminder=True),
    )

    draft = build_rollback_draft(checkpoint, runtime.history)

    # Attachment summary lines and image blocks stay out of the draft.
    assert draft.text == "看这张图"
    assert draft.has_attachments is True


def test_rollback_draft_is_empty_for_an_attachment_only_turn(tmp_path):
    # An empty prompt writes no prompt block, so the message opens with the
    # generated "Attachments:" summary. The REPL rejects empty input, but the
    # SDK does not, and such a run can be resumed in the TUI and rolled back —
    # the draft must stay empty instead of prefilling the internal summary.
    runtime = _runtime(tmp_path)
    checkpoint = _turn_checkpoint(runtime)
    runtime.history.append_message(
        ingest_user_attachments(
            "",
            [AttachmentSpec(data=b"png bytes", mime_type="image/png")],
            runtime.run.artifacts,
        )
    )

    draft = build_rollback_draft(checkpoint, runtime.history)

    assert draft.text == ""
    assert draft.has_attachments is True


def test_rollback_draft_keeps_a_prompt_that_looks_like_a_summary(tmp_path):
    # Detection is structural, not a match on the summary's wording.
    runtime = _runtime(tmp_path)
    checkpoint = _turn_checkpoint(runtime)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "Attachments:\n- see below"}))

    assert build_rollback_draft(checkpoint, runtime.history).text == "Attachments:\n- see below"


def test_rollback_draft_is_empty_for_a_turn_with_no_user_input(tmp_path):
    # Background wake turns open with reminders and an assistant reply only.
    runtime = _runtime(tmp_path)
    checkpoint = _turn_checkpoint(runtime)
    runtime.history.append_message(
        llm_from_dict({"role": "user", "content": "<runtime-reminder>task exited</runtime-reminder>"}),
        metadata=HistoryMetadata(runtime_reminder=True),
    )
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "noticed"}))

    assert build_rollback_draft(checkpoint, runtime.history) == RollbackDraft()


def test_rollback_draft_is_empty_when_nothing_followed_the_checkpoint(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "earlier turn"}))
    checkpoint = _turn_checkpoint(runtime)

    assert build_rollback_draft(checkpoint, runtime.history) == RollbackDraft()
