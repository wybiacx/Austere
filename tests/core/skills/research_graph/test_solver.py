import copy

import pytest
from research_graph.expressions import expression_type, validate_specification
from research_graph.solver import compute

from tests.helpers.research import GraphStore, prepare_update
from tests.helpers.research_v2 import factory_changes, factory_graph, var


def solve(graph, **kwargs):
    return compute(graph, "branch", "no_rain", "S", **kwargs)


def patch(store, graph, operations):
    store.update(graph["id"], graph["revision"], operations, "Revise explicit case inputs")
    return store.load(graph["id"])


def test_factory_four_witnesses_two_power_witnesses_and_independent_mechanism(tmp_path):
    graph = factory_graph()
    result = solve(graph)
    assert result["compatible_count"] == len(result["witnesses"]) == 4
    assert result["values"] == [False, True]
    assert result["enumeration_status"] == "exhausted"
    assert result["result_status"] == "exact"
    assert result["level"] == "known_disagreement"
    store = GraphStore(tmp_path)
    store.import_graph(graph)
    graph = patch(
        store,
        graph,
        [
            {
                "op": "add",
                "collection": "acceptances",
                "record": {
                    "id": "power_fact",
                    "statement": "Power interrupted",
                    "rationale": "Added fixture log",
                    "status": "active",
                    "evidence_ids": ["observed"],
                    "constraints": [{"kind": "fact", "variable": "P", "allowed": [True]}],
                },
            },
            {
                "op": "patch",
                "collection": "branches",
                "id": "branch",
                "set": {"acceptance_ids": ["facts", "power_fact"]},
            },
        ],
    )
    result = solve(graph)
    assert result["compatible_count"] == len(result["witnesses"]) == 2
    assert result["values"] == [False, True]
    graph = patch(
        store,
        graph,
        [
            {
                "op": "add",
                "collection": "acceptances",
                "record": {
                    "id": "mechanism_choice",
                    "statement": "Power persists without rain",
                    "rationale": "Explicit mechanism assumption",
                    "status": "active",
                    "assumption_ids": ["power_independent"],
                    "constraints": [{"kind": "equation", "variable": "P", "allowed": ["eP0"]}],
                },
            },
            {
                "op": "patch",
                "collection": "branches",
                "id": "branch",
                "set": {"acceptance_ids": ["facts", "power_fact", "mechanism_choice"]},
            },
        ],
    )
    assert solve(graph)["values"] == [True]
    assert solve(graph)["compatible_count"] == 1
    for assignments, expected in (({"P": False}, True), ({"P": False, "R": False}, False)):
        graph = patch(
            store,
            graph,
            [{"op": "patch", "collection": "interventions", "id": "no_rain", "set": {"assignments": assignments}}],
        )
        assert solve(graph)["values"] == [expected]


def test_partial_search_separates_enumeration_and_result_completeness():
    graph = factory_graph()
    prefixes = [solve(graph, max_checks=count) for count in range(1, 19)]
    single = next(
        result for result in prefixes if len(result["values"]) == 1 and result["enumeration_status"] == "partial"
    )
    assert single["result_status"] == "lower_bound"
    both = next(
        result for result in prefixes if len(result["values"]) == 2 and result["enumeration_status"] == "partial"
    )
    assert both["result_status"] == "exact"
    assert both["verification_kind"] == "full_value_coverage"
    assert prefixes[0]["level"] == "no_witness"


def test_timeout_never_claims_exhaustion():
    values = iter([0.0, 11.0])
    result = solve(factory_graph(), clock=lambda: next(values))
    assert result["enumeration_status"] == "partial"
    assert result["result_status"] == "lower_bound"
    assert result["checks"] == 0


def test_conflicting_constraints_are_incompatible_not_vacuously_determined():
    graph = factory_graph()
    graph["acceptances"]["facts"]["constraints"].append({"kind": "fact", "variable": "S", "allowed": [False]})
    result = solve(graph)
    assert result["values"] == []
    assert result["result_status"] == "exact"
    assert result["level"] == "incompatible"


def test_cyclic_model_combinations_are_counted_and_skipped():
    graph = factory_graph()
    graph["specifications"]["spec"]["equations"].append(
        {"id": "cycle", "target": "P", "expression": var("S"), "assumption_ids": ["base"]}
    )
    result = solve(graph)
    assert result["invalid_models"] == 1
    assert result["models_checked"] == 3
    assert result["pairs_checked"] == 16
    assert result["checks"] == 19


@pytest.mark.parametrize(
    "expression",
    [
        {"op": "call", "name": "__import__"},
        {"op": "const", "value": 0},
        {"op": "not", "arg": {"op": "const", "value": "unknown"}},
        {"op": "var", "name": "missing"},
    ],
)
def test_expression_language_rejects_untyped_or_executable_inputs(expression):
    with pytest.raises(ValueError):
        expression_type(expression, {})


