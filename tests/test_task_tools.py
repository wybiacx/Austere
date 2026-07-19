from __future__ import annotations

import pytest

from austere.core.tools.assembly.first_party import (
    FirstPartyToolConfig,
    build_first_party_provider,
)
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.implementations.tasks import build_tasks_provider, task_tools_instruction

_TASK_TOOLS = {"task_create", "task_list", "task_get", "task_update"}


def _provider():
    state: dict = {}
    return build_tasks_provider(lambda: state), state


# --- registration --------------------------------------------------------


def test_tools_are_safe_builtins():
    provider, _ = _provider()
    by_name = {d.name: d for d in provider.list()}
    assert set(by_name) == _TASK_TOOLS
    for definition in by_name.values():
        assert definition.risk == RiskLevel.SAFE
        assert definition.category == ToolCategory.BUILTIN
        # Task tracking is an execution concern (SAFE but not side-effect
        # free): every task tool stays out of the plan-mode surface.
        assert definition.planning.available is False


def test_first_party_includes_tasks_only_when_state_provider_set(tmp_path):
    workspace = [str(tmp_path)]
    without = build_first_party_provider(FirstPartyToolConfig(workspace=workspace))
    assert _TASK_TOOLS.isdisjoint({d.name for d in without.list()})

    state: dict = {}
    with_tasks = build_first_party_provider(
        FirstPartyToolConfig(workspace=workspace, task_state_provider=lambda: state)
    )
    assert _TASK_TOOLS.issubset({d.name for d in with_tasks.list()})


def test_task_tools_instruction_carries_when_to_use_and_status_rules():
    source = task_tools_instruction()
    assert source.name == "task_tools"
    assert 57 < source.priority < 70  # after skills, before safety
    content = source.content
    assert "substantial multi-step work" in content
    assert "user-visible goals" in content
    assert "call task_list first" in content
    assert "build the task graph before execution" in content
    assert "known user-visible work-unit tasks" in content
    assert "add blockedBy/blocks dependencies" in content
    assert "completed only when it is truly done" in content
    assert "Keep blocked tasks truthful" in content
    assert "blockedBy" in content
    assert "lowest id first" in content
    assert "before the final response" in content


def test_task_tool_descriptions_guide_work_unit_graph_setup():
    provider, _ = _provider()
    by_name = {d.name: d for d in provider.list()}

    create = by_name["task_create"]
    assert "one user-visible work-unit task" in create.description
    assert "known task list first" in create.description
    assert "umbrella task" in create.schema["properties"]["description"]["description"]

    update = by_name["task_update"]
    assert "dependencies after tasks are created" in update.description
    assert "link the dependency graph" in update.schema["properties"]["addBlockedBy"]["description"]

    listed = by_name["task_list"]
    assert "reuse existing tracked work" in listed.description
    assert "pick the next unblocked task" in listed.description


# --- create / list / get -------------------------------------------------


@pytest.mark.asyncio
async def test_create_assigns_incrementing_ids_and_persists_to_state():
    provider, state = _provider()

    first = await provider.invoke("task_create", {"subject": "A", "description": "do a"})
    second = await provider.invoke("task_create", {"subject": "B", "description": "do b"})

    assert first.status == "ok"
    assert first.data["id"] == "1"
    assert second.data["id"] == "2"
    assert first.data["status"] == "pending"
    # State is written through the live data dict so it persists with the run.
    assert set(state["tasks"]["items"]) == {"1", "2"}


@pytest.mark.asyncio
async def test_active_form_defaults_to_subject():
    provider, _ = _provider()
    default = await provider.invoke("task_create", {"subject": "Ship it", "description": "x"})
    assert default.data["activeForm"] == "Ship it"
    explicit = await provider.invoke(
        "task_create",
        {"subject": "Ship it", "description": "x", "activeForm": "Shipping it"},
    )
    assert explicit.data["activeForm"] == "Shipping it"


@pytest.mark.asyncio
async def test_returned_data_is_a_snapshot_not_a_live_reference():
    provider, _ = _provider()
    created = await provider.invoke("task_create", {"subject": "A", "description": "do a"})
    # A later mutation must not retroactively change an earlier observation's data.
    await provider.invoke("task_update", {"taskId": "1", "status": "completed"})
    assert created.data["status"] == "pending"


@pytest.mark.asyncio
async def test_create_requires_subject_and_description():
    provider, _ = _provider()
    blank = await provider.invoke("task_create", {"subject": "  ", "description": "x"})
    assert blank.status == "error"
    missing = await provider.invoke("task_create", {"subject": "x", "description": ""})
    assert missing.status == "error"


@pytest.mark.asyncio
async def test_list_summaries_and_empty():
    provider, _ = _provider()
    empty = await provider.invoke("task_list", {})
    assert empty.status == "ok"
    assert empty.data == []

    await provider.invoke("task_create", {"subject": "A", "description": "do a"})
    listed = await provider.invoke("task_list", {})
    assert listed.data[0] == {
        "id": "1",
        "subject": "A",
        "status": "pending",
        "owner": "",
        "blockedBy": [],
    }


