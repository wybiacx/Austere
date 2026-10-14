from __future__ import annotations

import hashlib

import pytest

from austere.app.attachments import (
    AttachmentSpec,
    PromptSubmission,
    ingest_user_attachments,
)
from austere.app.repl import repl_v2
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.app.views import CheckpointsView, RollbackPreviewView, RollbackScope
from austere.core.persistence import FileMutationOperation, WorkspaceMutation
from austere.core.runtime.plan import activate_plan_mode
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.repl_commands import (
    RecordingReplUI,
    _handle_command,
    _message_texts,
    _runtime,
)
from tests.helpers.rollback import _prepare_pending_rollback


@pytest.mark.asyncio
@pytest.mark.parametrize("plan_active", [False, True])
async def test_bare_plan_during_pending_rollback_keeps_repl_and_state_intact(tmp_path, plan_active):
    runtime = _runtime(tmp_path)
    if plan_active:
        activate_plan_mode(runtime.run.state, "keep this plan", entered_by="user")
    _prepare_pending_rollback(runtime)
    session = AgentSession(runtime)
    original = runtime.snapshot()
    saved = runtime.run_store.load(runtime.run.id)

    class InputUI(RecordingReplUI):
        def __init__(self):
            super().__init__()
            self.commands = ["/plan", "/exit"]
            self.reads = 0

        async def read_submission(self, **_kwargs):
            self.reads += 1
            return PromptSubmission(text=self.commands.pop(0))

    frontend = InputUI()
    await repl_v2(session, frontend)

    assert frontend.reads == 2
    assert session.plan_mode_active() is plan_active
    assert runtime.snapshot().state == original.state
    assert runtime.snapshot().history == original.history
    assert runtime.run_store.load(runtime.run.id) == saved
    messages = frontend.info_messages + frontend.error_messages
    assert (
        any("/rollback --retry" in message for message in messages)
        if plan_active
        else any("plan mode is off" in message for message in messages)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["committed", "abandoned"])
async def test_terminal_cleanup_retry_does_not_replace_transcript(tmp_path, phase):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    if phase == "committed":
        runtime.retry_rollback()
    else:
        runtime.abandon_rollback()

    class ReplayUI(RecordingReplUI):
        def __init__(self):
            super().__init__()
            self.replays = []

        def print_run_replay(self, view):
            self.replays.append(view)

    frontend = ReplayUI()
    await _handle_command("/rollback --retry", runtime, frontend)

    assert not frontend.error_messages
    assert any("cleanup" in message for message in frontend.info_messages)
    assert frontend.replays == []


class RollbackSelectingReplUI(RecordingReplUI):
    def __init__(self, *, selected_checkpoint_id: str | None = None, scope: RollbackScope | None = "conversation"):
        super().__init__()
        self.selected_checkpoint_id = selected_checkpoint_id
        self.scope = scope
        self.checkpoint_view: CheckpointsView | None = None
        self.preview_view: RollbackPreviewView | None = None
        self.scope_requests = 0

    async def select_checkpoint(self, view: CheckpointsView) -> str | None:
        self.checkpoint_view = view
        if self.selected_checkpoint_id is not None:
            return self.selected_checkpoint_id
        return view.checkpoints[0].checkpoint_id if view.checkpoints else None

    async def select_rollback_scope(self, view: RollbackPreviewView) -> RollbackScope | None:
        self.scope_requests += 1
        self.preview_view = view
        return self.scope

    async def read_prompt(self, label: str = "", *, allow_rollback_shortcut: bool = False) -> str:
        raise AssertionError(f"rollback should not prompt for raw input: {label}")


