from __future__ import annotations

import asyncio

import pytest

from austere.core.persistence.plan_file import PLAN_URI_PREFIX, PlanFileStore
from austere.core.runtime.plan import (
    PLAN_ENTER_USED_KEY,
    activate_plan_mode,
    deactivate_plan_mode,
    get_plan_task,
    is_plan_active,
    plan_entered_by,
    set_plan_file,
)
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.implementations.plan_mode import (
    ENTER_PLAN_MODE_TOOL,
    EXIT_PLAN_MODE_TOOL,
    PLAN_MODE_ONLY_TOOLS,
    UPDATE_PLAN_TOOL,
    WRITE_PLAN_TOOL,
    PlanModeToolset,
)
from tests.helpers.plan_mode import (
    _first_party_plan_config,
    _plan_provider,
    _runtime,
)


class _StateData:
    __slots__ = ("data",)

    def __init__(self, data: dict):
        self.data = data


def test_exit_plan_mode_requires_active_plan_mode_and_plan_file():
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_exit")

    inactive = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert inactive.status == "error"
    assert "Not in plan mode" in inactive.text
    assert inactive.stop_batch is True

    state = _StateData(data)
    activate_plan_mode(state, "task")
    missing = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert missing.status == "error"
    assert "write_plan" in missing.text
    assert missing.stop_batch is True
    assert is_plan_active(state) is True

    wrote = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan\n1. Do it"}))
    assert wrote.status == "ok"
    # A legacy-shaped call still passing `plan` is tolerated (ignored), never a
    # TypeError: an invoker-synthesized error would not carry stop_batch.
    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {"plan": "ignored"}))
    assert ok.status == "ok"
    assert "approved" in ok.text
    assert f"{PLAN_URI_PREFIX}plan-1.md" in ok.text
    assert ok.stop_batch is True
    assert is_plan_active(state) is False
    assert plan_files.read_text("run_exit", "plan-1.md") == "Plan\n1. Do it"


def test_reentered_plan_mode_cannot_submit_previous_plan():
    # The session pointer, not file existence, gates submission: a second
    # planning session must not be able to submit (or even preview) the first
    # session's approved plan without drafting its own file.
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_reenter")
    toolset = PlanModeToolset(lambda: data, plan_files=plan_files, current_run_id=lambda: "run_reenter")
    state = _StateData(data)

    activate_plan_mode(state, "first task")
    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "old plan", "name": "plan-first.md"}))
    approved = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert approved.status == "ok"

    activate_plan_mode(state, "second task")
    stale = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert stale.status == "error"
    assert "this planning session" in stale.text
    assert stale.stop_batch is True
    assert is_plan_active(state) is True
    # Approval happens before the tool runs, so the panel preview must warn
    # instead of rendering the previous session's plan as if up for review.
    preview = toolset.preview_exit_plan_mode()
    assert preview.kind == "error"
    # update_plan is equally session-bound.
    blocked = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "old", "new_string": "new"}))
    assert blocked.status == "error"

    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "new plan", "name": "plan-second.md"}))
    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert ok.status == "ok"
    assert f"{PLAN_URI_PREFIX}plan-second.md" in ok.text
    # Using a different name leaves the first session's plan untouched.
    assert plan_files.read_text("run_reenter", "plan-first.md") == "old plan"
    assert plan_files.read_text("run_reenter", "plan-second.md") == "new plan"


def test_new_session_may_explicitly_rewrite_existing_named_plan():
    # Rewriting an existing name is a supported flow, not a bypass: the
    # pointer only blocks submitting content the current session never wrote.
    # This pins the overwrite semantics so a future maintainer doesn't
    # mistake them for a stale-plan hole.
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_rewrite")
    state = _StateData(data)

    activate_plan_mode(state, "first task")
    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "old", "name": "plan-auth.md"}))
    assert asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {})).status == "ok"

    activate_plan_mode(state, "second task")
    # Before this session writes, the existing file is not submittable.
    assert asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {})).status == "error"

    rewrote = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "new", "name": "plan-auth.md"}))
    assert rewrote.status == "ok"
    assert f"rewrote {PLAN_URI_PREFIX}plan-auth.md" in rewrote.text
    assert plan_files.read_text("run_rewrite", "plan-auth.md") == "new"

    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert ok.status == "ok"
    assert f"{PLAN_URI_PREFIX}plan-auth.md" in ok.text
    assert is_plan_active(state) is False


