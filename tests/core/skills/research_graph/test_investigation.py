import copy
import json
import subprocess
import sys

import pytest

from tests.helpers.research import SCRIPT, GraphStore, ResearchGraph, prepare_update
from tests.helpers.research_v2 import factory_changes, factory_graph

# The helper loads the portable package before its modules can be imported.
# isort: split
from research_graph.answers import build_answer
from research_graph.investigation import available_results, discriminators, status, stop_reason
from research_graph.versions import at_revision


def create(tmp_path):
    store = GraphStore(tmp_path)
    graph = factory_graph()
    store.import_graph(graph)
    return store, graph


def update(store, graph, ops):
    store.update(graph["id"], graph["revision"], ops, "Reassess case")
    return store.load(graph["id"])


def calculate(store, graph):
    return store.solve(
        graph["id"],
        graph["revision"],
        "Compute declared class",
        branch_id="branch",
        intervention_id="no_rain",
        outcome="S",
    )


def run_cli(store, *args, success=True):
    completed = subprocess.run(
        [sys.executable, "-I", "-S", str(SCRIPT), "--root", str(store.root), *args], capture_output=True, text=True
    )
    assert (completed.returncode == 0) == success, completed.stderr
    return json.loads(completed.stdout if success else completed.stderr)


@pytest.mark.parametrize(
    ("conditions", "level"),
    [
        ([], "known_disagreement"),
        ([{"world": "baseline", "variable": "R", "allowed": [True]}], "known_disagreement"),
        ([{"world": "intervention", "variable": "R", "allowed": [True]}], "scenario_incompatible"),
    ],
)
def test_cli_scenario_persistence_solve_and_report(tmp_path, conditions, level):
    store, graph = create(tmp_path / "graphs")
    scenario = {
        "id": "scenario",
        "label": "Conditional rainy day",
        "specification_id": "spec",
        "horizon": "One day",
        "conditions": conditions,
        "verification_indicators": ["Rain log"],
        "assumption_ids": ["base"],
    }
    input_path = tmp_path / "scenario.json"
    input_path.write_text(json.dumps(scenario))
    run_cli(
        store,
        "scenario",
        "add",
        graph["id"],
        "--expected-revision",
        graph["revision"],
        "--reason",
        "Declare scenario conditions",
        "--input",
        str(input_path),
    )
    graph = store.load(graph["id"])
    assert graph["scenarios"]["scenario"]["conditions"] == conditions
    target = {**graph["investigations"]["case"]["targets"][0], "kind": "scenario", "scenario_id": "scenario"}
    graph = update(
        store,
        graph,
        [{"op": "patch", "collection": "investigations", "id": "case", "set": {"targets": [target]}}],
    )
    result = run_cli(
        store,
        "solve",
        graph["id"],
        "--branch",
        "branch",
        "--intervention",
        "no_rain",
        "--outcome",
        "S",
        "--scenario",
        "scenario",
        "--expected-revision",
        graph["revision"],
        "--reason",
        "Compute scenario",
    )
    assert result["result"]["level"] == level
    assert run_cli(store, "graph", "status", graph["id"])["ready_to_report"]
    report = run_cli(
        store,
        "report",
        graph["id"],
        "--expected-revision",
        result["revision"],
        "--reason",
        "Deliver conditional result",
        "--stop-reason",
        "scope_resolved",
    )
    assert report["answer"]["stop_reason"] == "scope_resolved"
    assert report["answer"]["computations"][0]["result"]["level"] == level
    ResearchGraph(store.load(graph["id"])).validate()


def test_blank_mechanism_conditions_remain_invalid():
    changes = factory_changes()
    changes["mechanisms"] = [
        {
            "id": "mechanism",
            "premise_ids": ["event"],
            "conclusion_id": "event",
            "mechanism": "Candidate explanation",
            "conditions": "   ",
        }
    ]
    with pytest.raises(ValueError, match=r"mechanism\.conditions must not be empty"):
        prepare_update({}, changes=changes, reason="Reject missing mechanism conditions")