class PrefillRollbackReplUI(RollbackSelectingReplUI):
    """A rollback UI with the optional input-line surface (like the TUI)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.prefills: list[str] = []

    def prefill_input(self, text: str) -> None:
        self.prefills.append(text)


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["/rollback --retry", "/rollback --retry --force", "/rollback --abandon"])
async def test_rollback_recovery_commands_do_not_prompt_for_a_new_target(tmp_path, monkeypatch, command):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    frontend = RollbackSelectingReplUI()
    forces = []
    original_retry = runtime.retry_rollback

    def record_retry(*, force=False):
        forces.append(force)
        return original_retry(force=force)

    monkeypatch.setattr(runtime, "retry_rollback", record_retry)

    await _handle_command(command, runtime, frontend)

    abandoned = "--abandon" in command
    assert runtime.rollback_recovery().phase == ("abandoned" if abandoned else "committed")
    if abandoned:
        messages = _message_texts(runtime.history)
        assert len(messages) == 3
        assert messages[:2] == ["before", "after"]
        assert list(runtime.history.items())[-1].metadata.reason == "abandoned"
    else:
        assert _message_texts(runtime.history) == ["before"]
    assert frontend.scope_requests == 0
    assert forces == ([] if abandoned else ["--force" in command])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    ["--retry checkpoint", "--abandon checkpoint", "--retry --abandon", "--abandon --force", "--retry --last-turn"],
)
async def test_rollback_recovery_rejects_conflicting_arguments(tmp_path, arguments):
    runtime = _runtime(tmp_path)
    operation = _prepare_pending_rollback(runtime)
    frontend = RollbackSelectingReplUI()

    await _handle_command(f"/rollback {arguments}", runtime, frontend)

    assert any(message.startswith("usage: /rollback") for message in frontend.info_messages)
    assert runtime.rollback_recovery() == operation.info()
    assert frontend.scope_requests == 0


@pytest.mark.asyncio
async def test_rollback_pending_rejects_new_target_before_selection(tmp_path):
    runtime = _runtime(tmp_path)
    operation = _prepare_pending_rollback(runtime)
    frontend = RollbackSelectingReplUI()

    await _handle_command("/rollback other-checkpoint", runtime, frontend)

    assert any("/rollback --retry" in message for message in frontend.error_messages)
    assert frontend.scope_requests == 0
    assert runtime.rollback_recovery() == operation.info()


def _record_created_file_mutation(tmp_path, runtime: AgentRuntimeV2, checkpoint_id: str, content: str):
    target = tmp_path / "created.txt"
    data = content.encode("utf-8")
    target.write_bytes(data)
    runtime.run_store.record_workspace_mutation(
        WorkspaceMutation(
            mutation_id=f"mutation_{checkpoint_id}",
            run_id=runtime.run.id,
            checkpoint_id=checkpoint_id,
            step_id="step_1",
            invocation_id=f"{runtime.run.id}:step_1:call_1:1",
            tool_name="write_file",
            operations=(
                FileMutationOperation(
                    path=str(target),
                    operation_type="create",
                    existed_before=False,
                    before_hash="",
                    after_hash=hashlib.sha256(data).hexdigest(),
                    before_content=None,
                ),
            ),
        )
    )
    return target


@pytest.mark.asyncio
async def test_checkpoints_command_lists_current_run_checkpoints(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.create_run_checkpoint(kind="turn_start", summary="write code")
    runtime.create_run_checkpoint(kind="node_boundary")
    runtime.create_run_checkpoint(kind="manual_save")
    frontend = RecordingReplUI()

    await _handle_command("/checkpoints", runtime, frontend)

    output = "\n".join(frontend.info_messages)
    assert frontend.info_messages[0] == "conversation checkpoints:"
    assert "write code" in output
    assert "node_boundary" not in output
    assert "manual_save" not in output
    assert "#1" not in output


@pytest.mark.asyncio
async def test_rollback_last_turn_restores_checkpoint_snapshot(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    frontend = RollbackSelectingReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert _message_texts(runtime.history) == ["before"]
    # 成功不留回执：紧接着重打的 transcript 才是结果本身。
    assert frontend.info_messages == []


@pytest.mark.asyncio
async def test_rollback_success_reprints_run_replay(tmp_path):
    # 回滚成功后像 resume 一样重打完整 transcript，覆盖 scrollback 里的残留。
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))

    class ReplayRecordingRollbackUI(RollbackSelectingReplUI):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.replay_views = []

        def print_run_replay(self, view) -> None:
            self.replay_views.append(view)

    frontend = ReplayRecordingRollbackUI(scope="conversation")
    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.info_messages == []
    assert len(frontend.replay_views) == 1
    # 重放视图是回滚后的状态：不含已回滚的轮次。
    entry_texts = [getattr(entry, "text", "") for entry in frontend.replay_views[0].entries]
    assert any("before" in text for text in entry_texts)
    assert not any("after" in text for text in entry_texts)


@pytest.mark.asyncio
async def test_rollback_canceled_scope_does_not_reprint_replay(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    class ReplayRecordingRollbackUI(RollbackSelectingReplUI):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.replay_views = []

        def print_run_replay(self, view) -> None:
            self.replay_views.append(view)

    frontend = ReplayRecordingRollbackUI(scope=None)
    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert "rollback canceled." in frontend.info_messages
    assert frontend.replay_views == []


@pytest.mark.asyncio
async def test_rollback_prefills_the_rolled_back_input(tmp_path):
    # 回滚后原文回到输入行，可以改了再发；换行必须原样保留。
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "第一行\n第二行"}))
    frontend = PrefillRollbackReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.prefills == ["第一行\n第二行"]
    assert _message_texts(runtime.history) == ["before"]


@pytest.mark.asyncio
async def test_rollback_canceled_scope_does_not_prefill(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "keep me"}))
    frontend = PrefillRollbackReplUI(scope=None)

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.prefills == []


@pytest.mark.asyncio
async def test_rollback_prefill_reports_unrestored_attachments(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(
        ingest_user_attachments(
            "看这张图",
            [AttachmentSpec(data=b"png bytes", mime_type="image/png")],
            runtime.run.artifacts,
        )
    )
    frontend = PrefillRollbackReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.prefills == ["看这张图"]
    assert any("attachments were not restored" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_rollback_reports_attachments_for_an_attachment_only_turn(tmp_path):
    # 空提示词 + 附件（SDK 才造得出）回填不出文字；这行提示是用户唯一
    # 能看出"那一轮确实有东西、只是还不回来"的线索，不能被空文本跳过。
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(
        ingest_user_attachments(
            "",
            [AttachmentSpec(data=b"png bytes", mime_type="image/png")],
            runtime.run.artifacts,
        )
    )
    frontend = PrefillRollbackReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.prefills == []
    assert any("attachments were not restored" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_rollback_succeeds_when_ui_cannot_prefill(tmp_path):
    # duck-typed UI without the optional surface: rollback still applies.
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "drop me"}))
    frontend = RollbackSelectingReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.info_messages == []
    assert _message_texts(runtime.history) == []


@pytest.mark.asyncio
async def test_rollback_without_args_uses_checkpoint_selection(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    selected = runtime.create_run_checkpoint(kind="turn_start", summary="selected request")
    assert selected is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    runtime.create_run_checkpoint(kind="node_boundary")
    frontend = RollbackSelectingReplUI(selected_checkpoint_id=selected.checkpoint_id, scope="conversation")

    await _handle_command("/rollback", runtime, frontend)

    assert frontend.checkpoint_view is not None
    assert [row.checkpoint_id for row in frontend.checkpoint_view.checkpoints] == [selected.checkpoint_id]
    assert _message_texts(runtime.history) == ["before"]


@pytest.mark.asyncio
async def test_rollback_hides_current_rollback_baseline_from_default_selection(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    first = runtime.create_run_checkpoint(kind="turn_start", summary="first request")
    assert first is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "first"}))
    second = runtime.create_run_checkpoint(kind="turn_start", summary="second request")
    assert second is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "second"}))

    result = runtime.rollback(second.checkpoint_id, restore_workspace=False)

    assert result.applied is True
    frontend = RecordingReplUI()
    await _handle_command("/checkpoints", runtime, frontend)
    output = "\n".join(frontend.info_messages)
    assert "first request" in output
    assert "second request" not in output

    rollback_frontend = RollbackSelectingReplUI(scope=None)
    await _handle_command("/rollback", runtime, rollback_frontend)
    assert rollback_frontend.checkpoint_view is not None
    assert [row.checkpoint_id for row in rollback_frontend.checkpoint_view.checkpoints] == [first.checkpoint_id]
    assert "rollback canceled." in rollback_frontend.info_messages

    explicit_frontend = RollbackSelectingReplUI(scope="conversation")
    await _handle_command(f"/rollback {second.checkpoint_id}", runtime, explicit_frontend)
    assert explicit_frontend.checkpoint_view is None
    assert explicit_frontend.info_messages == []


@pytest.mark.asyncio
async def test_rollback_cancel_target_selection(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start", summary="request")
    assert checkpoint is not None
    frontend = RollbackSelectingReplUI(selected_checkpoint_id=None, scope="conversation")
    frontend.selected_checkpoint_id = None

    async def cancel_selection(view: CheckpointsView) -> str | None:
        frontend.checkpoint_view = view
        return None

    frontend.select_checkpoint = cancel_selection

    await _handle_command("/rollback", runtime, frontend)

    assert "rollback canceled." in frontend.info_messages
    assert frontend.scope_requests == 0


@pytest.mark.asyncio
async def test_rollback_cancel_scope_selection(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    frontend = RollbackSelectingReplUI(scope=None)

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert "rollback canceled." in frontend.info_messages
    assert _message_texts(runtime.history) == ["before", "after"]


@pytest.mark.asyncio
async def test_rollback_scope_menu_gets_the_preview(tmp_path):
    # 预览是选范围时的判断依据，作为视图交给前端；它不再自己打进 scrollback。
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start", summary="write the file")
    assert checkpoint is not None
    _record_created_file_mutation(tmp_path, runtime, checkpoint.checkpoint_id, "new")
    frontend = RollbackSelectingReplUI(scope=None)

    await _handle_command("/rollback --last-turn", runtime, frontend)

    view = frontend.preview_view
    assert view is not None
    assert "write the file" in view.target_label
    assert [(change.action, change.path.endswith("created.txt")) for change in view.changes] == [("delete", True)]
    assert not any("file changes" in message for message in frontend.info_messages)


@pytest.mark.asyncio
async def test_rollback_canceled_notice_is_separated_from_history(tmp_path):
    # 选单擦除后 scrollback 的结尾还是上一条历史消息，而单行通知只补尾部空行
    # ——取消提示必须自己先结清前导空行，否则会贴在历史消息下面。
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    class OrderRecordingRollbackUI(RollbackSelectingReplUI):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.output: list[str] = []

        def print_info(self, message: str) -> None:
            super().print_info(message)
            self.output.append(message)

        def print_blank(self) -> None:
            self.output.append("")

    frontend = OrderRecordingRollbackUI(scope=None)
    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert frontend.output[:2] == ["", "rollback canceled."]


@pytest.mark.asyncio
async def test_rollback_conversation_only_keeps_workspace_files(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    target = _record_created_file_mutation(tmp_path, runtime, checkpoint.checkpoint_id, "new")
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    frontend = RollbackSelectingReplUI(scope="conversation")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert target.read_text(encoding="utf-8") == "new"
    assert _message_texts(runtime.history) == ["before"]
    assert runtime.run_store.list_workspace_mutations(runtime.run.id, after_sequence=checkpoint.sequence) == []
    assert frontend.info_messages == []


@pytest.mark.asyncio
async def test_rollback_all_restores_workspace_files(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    target = _record_created_file_mutation(tmp_path, runtime, checkpoint.checkpoint_id, "new")
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    frontend = RollbackSelectingReplUI(scope="all")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert not target.exists()
    assert _message_texts(runtime.history) == ["before"]
    # 文件那一半重打 transcript 看不出来（两种范围打出来的一模一样），所以留一行。
    assert frontend.info_messages == ["rollback applied: 1 file operation restored."]


@pytest.mark.asyncio
async def test_rollback_all_blocks_conflicts_but_conversation_only_applies(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "before"}))
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None
    target = _record_created_file_mutation(tmp_path, runtime, checkpoint.checkpoint_id, "new")
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "after"}))
    target.write_text("user changed it", encoding="utf-8")
    frontend = RollbackSelectingReplUI(scope="all")

    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert target.read_text(encoding="utf-8") == "user changed it"
    assert any("rollback blocked by conflicts" in message for message in frontend.info_messages)
    # 挡路的文件必须点名：预览随菜单擦掉了，这条消息是事后唯一的线索，
    # 也是 --force 会覆盖掉什么的说明。
    assert any(str(target) in message for message in frontend.info_messages)
    assert _message_texts(runtime.history) == ["before", "after"]

    frontend = RollbackSelectingReplUI(scope="conversation")
    await _handle_command("/rollback --last-turn", runtime, frontend)

    assert target.read_text(encoding="utf-8") == "user changed it"
    assert _message_texts(runtime.history) == ["before"]
