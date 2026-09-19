from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.research import apply_mutation, graph_catalog, prepare_update, render_graph, seeded_study

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="HTML reader execution tests require Node.js (provided by CI)")


def reader(graph, *, focus=None, actions=()):
    result = subprocess.run(
        [NODE, str(Path(__file__).with_name("viewer_harness.js"))],
        input=json.dumps({"html": render_graph(graph, "html", view="reasoning", focus_id=focus), "actions": actions}),
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def assert_complete_inference(snapshot):
    assert {"I1", "N1", "N2", "C1"} <= {node["id"] for node in snapshot["nodes"]}
    assert {"I1:N1", "I1:N2", "I1:out"} <= {link["id"] for link in snapshot["links"]}


@pytest.mark.parametrize("focus", [None, "C2"])
@pytest.mark.parametrize("withdrawn", [False, True])
def test_reader_completes_joint_argument_at_neighborhood_boundary(focus, withdrawn):
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    selection = prepare_update(
        state,
        graph_id=key,
        expected_revision=graph["revision"],
        changes={"metadata": {"main_claim_ids": ["C2"]}},
        reason="Select main claim",
    )
    apply_mutation(state, selection)
    graph = selection["after"]
    if withdrawn:
        graph = prepare_update(
            state,
            graph_id=key,
            expected_revision=graph["revision"],
            changes={"retire_ids": ["N1"]},
            reason="Withdraw necessary premise",
        )["after"]
    snapshots = reader(
        graph,
        focus=focus,
        actions=[
            {"id": "claims", "child": 0},
            {"id": "view", "value": "timeline", "event": "change"},
            {"id": "view", "value": "reasoning", "event": "change"},
        ],
    )
    for snapshot in (snapshots[0], snapshots[1], snapshots[3]):
        assert_complete_inference(snapshot)
        assert "N3" not in {node["id"] for node in snapshot["nodes"]}  # Unrelated data stays cropped.
        if withdrawn:
            assert "已撤回" in next(node["text"] for node in snapshot["nodes"] if node["id"] == "N1")


def test_reader_expansion_completes_newly_reached_joint_argument():
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    graph = prepare_update(
        state,
        graph_id=key,
        expected_revision=graph["revision"],
        changes={
            "nodes": [{"id": "C3", "kind": "claim", "label": "Later judgment"}],
            "relations": [{"id": "R5", "kind": "supports", "from_id": "C2", "to_id": "C3", "basis": "Follow-up"}],
            "metadata": {"main_claim_ids": ["C3"]},
        },
        reason="Add another argument step",
    )["after"]
    before, expanded, expanded_again = reader(graph, actions=[{"id": "expand"}, {"id": "expand"}])
    assert "I1" not in {node["id"] for node in before["nodes"]}
    assert_complete_inference(expanded)
    assert expanded == expanded_again


@pytest.mark.parametrize(
    "control,value",
    [
        ("search", "I1"),
        ("search", "需要全部前提"),
        ("relation", "premise"),
        ("relation", "conclusion"),
        ("status", "review"),
    ],
)
def test_reader_filters_keep_displayed_joint_arguments_whole(control, value):
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    graph["main_claim_ids"] = ["C2"]
    graph["inferences"]["I1"]["needs_review"] = True
    _, filtered = reader(graph, actions=[{"id": control, "value": value, "event": "input"}])
    assert_complete_inference(filtered)


def test_reader_unrelated_relation_filter_does_not_restore_joint_argument():
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    graph["main_claim_ids"] = ["C2"]
    _, filtered = reader(graph, actions=[{"id": "relation", "value": "supports", "event": "input"}])
    assert "I1" not in {node["id"] for node in filtered["nodes"]}
    assert [link["id"] for link in filtered["links"]] == ["R4"]


def test_reader_switches_branches_and_keeps_one_witness_model(tmp_path):
    from tests.helpers.research import GraphStore
    from tests.helpers.research_v2 import factory_graph

    store = GraphStore(tmp_path)
    graph = factory_graph()
    store.import_graph(graph)
    first = store.solve(
        graph["id"], graph["revision"], "First branch", branch_id="branch", intervention_id="no_rain", outcome="S"
    )
    store.update(
        graph["id"],
        first["revision"],
        [
            {
                "op": "add",
                "collection": "branches",
                "record": {
                    "id": "alternative",
                    "label": "Alternative reading",
                    "specification_id": "spec",
                    "acceptance_ids": [],
                },
            }
        ],
        "Add alternative",
    )
    graph = store.load(graph["id"])
    second = store.solve(
        graph["id"],
        graph["revision"],
        "Alternative branch",
        branch_id="alternative",
        intervention_id="no_rain",
        outcome="S",
    )
    graph = store.load(graph["id"])
    snapshots = reader(
        graph,
        actions=[
            {"id": "branch", "value": "branch", "event": "change"},
            {"id": "computation", "value": first["computation_id"], "event": "change"},
            {"id": "search", "value": "irrelevant", "event": "input"},
            {"id": "branch", "value": "alternative", "event": "change"},
            {"id": "computation", "value": second["computation_id"], "event": "change"},
        ],
    )
    assert snapshots[2]["nodes"]
    assert all(node["id"].startswith(first["computation_id"] + ":w1:") for node in snapshots[2]["nodes"])
    assert snapshots[3]["nodes"] == snapshots[2]["nodes"]  # Filters cannot remove equation inputs.
    assert snapshots[4]["computation"] == ""
    assert all(node["id"].startswith(second["computation_id"] + ":w1:") for node in snapshots[5]["nodes"])
    assert "事实" in snapshots[5]["comparison"] and "干预后" in snapshots[5]["comparison"]
