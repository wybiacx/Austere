from __future__ import annotations

import copy

import pytest

from tests.helpers.research import (
    ResearchGraph,
    apply_mutation,
    graph_catalog,
    prepare_update,
    seeded_study,
    study_changes,
)


def test_atomic_creation_and_stable_ids():
    state = {}
    change = prepare_update(state, changes=study_changes(), reason="initial")
    assert state == {}
    apply_mutation(state, change)
    graph = graph_catalog(state)[change["graph_id"]]
    ResearchGraph(graph).validate()
    assert graph["nodes"]["N2"].get("time_start") is None
    assert graph["sources"]["S1"]["origin_group"] == graph["sources"]["S2"]["origin_group"]
    assert "confidence" not in graph["nodes"]["C1"]


@pytest.mark.parametrize("problem", ["reference", "duplicate", "cycle", "joint_cycle", "ungrounded"])
def test_invalid_batches_do_not_mutate_state(problem):
    data = study_changes()
    if problem == "reference":
        data["nodes"][0]["evidence_ids"] = ["missing"]
    elif problem == "duplicate":
        data["nodes"].append(copy.deepcopy(data["nodes"][0]))
    elif problem == "cycle":
        data["relations"].append({"id": "R5", "kind": "precedes", "from_id": "N3", "to_id": "N1", "basis": "bad"})
    elif problem == "joint_cycle":
        data["inferences"][0]["premise_ids"] = ["C2", "N1"]
    else:
        data["inferences"] = []
    state = {}
    with pytest.raises(ValueError):
        prepare_update(state, changes=data, reason="bad")
    assert state == {}


def test_candidate_causal_feedback_is_preserved_without_becoming_executable():
    data = study_changes()
    data["relations"].append(
        {"id": "R5", "kind": "causes", "from_id": "N3", "to_id": "N1", "basis": "Candidate feedback"}
    )
    graph = prepare_update({}, changes=data, reason="Preserve candidate feedback")["after"]
    assert graph["relations"]["R5"]["from_id"] == "N3"
    assert not graph["computations"]


def test_revision_conflict_and_replay_are_idempotent():
    state, graph_id = seeded_study()
    revision = graph_catalog(state)[graph_id]["revision"]
    first = prepare_update(
        state, graph_id=graph_id, expected_revision=revision, changes={"metadata": {"title": "updated"}}, reason="first"
    )
    second = prepare_update(
        state, graph_id=graph_id, expected_revision=revision, changes={"metadata": {"title": "stale"}}, reason="second"
    )
    apply_mutation(state, first)
    unchanged = copy.deepcopy(state)
    apply_mutation(state, first, replay=True)
    assert state == unchanged
    with pytest.raises(ValueError, match="revision conflict"):
        apply_mutation(state, second)
    assert state == unchanged


def test_evidence_withdrawal_marks_transitive_dependencies_without_overwriting_status():
    state, graph_id = seeded_study()
    mutation = prepare_update(
        state,
        graph_id=graph_id,
        expected_revision=graph_catalog(state)[graph_id]["revision"],
        changes={"retire_ids": ["E1"]},
        reason="来源撤回",
    )
    graph = mutation["after"]
    for collection, key in (("nodes", "N1"), ("inferences", "I1"), ("nodes", "C1"), ("nodes", "C2")):
        assert graph[collection][key]["needs_review"]
        assert graph[collection][key]["status"] == "supported"
    assert not graph["nodes"]["N3"].get("needs_review", False) or graph["nodes"]["N3"]["status"] == "supported"
    apply_mutation(state, mutation)
    with pytest.raises(ValueError, match="retired ID"):
        prepare_update(
            state,
            graph_id=graph_id,
            expected_revision=graph["revision"],
            changes={"evidence": [study_changes()["evidence"][0]]},
            reason="reuse",
        )


def test_unknown_schema_preserves_data():
    state = {"research": {"schema_version": 99, "graphs": {}}}
    before = copy.deepcopy(state)
    with pytest.raises(ValueError, match="unsupported"):
        prepare_update(state, changes=study_changes(), reason="new")
    assert state == before


def test_multiple_graphs_are_isolated():
    state, graph_id = seeded_study()
    original = copy.deepcopy(graph_catalog(state)[graph_id])
    second = prepare_update(state, changes=study_changes(), reason="independent")
    apply_mutation(state, second)
    assert second["graph_id"] != graph_id
    assert graph_catalog(state)[graph_id] == original


