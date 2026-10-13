"""Real-subprocess contract: opening a run with a pending rollback and resolving it."""

from __future__ import annotations

import pytest

import austere
from austere.core.llm import LLMFactory
from austere.host import protocol
from tests.helpers.host_process import HostProcess
from tests.helpers.rollback import _prepare_pending_rollback
from tests.helpers.sdk_api import _FinalOnlyLLM


async def _seed_pending_rollback(monkeypatch, tmp_path) -> str:
    """Leave a prepared rollback in the same home the host process will use."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _FinalOnlyLLM()))
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    config = austere.ClientConfig(
        provider="deepseek", workspace=workspace, home=tmp_path / "home", read_settings=False, memory_enabled=False
    )
    async with austere.Client(config) as seed:
        _prepare_pending_rollback(seed._runtime)
        return seed.run_id


def _reason(error: dict) -> str:
    return error["data"]["reason"]


@pytest.mark.asyncio
async def test_abandon_a_pending_rollback_then_continue(monkeypatch, tmp_path):
    run_id = await _seed_pending_rollback(monkeypatch, tmp_path)
    with HostProcess(tmp_path, [{"text": "back to work"}]) as host:
        opened = host.open({"memory_enabled": False}, run_id=run_id)
        assert protocol.validate(opened, protocol.SessionOpenResult) == []
        assert (opened["session"]["state"], opened["session"]["can_resume"]) == ("incomplete", False)
        assert "rollback_pending" in [w["code"] for w in opened["session"]["warnings"]]
        assert (opened["recovery"]["phase"], opened["recovery"]["pending"]) == ("prepared", True)
        assert opened["state"]["state"] == "recovery_required"

        assert _reason(host.call_error("turn.start", {"text": "hi"})) == "recovery_required"
        assert _reason(host.call_error("turn.resume")) == "recovery_required"
        assert host.call("recovery.get")["recovery"]["pending"] is True

        abandoned = host.call("recovery.abandon")["recovery"]
        assert (abandoned["phase"], abandoned["pending"]) == ("abandoned", False)
        assert host.call("session.get_state")["state"] == "idle"
        host.call("turn.start", {"text": "hi"})
        assert host.next_event("turn.finished")["result"]["answer"] == "back to work"


@pytest.mark.asyncio
async def test_retry_completes_a_pending_rollback(monkeypatch, tmp_path):
    run_id = await _seed_pending_rollback(monkeypatch, tmp_path)
    with HostProcess(tmp_path) as host:
        host.open({"memory_enabled": False}, run_id=run_id)
        retried = host.call("recovery.retry", {"force": False})["recovery"]
        assert protocol.validate(retried, protocol.RecoveryInfo) == []
        assert (retried["phase"], retried["pending"]) == ("committed", False)
        assert host.call("session.get_state")["state"] == "idle"
        contents = [m["content"] for m in host.call("session.history")["messages"]]
        assert "after" not in contents
        closed = host.call("session.close")
        assert closed["save_error"] is None
        assert host.wait_exit() == 0


@pytest.mark.asyncio
async def test_closing_keeps_an_unresolved_rollback_for_the_next_process(monkeypatch, tmp_path):
    run_id = await _seed_pending_rollback(monkeypatch, tmp_path)
    with HostProcess(tmp_path) as host:
        host.open({"memory_enabled": False}, run_id=run_id)
        closed = host.call("session.close")
        assert closed == {"saved": True, "save_error": None, "close_error": None}
        assert host.wait_exit() == 0

    with HostProcess(tmp_path) as reopened:
        opened = reopened.open({"memory_enabled": False}, run_id=run_id)
        assert opened["state"]["state"] == "recovery_required"
        assert opened["recovery"]["pending"] is True
