"""Deterministic finite model/background search with independently checked witnesses."""

import math
import time
from itertools import product

from research_graph.expressions import backgrounds, model_values, require, topological, validate_specification
from research_graph.versions import at_revision, dependencies, live, records

MAX_WITNESSES = 1000


def inputs(graph, branch_id, intervention_id, outcome, scenario_id=None):
    investigation = graph["investigations"].get(graph.get("investigation_id"))
    require(
        investigation is not None and investigation["status"] == "ready", "normalize the investigation before solving"
    )
    require(branch_id in graph["branches"] and intervention_id in graph["interventions"], "unknown branch/intervention")
    branch = graph["branches"][branch_id]
    spec = graph["specifications"][branch["specification_id"]]
    intervention = graph["interventions"][intervention_id]
    require(intervention["specification_id"] == spec["id"], "intervention and branch use different specifications")
    scenario = graph["scenarios"].get(scenario_id) if scenario_id else None
    require(not scenario_id or scenario is not None, "unknown scenario")
    require(not scenario or scenario["specification_id"] == spec["id"], "scenario uses a different specification")
    variables, choices = validate_specification(spec)
    require(outcome in choices, "outcome must be an endogenous variable")
    catalog = records(graph)
    pending = [investigation["id"], branch_id, intervention_id, *([scenario_id] if scenario_id else [])]
    seen = set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        item = catalog[key]
        require(live(item), f"input {key} is retired or stale; reassess first")
        if key in graph["acceptances"]:
            require(item["status"] == "active", f"acceptance {key} is not active")
        if key in graph["assumptions"]:
            require(item.get("status", "active") == "active", f"assumption {key} is disputed")
        pending.extend(dependencies(item))
    constraints = [
        constraint
        for key in branch["acceptance_ids"]
        for constraint in graph["acceptances"][key].get("constraints", [])
    ]
    return investigation, spec, variables, choices, constraints, intervention, scenario


def compute(
    graph,
    branch_id,
    intervention_id,
    outcome,
    scenario_id=None,
    *,
    max_checks=10000,
    timeout=10.0,
    clock=time.monotonic,
):
    require(type(max_checks) is int and max_checks > 0, "max_checks must be a positive integer")
    require(
        type(timeout) in (float, int) and math.isfinite(timeout) and timeout > 0, "timeout must be positive and finite"
    )
    started = clock()
    investigation, spec, variables, choices, constraints, intervention, scenario = inputs(
        graph, branch_id, intervention_id, outcome, scenario_id
    )
    result = {
        "values": [],
        "witnesses": [],
        "enumeration_status": "exhausted",
        "result_status": "lower_bound",
        "verification_kind": "checked_witness",
        "checks": 0,
        "models_checked": 0,
        "invalid_models": 0,
        "pairs_checked": 0,
        "compatible_count": 0,
        "scenario_compatible_count": 0,
        "limit_reason": "",
        "specification_id": spec["id"],
        "specification_version": spec["version"],
        "investigation_version": investigation["version"],
        "max_checks": max_checks,
        "timeout": float(timeout),
    }
    values = set()

    def debit():
        if result["checks"] >= max_checks or clock() - started >= timeout:
            result["enumeration_status"] = "partial"
            result["limit_reason"] = "checks" if result["checks"] >= max_checks else "timeout"
            return False
        result["checks"] += 1
        return True

    stopped = False
    for combination in product(*choices.values()):
        if not debit():
            break
        equations = dict(zip(choices, combination, strict=True))
        result["models_checked"] += 1
        order = topological(equations)
        if order is None:
            result["invalid_models"] += 1
            continue
        selected = {name: item["id"] for name, item in equations.items()}
        for background in backgrounds(variables):
            if len(result["witnesses"]) >= MAX_WITNESSES:
                result["enumeration_status"], result["limit_reason"] = "partial", "witness_limit"
                stopped = True
                break
            if not debit():
                stopped = True
                break
            factual = model_values(equations, order, background)
            result["pairs_checked"] += 1
            worlds = {"fact": factual, "background": background, "equation": selected}
            if any(worlds[c["kind"]][c["variable"]] not in c["allowed"] for c in constraints):
                continue
            result["compatible_count"] += 1
            counterfactual = model_values(equations, order, background, intervention["assignments"])
            if scenario:
                worlds = {"baseline": {**background, **factual}, "intervention": {**background, **counterfactual}}
                if any(worlds[c["world"]][c["variable"]] not in c["allowed"] for c in scenario["conditions"]):
                    continue
            result["scenario_compatible_count"] += 1
            values.add(counterfactual[outcome])
            result["witnesses"].append(
                {
                    "id": f"w{len(result['witnesses']) + 1}",
                    "equations": selected,
                    "background": background,
                    "factual": factual,
                    "counterfactual": counterfactual,
                }
            )
        if stopped:
            break
    result["values"] = sorted(values)
    if values == set(variables[outcome]["domain"]):
        result["result_status"], result["verification_kind"] = "exact", "full_value_coverage"
    elif result["enumeration_status"] == "exhausted":
        result["result_status"], result["verification_kind"] = "exact", "exhaustive"
    if not values:
        result["level"] = (
            ("scenario_incompatible" if scenario and result["compatible_count"] else "incompatible")
            if result["enumeration_status"] == "exhausted"
            else "no_witness"
        )
    elif len(values) > 1:
        result["level"] = "known_disagreement"
    else:
        result["level"] = "class_determined" if result["result_status"] == "exact" else "candidate_agreement"
    return result


