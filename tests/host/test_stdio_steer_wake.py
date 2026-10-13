"""Real-subprocess contract: steer delivery and return, notifications and auto wake."""

from __future__ import annotations

import time

from tests.helpers.host_process import HostProcess

NOTICE = {"source": "backtest-service", "text": "Backtest #17 finished: Sharpe 1.4"}


def _reason(error: dict) -> str:
    return error["data"]["reason"]


def _saw(host: HostProcess, text: str, *, call: int) -> bool:
    return any(text in entry for entry in host.llm_calls()[call - 1]["texts"])


def test_accepted_steer_is_delivered_in_the_same_turn(tmp_path):
    gate = tmp_path / "gate"
    with HostProcess(tmp_path, [{"wait_file": str(gate), "text": "answer 1"}, {"text": "answer 2"}]) as host:
        host.open()
        accepted = host.call("turn.start", {"text": "review the code"})
        host.next_event("turn.started")
        steer = host.call("turn.steer", {"text": "also check the tests"})
        assert steer["status"] == "accepted" and steer["steer_id"]
        gate.touch()

        delivered = host.next_event("steer.delivered")
        assert (delivered["steer_id"], delivered["text"], delivered["turn_id"]) == (
            steer["steer_id"],
            "also check the tests",
            accepted["turn_id"],
        )
        finished = host.next_event("turn.finished")
        assert finished["result"]["answer"] == "answer 2"
        assert host.events("steer.returned") == []
        assert host.methods().count("turn.started") == 1
        assert _saw(host, "also check the tests", call=2)


def test_steers_not_delivered_before_a_stop_are_returned_in_order(tmp_path):
    with HostProcess(tmp_path, [{"wait_file": str(tmp_path / "never")}]) as host:
        host.open()
        accepted = host.call("turn.start", {"text": "work"})
        host.next_event("turn.started")
        assert host.call("turn.steer", {"text": "first"})["status"] == "accepted"
        assert host.call("turn.steer", {"text": "second"})["status"] == "accepted"
        host.call("turn.stop")

        returned = host.next_event("steer.returned")
        assert returned == {
            "session_id": "sess-1",
            "run_id": accepted["run_id"],
            "turn_id": accepted["turn_id"],
            "texts": ["first", "second"],
        }
        finished = host.next_event("turn.finished")
        assert "returned_steers" not in finished["result"]
        methods = host.methods()
        assert methods.index("steer.returned") < methods.index("turn.finished")


def test_steer_outside_a_turn(tmp_path):
    with HostProcess(tmp_path) as host:
        host.open()
        assert host.call("turn.steer", {"text": "hello?"}) == {"status": "no_turn", "steer_id": ""}
        assert _reason(host.call_error("turn.steer", {"text": "  "})) == "configuration_error"


def test_notification_wakes_an_idle_session(tmp_path):
    with HostProcess(tmp_path, [{"text": "noted the backtest"}]) as host:
        host.open()
        assert host.call("session.notify", NOTICE) == {}

        started = host.next_event("turn.started")
        assert started["trigger"] == "wake"
        finished = host.next_event("turn.finished")
        assert (finished["turn_id"], finished["result"]["answer"]) == (started["turn_id"], "noted the backtest")
        assert _saw(host, "Backtest #17 finished", call=1)
        state = host.call("session.get_state")
        assert (state["state"], state["wake_pending"], state["last_status"]) == ("idle", False, "completed")


def test_turn_start_during_a_wake_turn_is_busy(tmp_path):
    gate = tmp_path / "gate"
    with HostProcess(tmp_path, [{"wait_file": str(gate), "text": "woke"}, {"text": "user turn"}]) as host:
        host.open()
        host.call("session.notify", NOTICE)
        assert host.next_event("turn.started")["trigger"] == "wake"

        busy = host.call_error("turn.start", {"text": "my message"})
        assert (_reason(busy), busy["data"]["busy_with"]) == ("busy", "turn")
        assert host.call("session.get_state")["turn_trigger"] == "wake"
        gate.touch()
        assert host.next_event("turn.finished")["result"]["answer"] == "woke"

        accepted = host.call("turn.start", {"text": "my message"})
        assert accepted["trigger"] == "message"
        assert host.next_event("turn.finished")["result"]["answer"] == "user turn"


def test_without_auto_wake_notifications_wait_for_the_next_turn(tmp_path):
    with HostProcess(tmp_path, [{"text": "saw it"}]) as host:
        state = host.open(auto_wake=False)["state"]
        assert state["auto_wake"] is False
        host.call("session.notify", NOTICE)
        assert host.call("session.get_state")["wake_pending"] is True
        time.sleep(0.5)
        assert "turn.started" not in host.methods()

        assert host.call("turn.start", {"text": "anything new?"})["trigger"] == "message"
        assert host.next_event("turn.finished")["result"]["answer"] == "saw it"
        assert _saw(host, "Backtest #17 finished", call=1)
        assert host.call("session.get_state")["wake_pending"] is False


def test_failed_wake_turn_suspends_auto_wake_until_the_next_notification(tmp_path):
    responses = [{"raise": "model exploded"}, {"text": "recovered on wake"}]
    with HostProcess(tmp_path, responses) as host:
        host.open({"retry_delays": [0.01]})
        host.call("session.notify", NOTICE)
        failed = host.next_event("turn.finished")
        assert failed["result"]["status"] == "error"
        error = host.next_event("session.error")
        assert (error["reason"], error["turn_id"]) == ("auto_wake_suspended", failed["turn_id"])
        assert host.call("session.get_state")["auto_wake_suspended"] is True
        time.sleep(0.5)
        assert host.methods().count("turn.started") == 1

        host.call("session.notify", {"source": "backtest-service", "text": "Backtest #18 finished"})
        started = host.next_event("turn.started")
        assert started["trigger"] == "wake"
        assert host.next_event("turn.finished")["result"]["answer"] == "recovered on wake"
        assert host.call("session.get_state")["auto_wake_suspended"] is False