def test_exit_plan_mode_result_carries_plan_and_task_bridge():
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_approved")
    state = _StateData(data)

    activate_plan_mode(state, "task")
    content = "# Plan\n1. Read config\n2. Call API\n"
    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": content, "name": "plan-fix.md"}))
    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert ok.status == "ok"
    assert is_plan_active(state) is False
    # The ok result carries the approved plan document on display_metadata
    # (the UI-only display channel, never projected to the LLM; display_diff
    # stays diff-only and provider_metadata stays provider protocol data) so
    # the TUI can show what was approved on the unreviewed auto path, and
    # nudges the model to bridge into the task tools — conditionally, since
    # tool_selection may have filtered them out (not filtering-exempt).
    assert ok.display_diff == ""
    assert ok.provider_metadata == {}
    assert ok.display_metadata["plan_document"] == content
    assert "If the task tools are available" in ok.text
    assert "task_create" in ok.text


def test_write_plan_creates_and_rewrites_with_display_diff():
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_write")
    state = _StateData(data)

    inactive = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan"}))
    assert inactive.status == "error"
    assert "only available while in plan mode" in inactive.text

    activate_plan_mode(state, "task")
    empty = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "   "}))
    assert empty.status == "error"

    invalid = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan", "name": "a/b.md"}))
    assert invalid.status == "error"

    # First unnamed write auto-names the session file (plan-<n>.md).
    first = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan v1\n1. Read config\n"}))
    assert first.status == "ok"
    assert f"wrote {PLAN_URI_PREFIX}plan-1.md" in first.text
    # Not a review gate: drafting never stops the batch.
    assert first.stop_batch is False
    assert "+Plan v1" in first.display_diff
    assert plan_files.read_text("run_write", "plan-1.md") == "Plan v1\n1. Read config\n"

    # A later unnamed write keeps revising this session's pointer file.
    second = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan v2\n1. Retry\n"}))
    assert second.status == "ok"
    assert f"rewrote {PLAN_URI_PREFIX}plan-1.md" in second.text
    assert "-Plan v1" in second.display_diff
    assert "+Plan v2" in second.display_diff
    assert plan_files.read_text("run_write", "plan-1.md") == "Plan v2\n1. Retry\n"

    # An explicit name (".md" appended) redirects the session pointer.
    named = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Named plan\n", "name": "plan-fix-auth"}))
    assert named.status == "ok"
    assert f"wrote {PLAN_URI_PREFIX}plan-fix-auth.md" in named.text
    assert plan_files.read_text("run_write", "plan-fix-auth.md") == "Named plan\n"
    assert plan_files.list_names("run_write") == ["plan-1.md", "plan-fix-auth.md"]


def test_update_plan_mirrors_update_file_semantics():
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_update")
    state = _StateData(data)

    inactive = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "a", "new_string": "b"}))
    assert inactive.status == "error"
    assert "only available while in plan mode" in inactive.text

    activate_plan_mode(state, "task")
    no_file = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "a", "new_string": "b"}))
    assert no_file.status == "error"
    assert "write_plan" in no_file.text

    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Step A\nStep B\nStep A\n"}))

    identical = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "x", "new_string": "x"}))
    assert identical.status == "error"

    miss = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "Step C", "new_string": "X"}))
    assert miss.status == "error"
    assert "not found" in miss.text

    multi = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "Step A", "new_string": "Step Z"}))
    assert multi.status == "error"
    assert "matches 2 locations" in multi.text

    replaced_all = asyncio.run(
        provider.invoke(
            UPDATE_PLAN_TOOL,
            {"old_string": "Step A", "new_string": "Step Z", "replace_all": True},
        )
    )
    assert replaced_all.status == "ok"
    assert "2 replacements" in replaced_all.text
    assert replaced_all.stop_batch is False
    assert plan_files.read_text("run_update", "plan-1.md") == "Step Z\nStep B\nStep Z\n"

    single = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "Step B", "new_string": "Step Y"}))
    assert single.status == "ok"
    assert "1 replacement" in single.text
    assert "-Step B" in single.display_diff
    assert "+Step Y" in single.display_diff