def test_cli_empty_partial_search_requires_target_disposition(tmp_path):
    store, graph = create(tmp_path)
    result = run_cli(
        store,
        "solve",
        graph["id"],
        "--branch",
        "branch",
        "--intervention",
        "no_rain",
        "--outcome",
        "S",
        "--max-checks",
        "1",
        "--expected-revision",
        graph["revision"],
        "--reason",
        "Bound the search",
    )
    assert result["result"]["level"] == "no_witness"
    assert result["result"]["enumeration_status"] == "partial"
    state = run_cli(store, "graph", "status", graph["id"])
    assert not state["target_coverage"][0]["covered"]
    assert not state["target_coverage"][0]["basis_ids"]
    assert not state["ready_to_report"]
    run_cli(
        store,
        "report",
        graph["id"],
        "--expected-revision",
        result["revision"],
        "--reason",
        "Cannot claim completion",
        "--stop-reason",
        "scope_resolved",
        success=False,
    )
    assert store.load(graph["id"])["revision"] == result["revision"]
    report = run_cli(
        store,
        "report",
        graph["id"],
        "--expected-revision",
        result["revision"],
        "--reason",
        "Budget exhausted",
        "--stop-reason",
        "budget",
    )
    assert report["answer"]["stop_reason"] == "budget"
    assert report["answer"]["computations"][0]["id"] == result["computation_id"]
    graph = store.load(graph["id"])
    target = {
        **graph["investigations"]["case"]["targets"][0],
        "disposition": "bounded",
        "reason": "No witness within this search budget",
        "gap_ids": ["search_gap"],
    }
    graph = update(
        store,
        graph,
        [
            {
                "op": "add",
                "collection": "gaps",
                "record": {
                    "id": "search_gap",
                    "kind": "search",
                    "question": "Which backgrounds are compatible?",
                    "target_ids": [target["id"]],
                    "critical": True,
                },
            },
            {"op": "patch", "collection": "investigations", "id": "case", "set": {"targets": [target]}},
        ],
    )
    assert status(graph)["ready_to_report"]
    assert not status(graph)["target_coverage"][0]["covered"]
    assert status(graph)["target_coverage"][0]["disposed"]


@pytest.mark.parametrize(
    ("max_checks", "level", "completeness"),
    [(8, "candidate_agreement", "lower_bound"), (9, "known_disagreement", "exact"), (10000, "incompatible", "exact")],
)
def test_checked_witnesses_and_proven_incompatibility_cover_targets(tmp_path, max_checks, level, completeness):
    changes = factory_changes()
    if level == "incompatible":
        changes["acceptances"][0]["constraints"].append({"kind": "fact", "variable": "S", "allowed": [False]})
    graph = prepare_update({}, changes=changes, reason="Declare computation inputs")["after"]
    store = GraphStore(tmp_path)
    store.import_graph(graph)
    result = store.solve(
        graph["id"],
        graph["revision"],
        "Check bounded coverage",
        branch_id="branch",
        intervention_id="no_rain",
        outcome="S",
        max_checks=max_checks,
    )
    assert result["result"]["level"] == level
    assert result["result"]["result_status"] == completeness
    graph = store.load(graph["id"])
    assert status(graph)["target_coverage"][0]["basis_ids"] == [result["computation_id"]]
    assert status(graph)["ready_to_report"]
    report = store.report(graph["id"], graph["revision"], "Deliver scoped result", "scope_resolved")
    assert report["answer"]["computations"][0]["result"]["level"] == level