def test_enum_expression_is_total_and_type_checked():
    graph = factory_graph()
    spec = graph["specifications"]["spec"]
    spec["variables"].append(
        {
            "id": "label",
            "role": "endogenous",
            "domain": ["stopped", "running"],
            "meaning": "State label",
            "entity": "factory",
            "time": "today",
        }
    )
    spec["equations"].append(
        {
            "id": "label_eq",
            "target": "label",
            "assumption_ids": ["base"],
            "expression": {
                "op": "if",
                "test": var("S"),
                "then": {"op": "const", "value": "stopped"},
                "else": {"op": "const", "value": "running"},
            },
        }
    )
    result = compute(graph, "branch", "no_rain", "label")
    assert result["values"] == ["running", "stopped"]
    spec["variables"][-1]["domain"] = ["running"]
    with pytest.raises(ValueError, match="target domain"):
        validate_specification(spec)


def test_scenario_baseline_conditions_do_not_lock_intervened_world():
    graph = factory_graph()
    graph["scenarios"]["scenario"] = {
        "id": "scenario",
        "version": 1,
        "label": "Baseline rainy day",
        "specification_id": "spec",
        "horizon": "one day",
        "conditions": [{"world": "baseline", "variable": "R", "allowed": [True]}],
        "verification_indicators": ["Rain log"],
        "assumption_ids": ["base"],
    }
    result = solve(graph, scenario_id="scenario")
    assert result["values"] == [False, True]
    assert all(witness["factual"]["R"] and not witness["counterfactual"]["R"] for witness in result["witnesses"])
    graph["scenarios"]["scenario"]["conditions"][0]["world"] = "intervention"
    result = solve(graph, scenario_id="scenario")
    assert result["level"] == "scenario_incompatible"
    assert result["compatible_count"] == 4


def test_solver_generated_records_are_checked_on_import(tmp_path):
    store = GraphStore(tmp_path / "first")
    graph = factory_graph()
    store.import_graph(graph)
    result = store.solve(
        graph["id"], graph["revision"], "Compute", branch_id="branch", intervention_id="no_rain", outcome="S"
    )
    saved = store.load(graph["id"])
    forged = copy.deepcopy(saved)
    calculation = forged["computations"][result["computation_id"]]
    calculation["result"]["values"] = [True]
    with pytest.raises(ValueError, match="verification failed"):
        GraphStore(tmp_path / "second").import_graph(forged)


def test_observationally_equivalent_models_have_opposite_counterfactuals():
    changes = factory_changes()
    spec = changes["specifications"][0]
    spec["variables"] = [
        {"id": name, "role": role, "domain": [False, True], "meaning": name, "entity": "device", "time": "today"}
        for name, role in (("U", "background"), ("A", "endogenous"), ("B", "endogenous"))
    ]
    spec["equations"] = [
        {"id": key, "target": target, "expression": var(parent), "assumption_ids": ["base"]}
        for key, target, parent in (("a", "A", "U"), ("b1", "B", "A"), ("b2", "B", "U"))
    ]
    changes["acceptances"][0]["constraints"] = [
        {"kind": "fact", "variable": name, "allowed": [True]} for name in ("A", "B")
    ]
    changes["interventions"][0]["assignments"] = {"A": False}
    changes["investigations"][0]["targets"][0]["outcome"] = "B"
    graph = prepare_update({}, changes=changes, reason="Observed-equivalent mechanisms")["after"]
    result = compute(graph, "branch", "no_rain", "B")
    assert result["values"] == [False, True]
    assert len(result["witnesses"]) == 2
    assert result["witnesses"][0]["factual"] == result["witnesses"][1]["factual"]


def test_future_delivery_requires_persistence_and_preserves_baseline_conditions():
    changes = factory_changes()
    spec = changes["specifications"][0]
    spec["variables"].extend(
        {
            "id": name,
            "role": "background" if name.startswith("U_") else "endogenous",
            "domain": [False, True],
            "meaning": name,
            "entity": "factory",
            "time": "next three days",
        }
        for name in ("U_persist", "U_C", "U_H", "S_future", "C", "H", "L")
    )
    spec["equations"].extend(
        {"id": key, "target": name, "expression": expression, "assumption_ids": ["base"]}
        for key, name, expression in (
            ("persist", "S_future", {"op": "and", "args": [var("S"), var("U_persist")]}),
            ("inventory", "C", var("U_C")),
            ("capacity", "H", var("U_H")),
            ("delivery", "L", {"op": "and", "args": [var("S_future"), var("C"), {"op": "not", "arg": var("H")}]}),
        )
    )
    changes["interventions"][0]["assignments"] = {}
    changes["investigations"][0]["targets"][0]["outcome"] = "L"
    graph = prepare_update({}, changes=changes, reason="Future conditions are explicit")["after"]
    result = compute(graph, "branch", "no_rain", "L")
    assert result["values"] == [False, True]
    graph["interventions"]["no_rain"]["assignments"] = {"H": True}
    graph["scenarios"]["future"] = {
        "id": "future",
        "label": "Persistent loss",
        "specification_id": "spec",
        "horizon": "three days",
        "conditions": [
            {"world": "baseline", "variable": name, "allowed": [value]}
            for name, value in (("U_persist", True), ("C", True), ("H", False))
        ],
        "verification_indicators": ["Inventory days", "Replacement capacity arrival"],
        "assumption_ids": ["base"],
    }
    result = compute(graph, "branch", "no_rain", "L", "future")
    assert result["values"] == [False]
    assert all(witness["factual"]["L"] and not witness["counterfactual"]["L"] for witness in result["witnesses"])