def test_review_flag_cannot_be_cleared_by_omitting_it_from_replacement():
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    change = prepare_update(
        state, graph_id=key, expected_revision=graph["revision"], changes={"retire_ids": ["E1"]}, reason="withdraw"
    )
    apply_mutation(state, change)
    c1 = copy.deepcopy(graph["nodes"]["C1"])
    c1["label"] = "Reworded without reevaluation"
    candidate = prepare_update(
        state, graph_id=key, expected_revision=change["after"]["revision"], changes={"nodes": [c1]}, reason="reword"
    )
    assert candidate["after"]["nodes"]["C1"]["needs_review"]
    with pytest.raises(ValueError, match="lacks evidence"):
        prepare_update(
            state,
            graph_id=key,
            expected_revision=change["after"]["revision"],
            changes={"reviewed_ids": ["N1", "I1", "C1", "C2", "R4"]},
            reason="unjustified",
        )


@pytest.mark.parametrize("field,value", [("time_start", 0), ("unknown", "extra"), ("status", "certain")])
def test_record_shape_errors_reject_the_batch(field, value):
    changes = study_changes()
    changes["nodes"][0][field] = value
    with pytest.raises(ValueError):
        prepare_update({}, changes=changes, reason="invalid")


@pytest.mark.parametrize("status", ["unverified", "disputed", "refuted"])
def test_unsupported_intermediate_claim_cannot_ground_a_downstream_judgment(status):
    changes = study_changes()
    next(node for node in changes["nodes"] if node["id"] == "C1")["status"] = status
    with pytest.raises(ValueError, match="lacks evidence"):
        prepare_update({}, changes=changes, reason="unsupported intermediate premise")


def test_reviewed_conclusion_cannot_reuse_an_inference_still_needing_review():
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    premise = {**graph["nodes"]["N1"], "label": "Corrected premise"}
    change = prepare_update(
        state,
        graph_id=key,
        expected_revision=graph["revision"],
        changes={"nodes": [premise]},
        reason="premise changed",
    )
    apply_mutation(state, change)
    assert change["after"]["inferences"]["I1"]["needs_review"]
    with pytest.raises(ValueError, match="lacks evidence"):
        prepare_update(
            state,
            graph_id=key,
            expected_revision=change["after"]["revision"],
            changes={"reviewed_ids": ["C1"]},
            reason="inference not reviewed yet",
        )


@pytest.mark.parametrize(
    "collection,record_id,target_field,old_target,downstream",
    [
        ("relations", "R4", "to_id", "C2", "C4"),
        ("inferences", "I1", "conclusion_id", "C1", "C2"),
    ],
)
@pytest.mark.parametrize("alternative_support", [False, True])
@pytest.mark.parametrize("replace_old_target", [False, True])
def test_redirect_marks_old_and_new_conclusions_and_downstream_for_review(
    collection, record_id, target_field, old_target, downstream, alternative_support, replace_old_target
):
    changes = study_changes()
    if alternative_support:
        next(node for node in changes["nodes"] if node["id"] == old_target)["evidence_ids"] = ["E3"]
    changes["nodes"].extend(
        [
            {"id": "C3", "kind": "claim", "label": "New conclusion"},
            {"id": "C4", "kind": "claim", "label": "Downstream conclusion", "status": "supported"},
        ]
    )
    changes["relations"].append(
        {"id": "R5", "kind": "supports", "from_id": "C2", "to_id": "C4", "basis": "Follow-on", "status": "supported"}
    )
    state = {}
    initial = prepare_update(state, changes=changes, reason="initial")
    apply_mutation(state, initial)
    before = copy.deepcopy(state)
    graph = initial["after"]
    updates = {collection: [{**graph[collection][record_id], target_field: "C3"}]}
    if replace_old_target:
        updates["nodes"] = [{**graph["nodes"][old_target], "label": "Reworded old conclusion"}]
    mutation = prepare_update(
        state, graph_id=graph["id"], expected_revision=graph["revision"], changes=updates, reason="Redirect argument"
    )
    assert state == before
    after = mutation["after"]
    for key in (old_target, downstream, "C3"):
        assert after["nodes"][key]["needs_review"]
    for key in (old_target, downstream):
        assert after["nodes"][key]["status"] == "supported"
    assert not after["nodes"]["N3"].get("needs_review", False)
    assert after["nodes"][old_target].get("evidence_ids", []) == (["E3"] if alternative_support else [])

    apply_mutation(state, mutation)
    review = dict(
        graph_id=graph["id"],
        expected_revision=after["revision"],
        changes={"reviewed_ids": [old_target]},
        reason="Reassess remaining support",
    )
    if alternative_support:
        reviewed = prepare_update(state, **review)["after"]
        assert not reviewed["nodes"][old_target]["needs_review"]
        assert reviewed["nodes"][downstream]["needs_review"]
    else:
        with pytest.raises(ValueError, match="lacks evidence"):
            prepare_update(state, **review)