@pytest.mark.parametrize(
    ("gap_targets", "ready"),
    [
        (["counterfactual"], True),
        (["new_fact_target"], False),
        ([], False),
        (["counterfactual", "new_fact_target"], False),
    ],
)
def test_gap_readiness_follows_current_investigation_scope(tmp_path, gap_targets, ready):
    store, graph = create(tmp_path)
    calculate(store, graph)
    graph = store.load(graph["id"])
    ops = task_ops()
    ops[1]["record"].update(
        status="exhausted",
        reason="Available archive checked",
        coverage="Only the supplied archive",
    )
    graph = update(store, graph, ops)
    assert status(graph)["ready_to_report"]
    graph = update(
        store,
        graph,
        [
            {
                "op": "add",
                "collection": "investigations",
                "record": {
                    "id": "new_case",
                    "original_question": "Was production stopped?",
                    "scope": "Operating log",
                    "horizon": "One day",
                    "status": "ready",
                    "acceptance_criteria": ["Confirm the observed shutdown"],
                    "targets": [{"id": "new_fact_target", "kind": "fact", "node_id": "event"}],
                },
            },
            {"op": "patch", "collection": "gaps", "id": "gap", "set": {"target_ids": gap_targets}},
            {"op": "patch", "collection": "metadata", "set": {"investigation_id": "new_case"}},
        ],
    )
    state = run_cli(store, "graph", "status", graph["id"])
    assert state["target_coverage"][0]["covered"]
    assert state["critical_task_ids"] == []
    assert state["critical_gap_ids"] == ([] if ready else ["gap"])
    assert state["ready_to_report"] is ready
    report = run_cli(
        store,
        "report",
        graph["id"],
        "--expected-revision",
        graph["revision"],
        "--reason",
        "Deliver current investigation",
        "--stop-reason",
        "scope_resolved",
        success=ready,
    )
    if ready:
        assert report["answer"]["investigation"]["id"] == "new_case"
        assert report["answer"]["stop_reason"] == "scope_resolved"
    assert store.load(graph["id"])["gaps"]["gap"] == graph["gaps"]["gap"]


def test_history_reconstructs_content_and_rejects_mutating_current_version(tmp_path):
    store, graph = create(tmp_path)
    previous = copy.deepcopy(graph)
    graph = update(
        store, graph, [{"op": "patch", "collection": "sources", "id": "source", "set": {"title": "Corrected title"}}]
    )
    restored = at_revision(graph, previous["revision"])
    assert restored == previous
    ResearchGraph(restored).validate()
    assert graph["sources"]["source"]["version"] == 2
    assert graph["versions"]["source"]["1"]["record"]["title"] == "Constructed operating log"
    graph["sources"]["source"]["title"] = "Edited behind CLI"
    with pytest.raises(ValueError, match="immutable version"):
        ResearchGraph(graph).validate()


def test_retraction_invalidates_computation_and_report_without_erasing_evidence(tmp_path):
    store, graph = create(tmp_path)
    calculation = calculate(store, graph)
    graph = store.load(graph["id"])
    report = store.report(graph["id"], graph["revision"], "Deliver finite result", "scope_resolved")
    graph = store.load(graph["id"])
    historical = graph["revision"]
    assert status(graph)["ready_to_report"]
    graph = update(store, graph, [{"op": "retire", "collection": "assumptions", "id": "base"}])
    assert not available_results(graph)
    assert graph["computations"][calculation["computation_id"]]["stale"]
    assert graph["reports"][report["report_id"]]["stale"]
    assert not graph["evidence"]["observed"].get("stale")
    assert not status(graph)["ready_to_report"]
    old = at_revision(graph, historical)
    assert available_results(old)
    ResearchGraph(old).validate()
    with pytest.raises(ValueError, match="computed"):
        update(store, graph, [{"op": "review", "collection": "computations", "id": calculation["computation_id"]}])
    with pytest.raises(ValueError, match="invalid input"):
        update(store, graph, [{"op": "review", "collection": "specifications", "id": "spec"}])


def test_discriminators_switch_from_fact_to_mechanism(tmp_path):
    store, graph = create(tmp_path)
    calculate(store, graph)
    graph = store.load(graph["id"])
    assert any(item["next_kind"] == "fact" for item in discriminators(graph))
    constraints = [*graph["acceptances"]["facts"]["constraints"], {"kind": "fact", "variable": "P", "allowed": [True]}]
    graph = update(
        store,
        graph,
        [
            {"op": "patch", "collection": "acceptances", "id": "facts", "set": {"constraints": constraints}},
            {"op": "review", "collection": "branches", "id": "branch"},
        ],
    )
    assert not graph["branches"]["branch"].get("stale")
    calculate(store, graph)
    graph = store.load(graph["id"])
    assert discriminators(graph)
    assert all(
        item["next_kind"] == "mechanism" and not item["observable_differences"] for item in discriminators(graph)
    )