@pytest.mark.asyncio
async def test_get_unknown_returns_error_with_hint():
    provider, _ = _provider()
    result = await provider.invoke("task_get", {"taskId": "99"})
    assert result.status == "error"
    assert "Hint:" in result.text


# --- update --------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_fields_and_metadata_null_deletes_key():
    provider, _ = _provider()
    await provider.invoke("task_create", {"subject": "A", "description": "do a"})

    await provider.invoke(
        "task_update",
        {"taskId": "1", "subject": "A2", "metadata": {"k": "v", "x": 1}},
    )
    after = await provider.invoke("task_update", {"taskId": "1", "metadata": {"x": None}})
    assert after.data["subject"] == "A2"
    assert after.data["metadata"] == {"k": "v"}


@pytest.mark.asyncio
async def test_update_invalid_status_rejected():
    provider, _ = _provider()
    await provider.invoke("task_create", {"subject": "A", "description": "do a"})
    result = await provider.invoke("task_update", {"taskId": "1", "status": "bogus"})
    assert result.status == "error"


@pytest.mark.asyncio
async def test_dependencies_are_bidirectional():
    provider, _ = _provider()
    await provider.invoke("task_create", {"subject": "A", "description": "do a"})
    await provider.invoke("task_create", {"subject": "B", "description": "do b"})

    # Task 2 is blocked by task 1.
    await provider.invoke("task_update", {"taskId": "2", "addBlockedBy": ["1"]})

    task1 = (await provider.invoke("task_get", {"taskId": "1"})).data
    task2 = (await provider.invoke("task_get", {"taskId": "2"})).data
    assert task2["blockedBy"] == ["1"]
    assert task1["blocks"] == ["2"]


@pytest.mark.asyncio
async def test_add_dependency_to_unknown_id_errors():
    provider, _ = _provider()
    await provider.invoke("task_create", {"subject": "A", "description": "do a"})
    result = await provider.invoke("task_update", {"taskId": "1", "addBlockedBy": ["99"]})
    assert result.status == "error"


@pytest.mark.asyncio
async def test_blocked_task_cannot_be_started_or_claimed_until_blocker_done():
    provider, _ = _provider()
    await provider.invoke("task_create", {"subject": "A", "description": "do a"})
    await provider.invoke("task_create", {"subject": "B", "description": "do b"})
    await provider.invoke("task_update", {"taskId": "2", "addBlockedBy": ["1"]})

    blocked_start = await provider.invoke("task_update", {"taskId": "2", "status": "in_progress"})
    assert blocked_start.status == "error"
    blocked_claim = await provider.invoke("task_update", {"taskId": "2", "owner": "agent"})
    assert blocked_claim.status == "error"

    # Finish the blocker, then claiming/starting succeeds.
    await provider.invoke("task_update", {"taskId": "1", "status": "completed"})
    ok = await provider.invoke("task_update", {"taskId": "2", "status": "in_progress", "owner": "agent"})
    assert ok.status == "ok"
    assert ok.data["status"] == "in_progress"
    assert ok.data["owner"] == "agent"


@pytest.mark.asyncio
async def test_delete_removes_task_and_cleans_references():
    provider, _ = _provider()
    await provider.invoke("task_create", {"subject": "A", "description": "do a"})
    await provider.invoke("task_create", {"subject": "B", "description": "do b"})
    await provider.invoke("task_update", {"taskId": "2", "addBlockedBy": ["1"]})

    deleted = await provider.invoke("task_update", {"taskId": "1", "status": "deleted"})
    assert deleted.status == "ok"

    gone = await provider.invoke("task_get", {"taskId": "1"})
    assert gone.status == "error"
    task2 = (await provider.invoke("task_get", {"taskId": "2"})).data
    assert task2["blockedBy"] == []


@pytest.mark.asyncio
async def test_results_carry_full_roster_in_provider_metadata():
    provider, _ = _provider()
    await provider.invoke("task_create", {"subject": "A", "description": "do a"})
    created = await provider.invoke("task_create", {"subject": "B", "description": "do b"})
    # Every successful task tool carries the full current roster for the TUI panel.
    assert created.provider_metadata["tasks"] == [
        {"id": "1", "status": "pending", "subject": "A"},
        {"id": "2", "status": "pending", "subject": "B"},
    ]

    updated = await provider.invoke("task_update", {"taskId": "1", "status": "in_progress"})
    roster = updated.provider_metadata["tasks"]
    assert roster[0] == {"id": "1", "status": "in_progress", "subject": "A"}
    assert len(roster) == 2


@pytest.mark.asyncio
async def test_update_unknown_task_returns_error_with_hint():
    provider, _ = _provider()
    result = await provider.invoke("task_update", {"taskId": "99", "status": "completed"})
    assert result.status == "error"
    assert "Hint:" in result.text
