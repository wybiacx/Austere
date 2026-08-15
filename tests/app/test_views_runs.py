from __future__ import annotations

from austere.app.views import (
    build_resume_candidates_view,
    build_runs_view,
)
from austere.core.context.history_store import HistoryStore
from austere.core.runtime.human import HumanStateKey
from austere.core.runtime.run import Run
from tests.helpers.app_views import (
    _runtime,
)
from tests.helpers.llm_messages import llm_from_dict


def test_runs_view_marks_human_pause_as_waiting(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    saved = runtime.save_run()

    runs = build_runs_view(runtime)

    assert [(run.run_id, run.graph_name, run.status, run.current_node) for run in runs.runs] == [
        (saved.run_id, "plannable_react", "waiting", "human")
    ]


def test_runs_view_marks_human_input_ready_as_incomplete(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.current_node = "human"
    runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
    runtime.run.state.data[HumanStateKey.HUMAN_INPUT_READY.value] = True
    saved = runtime.save_run()

    runs = build_runs_view(runtime)

    assert [(run.run_id, run.graph_name, run.status, run.current_node) for run in runs.runs] == [
        (saved.run_id, "plannable_react", "incomplete", "human")
    ]


def test_runs_view_shows_only_recent_runs_with_summary(tmp_path):
    runtime = _runtime(tmp_path)
    saved_ids: list[str] = []
    for index in range(12):
        runtime.run = Run(id=f"run-{index}", history=HistoryStore())
        runtime.history = runtime.run.history
        runtime.history.append_message(llm_from_dict({"role": "user", "content": f"request {index}"}))
        runtime.history.append_summary(f"summary {index}")
        saved = runtime.save_run()
        saved_ids.append(saved.run_id)

    runs = build_runs_view(runtime)

    assert len(runs.runs) == 5
    assert [run.run_id for run in runs.runs] == saved_ids[-5:]
    assert runs.runs[-1].summary == "summary 11"
    assert all(run.summary for run in runs.runs)


def test_resume_candidates_view_shows_all_loadable_runs_newest_first(tmp_path):
    runtime = _runtime(tmp_path)
    saved_ids: list[str] = []
    for run_id, status in (
        ("waiting-run", "waiting"),
        ("no-node-run", "incomplete"),
        ("done-run", "done"),
        ("resumable-run", "incomplete"),
        ("older-extra-run", "done"),
        ("newest-extra-run", "incomplete"),
    ):
        runtime.run = Run(id=run_id, history=HistoryStore())
        runtime.history = runtime.run.history
        runtime.history.append_message(llm_from_dict({"role": "user", "content": run_id}))
        if status == "waiting":
            runtime.run.state.current_node = "human"
            runtime.run.state.data[HumanStateKey.AWAITING_HUMAN.value] = True
        elif status == "done":
            runtime.run.state.done = True
        elif run_id in {"resumable-run", "newest-extra-run"}:
            runtime.run.state.current_node = "llm"
        saved_ids.append(runtime.save_run().run_id)

    runs = build_resume_candidates_view(runtime)

    assert len(runs.runs) == 6
    assert [run.run_id for run in runs.runs] == list(reversed(saved_ids))
    assert [(run.run_id, run.status, run.current_node) for run in runs.runs] == [
        ("newest-extra-run", "incomplete", "llm"),
        ("older-extra-run", "done", "-"),
        ("resumable-run", "incomplete", "llm"),
        ("done-run", "done", "-"),
        ("no-node-run", "incomplete", "-"),
        ("waiting-run", "waiting", "human"),
    ]