def task_ops():
    return [
        {
            "op": "add",
            "collection": "gaps",
            "record": {
                "id": "gap",
                "kind": "mechanism",
                "question": "Which power mechanism applies?",
                "target_ids": ["counterfactual"],
                "affected_ids": ["base"],
                "critical": True,
            },
        },
        {
            "op": "add",
            "collection": "tasks",
            "record": {
                "id": "task",
                "gap_id": "gap",
                "action": "Read maintenance log",
                "target_ids": ["counterfactual"],
                "critical": True,
                "status": "pending",
            },
        },
    ]


def test_critical_tasks_stop_reasons_and_reopening(tmp_path):
    store, graph = create(tmp_path)
    calculate(store, graph)
    graph = store.load(graph["id"])
    graph = update(store, graph, task_ops())
    assert not status(graph)["ready_to_report"]
    with pytest.raises(ValueError):
        stop_reason(graph, "scope_resolved")
    assert stop_reason(graph, "budget") == "budget"
    graph = update(
        store,
        graph,
        [
            {
                "op": "patch",
                "collection": "tasks",
                "id": "task",
                "set": {"status": "blocked", "reason": "Source unavailable"},
            }
        ],
    )
    assert stop_reason(graph) == "limited"
    graph = update(
        store,
        graph,
        [
            {
                "op": "patch",
                "collection": "tasks",
                "id": "task",
                "set": {
                    "status": "exhausted",
                    "reason": "Available scope searched",
                    "coverage": "One local maintenance archive, current snapshot",
                },
            }
        ],
    )
    assert status(graph)["ready_to_report"]
    assert stop_reason(graph, "budget") == "scope_resolved"
    graph = update(
        store,
        graph,
        [{"op": "patch", "collection": "assumptions", "id": "base", "set": {"rationale": "Reconsider mechanism"}}],
    )
    assert graph["tasks"]["task"]["status"] == "pending"
    assert graph["gaps"]["gap"]["status"] == "open"


@pytest.mark.parametrize("response_status", ["no_match", "unavailable", "timeout", "partial"])
def test_probe_failure_records_do_not_become_facts_and_duplicate_requires_reason(tmp_path, response_status):
    store, graph = create(tmp_path)
    graph = update(store, graph, task_ops())
    probe = {
        "id": "probe",
        "task_id": "task",
        "interface": "local-log",
        "parameters": {"query": "power"},
        "scope": "one archive",
        "window": "one day",
        "requested_snapshot": "current",
        "snapshot": "v1",
        "called_at": "2026-09-19",
        "status": response_status,
        "coverage": "Only maintenance archive",
        "truncated": response_status == "partial",
        "response": "No usable mechanism evidence",
    }
    graph = update(store, graph, [{"op": "add", "collection": "probes", "record": probe}])
    assert len(graph["acceptances"]) == 1
    assert graph["tasks"]["task"]["status"] == "pending"
    probe["id"] = "probe2"
    with pytest.raises(ValueError, match="duplicate probe"):
        update(store, graph, [{"op": "add", "collection": "probes", "record": probe}])
    probe["retry_reason"] = "Source operator announced restored access"
    graph = update(store, graph, [{"op": "add", "collection": "probes", "record": probe}])
    assert len(graph["probes"]) == 2


def test_v1_is_rejected_without_touching_file(tmp_path):
    store, graph = create(tmp_path)
    graph["schema_version"] = 1
    path = store.path(graph["id"])
    content = json.dumps(graph)
    path.write_text(content)
    with pytest.raises(ValueError, match="unsupported"):
        store.load(graph["id"])
    assert path.read_text() == content


def test_same_batch_task_disposition_is_not_overwritten_by_invalidation(tmp_path):
    store, graph = create(tmp_path)
    graph = update(store, graph, task_ops())
    graph = update(
        store,
        graph,
        [
            {
                "op": "patch",
                "collection": "assumptions",
                "id": "base",
                "set": {"rationale": "Newly challenged mechanism"},
            },
            {
                "op": "patch",
                "collection": "tasks",
                "id": "task",
                "set": {"status": "blocked", "reason": "Rechecked; original records unavailable"},
            },
            {
                "op": "patch",
                "collection": "gaps",
                "id": "gap",
                "set": {"reason": "Mechanism remains unresolved after correction"},
            },
        ],
    )
    assert graph["tasks"]["task"]["status"] == "blocked"
    assert graph["tasks"]["task"]["reason"] == "Rechecked; original records unavailable"
    assert graph["gaps"]["gap"]["reason"] == "Mechanism remains unresolved after correction"