def validate_computation(graph, item):
    """Reproduce the committed prefix, including exhaustive certificates on import.

    Validation never trusts an author-supplied 'exact' flag. A timeout prefix is
    replayed by its consumed work count, independent of wall-clock scheduling.
    """
    result = item["result"]
    require(
        item["input_revision"] in {entry["revision"] for entry in graph["history"]},
        "unknown computation input revision",
    )
    snapshot = at_revision(graph, item["input_revision"])
    require(item["investigation_id"] == snapshot.get("investigation_id"), "computation investigation mismatch")
    require(type(result.get("checks")) is int and result["checks"] >= 0, "invalid computation work count")
    # An empty timed-out prefix contains no mathematical claim.
    replay = compute(
        snapshot,
        item["branch_id"],
        item["intervention_id"],
        item["outcome"],
        item.get("scenario_id"),
        max_checks=max(result["checks"], 1),
        timeout=1.0,
        clock=lambda: 0.0,
    )
    if result["checks"] == 0:
        require(
            not result["values"]
            and not result["witnesses"]
            and result["enumeration_status"] == "partial"
            and result["result_status"] == "lower_bound"
            and result["level"] == "no_witness",
            "invalid empty search prefix",
        )
        return
    for key in (
        "values",
        "witnesses",
        "models_checked",
        "invalid_models",
        "pairs_checked",
        "compatible_count",
        "scenario_compatible_count",
        "specification_id",
        "specification_version",
        "investigation_version",
    ):
        require(result.get(key) == replay[key], f"computation verification failed: {key}")
    require(result.get("enumeration_status") in {"partial", "exhausted"}, "invalid enumeration status")
    require(
        result["enumeration_status"] != "exhausted" or replay["enumeration_status"] == "exhausted",
        "false exhaustion certificate",
    )
    complete = result["enumeration_status"] == "exhausted" or replay["verification_kind"] == "full_value_coverage"
    require(result.get("result_status") == ("exact" if complete else "lower_bound"), "false result completeness")
    verification = (
        "full_value_coverage"
        if replay["verification_kind"] == "full_value_coverage"
        else "exhaustive"
        if complete
        else "checked_witness"
    )
    require(result.get("verification_kind") == verification, "invalid completeness basis")
    if not result["values"]:
        level = replay["level"] if complete else "no_witness"
    else:
        level = (
            "known_disagreement"
            if len(result["values"]) > 1
            else "class_determined"
            if complete
            else "candidate_agreement"
        )
    require(result.get("level") == level, "invalid result level")