@pytest.mark.parametrize("task", ["second entry", "", "   "])
def test_enter_plan_mode_is_idempotent_while_active(task):
    data: dict = {}
    provider = _plan_provider(lambda: data)
    state = _StateData(data)

    ok = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "first entry"}))
    assert ok.status == "ok"
    assert ok.data == {"entered": True}
    assert ok.stop_batch is True
    assert is_plan_active(state) is True
    assert get_plan_task(state) == "first entry"
    assert plan_entered_by(state) == "agent"
    set_plan_file(state, "plan-existing.md")
    original = {key: value.copy() if isinstance(value, dict) else value for key, value in data.items()}

    repeated = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": task}))
    assert repeated.status == "ok"
    assert repeated.data == {"entered": False}
    assert repeated.display_metadata == {"plan_entry": "already_active"}
    assert "Already in plan mode" in repeated.text
    assert repeated.stop_batch is True
    assert data == original


def test_enter_plan_mode_preserves_user_entered_session_and_unused_turn_budget():
    data: dict = {}
    provider = _plan_provider(lambda: data)
    state = _StateData(data)
    activate_plan_mode(state, "user task", entered_by="user")
    set_plan_file(state, "plan-current.md")
    original = data["plan"].copy()

    result = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {}))
    assert result.status == "ok"
    assert result.data == {"entered": False}
    assert result.stop_batch is True
    assert data["plan"] == original
    assert PLAN_ENTER_USED_KEY not in data


def test_enter_plan_mode_rejects_empty_task():
    provider = _plan_provider(dict)
    result = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "   "}))
    assert result.status == "error"
    assert result.stop_batch is True


def test_enter_plan_mode_limited_to_once_per_turn_and_reset_by_begin_turn(tmp_path):
    runtime = _runtime(tmp_path)
    data = runtime.run.state.data
    provider = _plan_provider(lambda: data)

    first = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "first entry"}))
    assert first.status == "ok"
    deactivate_plan_mode(runtime.run.state)  # simulate an approved exit

    second = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "second entry"}))
    assert second.status == "denied"
    assert "already entered this turn" in second.text
    assert second.stop_batch is True

    runtime.begin_turn("next user input")
    assert PLAN_ENTER_USED_KEY not in runtime.run.state.data
    third = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "third entry"}))
    assert third.status == "ok"


def test_first_party_assembly_registers_exit_always_and_enter_by_flag(tmp_path):
    without_state = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)]))
    names = {definition.name for definition in without_state.list()}
    assert ENTER_PLAN_MODE_TOOL not in names
    assert names.isdisjoint(PLAN_MODE_ONLY_TOOLS)

    with_enter = build_first_party_provider(_first_party_plan_config(tmp_path))
    names = {definition.name for definition in with_enter.list()}
    assert ENTER_PLAN_MODE_TOOL in names
    assert names >= PLAN_MODE_ONLY_TOOLS

    no_enter = build_first_party_provider(_first_party_plan_config(tmp_path, enter_plan_mode_enabled=False))
    names = {definition.name for definition in no_enter.list()}
    assert ENTER_PLAN_MODE_TOOL not in names
    # The drafting surface and the exit are always registered with plan mode:
    # a mode the user can enter must be draftable and exitable.
    assert names >= PLAN_MODE_ONLY_TOOLS


def test_first_party_assembly_requires_plan_file_store_with_plan_state(tmp_path):
    with pytest.raises(ValueError, match="plan_file_store"):
        build_first_party_provider(
            FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)], plan_state_provider=dict)
        )
    with pytest.raises(ValueError, match="current_run_id"):
        build_first_party_provider(_first_party_plan_config(tmp_path, current_run_id=None))