def test_adding_a_new_argument_versions_its_target_and_invalidates_calculations(tmp_path):
    changes = factory_changes()
    changes["nodes"][0]["kind"] = "claim"
    next(variable for variable in changes["specifications"][0]["variables"] if variable["id"] == "S")["node_id"] = (
        "event"
    )
    graph = prepare_update({}, changes=changes, reason="Map the outcome to its source claim")["after"]
    store = GraphStore(tmp_path)
    store.import_graph(graph)
    calculation = calculate(store, graph)
    graph = store.load(graph["id"])
    previous_version = graph["nodes"]["event"]["version"]
    graph = update(
        store,
        graph,
        [
            {
                "op": "add",
                "collection": "nodes",
                "record": {"id": "additional", "kind": "claim", "label": "New argument"},
            },
            {
                "op": "add",
                "collection": "relations",
                "record": {
                    "id": "new_argument",
                    "kind": "supports",
                    "from_id": "additional",
                    "to_id": "event",
                    "basis": "Additional candidate support",
                },
            },
        ],
    )
    assert graph["nodes"]["event"]["version"] == previous_version + 1
    assert graph["computations"][calculation["computation_id"]]["stale"]
    assert not available_results(graph)


def test_unknown_necessary_premise_requires_explicit_gap_disposition():
    changes = factory_changes()
    changes["investigations"][0]["targets"] = [{"id": "why", "kind": "explanation", "node_id": "event"}]
    changes["nodes"].append({"id": "unknown", "kind": "event", "label": "Unverified necessary condition"})
    changes["mechanisms"] = [
        {
            "id": "mechanism",
            "premise_ids": ["unknown"],
            "conclusion_id": "event",
            "mechanism": "The condition can cause a shutdown",
            "conditions": "Condition must actually hold",
            "status": "supported",
            "evidence_ids": ["observed"],
        }
    ]
    graph = prepare_update({}, changes=changes, reason="A conditional mechanism is not a factual explanation")["after"]
    assert not status(graph)["ready_to_report"]
    changes["gaps"] = [
        {"id": "missing", "kind": "fact", "question": "Did the necessary condition hold?", "target_ids": ["why"]}
    ]
    changes["investigations"][0]["targets"][0].update(
        disposition="bounded", reason="Condition cannot be verified", gap_ids=["missing"]
    )
    graph = prepare_update({}, changes=changes, reason="Explicitly bound the explanation")["after"]
    assert status(graph)["ready_to_report"]
    assert not status(graph)["target_coverage"][0]["covered"]


def test_solve_rejects_concurrent_change_before_commit(tmp_path, monkeypatch):
    from research_graph import solver

    store, graph = create(tmp_path)
    original = solver.compute

    def concurrent(*args, **kwargs):
        result = original(*args, **kwargs)
        update(store, graph, [{"op": "patch", "collection": "metadata", "set": {"title": "Concurrent edit"}}])
        return result

    monkeypatch.setattr(solver, "compute", concurrent)
    with pytest.raises(ValueError, match="read the graph"):
        calculate(store, graph)
    assert not store.load(graph["id"])["computations"]


def test_cli_solve_status_historical_read_and_report(tmp_path):
    store, graph = create(tmp_path / "graphs")

    result = run_cli(
        store,
        "solve",
        graph["id"],
        "--branch",
        "branch",
        "--intervention",
        "no_rain",
        "--outcome",
        "S",
        "--expected-revision",
        graph["revision"],
        "--reason",
        "Compute",
    )
    assert result["result"]["values"] == [False, True]
    assert run_cli(store, "graph", "status", graph["id"])["ready_to_report"]
    old = run_cli(store, "graph", "status", graph["id"], "--revision", graph["revision"])
    assert not old["ready_to_report"]
    report = run_cli(
        store,
        "report",
        graph["id"],
        "--expected-revision",
        result["revision"],
        "--reason",
        "Deliver",
        "--stop-reason",
        "scope_resolved",
    )
    assert report["answer"]["stop_reason"] == "scope_resolved"
    assert build_answer(store.load(graph["id"]))["computations"]
