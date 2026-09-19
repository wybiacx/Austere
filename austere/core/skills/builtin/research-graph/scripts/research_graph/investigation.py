"""Investigation records, observable discriminators, and bounded readiness checks."""

import json

from research_graph.expressions import (
    require,
    validate_constraint,
    validate_intervention,
    validate_scenario,
    validate_specification,
)
from research_graph.schema import COLLECTIONS
from research_graph.versions import dependencies, live, records


def probe_key(probe):
    return json.dumps(
        [probe[key] for key in ("task_id", "interface", "parameters", "scope", "window", "requested_snapshot")],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def validate_investigation(graph):
    catalog = records(graph)

    def reference(key, collection=None):
        require(
            key in (graph[collection] if collection else catalog), f"unknown {collection or 'record'} reference: {key}"
        )

    for collection in COLLECTIONS:
        for item in graph[collection].values():
            for key in dependencies(item):
                reference(key)
                if collection in {"specifications", "branches", "interventions", "scenarios", "acceptances"} and live(
                    item
                ):
                    require(live(catalog[key]), f"{item['id']} depends on an invalid input: {key}")
            for field, target in (
                ("evidence_ids", "evidence"),
                ("opposing_evidence_ids", "evidence"),
                ("assumption_ids", "assumptions"),
                ("acceptance_ids", "acceptances"),
            ):
                for key in item.get(field, []):
                    reference(key, target)
            for field in ("label", "rationale", "scope", "statement", "action", "question", "mechanism", "conditions"):
                # Schema validation checks types; scenario conditions are an array.
                if field in item and isinstance(item[field], str):
                    require(bool(item[field].strip()), f"{item['id']}.{field} must not be empty")
    if graph.get("investigation_id"):
        reference(graph["investigation_id"], "investigations")
    target_ids = set()
    for item in graph["investigations"].values():
        ids = [target["id"] for target in item["targets"]]
        require(all(ids) and len(ids) == len(set(ids)), "target IDs must be nonempty and unique")
        target_ids.update(ids)
        if item["status"] == "ready":
            require(
                bool(ids) and bool(item["acceptance_criteria"]),
                "ready investigation needs targets and acceptance criteria",
            )
        for target in item["targets"]:
            if target["kind"] in {"fact", "explanation"}:
                require("node_id" in target, "fact/explanation target needs node_id")
                reference(target["node_id"], "nodes")
            else:
                for field, name in (("branch_id", "branches"), ("intervention_id", "interventions")):
                    require(field in target, f"computed target needs {field}")
                    reference(target[field], name)
                require(bool(target.get("outcome")), "computed target needs outcome")
                if target["kind"] == "scenario":
                    require("scenario_id" in target, "scenario target needs scenario_id")
                    reference(target["scenario_id"], "scenarios")
            for key in target.get("gap_ids", []):
                reference(key, "gaps")
            if target.get("disposition", "pending") != "pending":
                require(bool(target.get("reason", "").strip()), "target disposition requires a reason")
                require(bool(target.get("gap_ids")), "target disposition requires a linked gap")
    for item in graph["acceptances"].values():
        if item.get("claim_id"):
            reference(item["claim_id"], "nodes")
        if item["status"] == "active":
            require(
                bool(item.get("evidence_ids") or item.get("assumption_ids")),
                "active acceptance needs evidence or an explicit assumption",
            )
    for item in graph["mechanisms"].values():
        require(bool(item["premise_ids"]), "mechanism needs antecedents")
        for key in [*item["premise_ids"], item["conclusion_id"]]:
            reference(key, "nodes")
        if item.get("status") == "supported" and live(item):
            require(
                bool(item.get("evidence_ids") or item.get("assumption_ids")),
                "supported mechanism needs evidence or assumptions",
            )
    for collection in ("gaps", "tasks"):
        for item in graph[collection].values():
            require(set(item["target_ids"]) <= target_ids, "gap/task references unknown investigation target")
            for key in item.get("affected_ids", []):
                reference(key)
            if item.get("gap_id"):
                reference(item["gap_id"], "gaps")
            if item.get("status") in {"resolved", "completed", "exhausted", "blocked", "out_of_scope"}:
                require(bool(item.get("reason", "").strip()), "task/gap disposition needs a reason")
            if item.get("status") == "exhausted":
                require(bool(item.get("coverage", "").strip()), "exhausted task needs coverage limits")
    seen = set()
    for item in graph["probes"].values():
        reference(item["task_id"], "tasks")
        for key in item.get("response_ids", []):
            reference(key)
        fingerprint = probe_key(item)
        require(
            fingerprint not in seen or bool(item.get("retry_reason", "").strip()),
            "duplicate probe requires an explicit retry reason or new snapshot",
        )
        seen.add(fingerprint)
        for value in item.get("cost", {}).values():
            require(type(value) in (int, float) and value >= 0, "probe costs must be nonnegative numbers")
    specs = {}
    for item in graph["specifications"].values():
        specs[item["id"]] = validate_specification(item)
        for equation in item["equations"]:
            for field, name in (
                ("evidence_ids", "evidence"),
                ("assumption_ids", "assumptions"),
                ("acceptance_ids", "acceptances"),
            ):
                for key in equation.get(field, []):
                    reference(key, name)
    for item in graph["branches"].values():
        reference(item["specification_id"], "specifications")
        if live(item):
            variables, choices = specs[item["specification_id"]]
            for key in item["acceptance_ids"]:
                for constraint in graph["acceptances"][key].get("constraints", []):
                    validate_constraint(constraint, variables, choices)
    for collection, validator in (("interventions", validate_intervention), ("scenarios", validate_scenario)):
        for item in graph[collection].values():
            reference(item["specification_id"], "specifications")
            if live(item):
                validator(item, specs[item["specification_id"]][0])
    for item in graph["computations"].values():
        from research_graph.solver import validate_computation

        validate_computation(graph, item)
    for item in graph["reports"].values():
        from research_graph.answers import build_answer
        from research_graph.versions import at_revision

        snapshot = at_revision(graph, item["input_revision"])
        require(item["answer"] == build_answer(snapshot, item["stop_reason"]), "report differs from its input snapshot")


def current_investigation(graph):
    return graph["investigations"].get(graph.get("investigation_id"))


def available_results(graph, *, include_stale=False):
    return [
        item
        for item in graph["computations"].values()
        if include_stale or live(item) and item["investigation_id"] == graph.get("investigation_id")
    ]


def matches_target(result, target):
    return all(
        result.get(key, "") == target.get(key, "") for key in ("branch_id", "intervention_id", "outcome", "scenario_id")
    )


def status(graph):
    investigation = current_investigation(graph)
    coverage = []
    results = available_results(graph)
    catalog = records(graph)

    def accepted_node(key):
        node = graph["nodes"][key]
        accepted = any(
            live(item) and item["status"] == "active" and item.get("claim_id") == key
            for item in graph["acceptances"].values()
        )
        evidence = any(
            live(graph["evidence"][ref]) and live(graph["sources"][graph["evidence"][ref]["source_id"]])
            for ref in node.get("evidence_ids", [])
        )
        assumed = any(
            live(graph["assumptions"][ref]) and graph["assumptions"][ref].get("status", "active") == "active"
            for ref in node.get("assumption_ids", [])
        )
        # A live supported claim has already passed the graph's grounded-argument check.
        grounded = node.get("status") == "supported" and (evidence or assumed or node["kind"] == "claim")
        return live(node) and (accepted or grounded)

    if investigation:
        for target in investigation["targets"]:
            covered = False
            basis = []
            if target["kind"] in {"counterfactual", "scenario"}:
                # An unfinished empty search explains no outcome. Exhaustive
                # incompatibility is still a result, even without a witness.
                basis = [
                    item["id"]
                    for item in results
                    if matches_target(item, target)
                    and (item["result"]["witnesses"] or item["result"]["result_status"] == "exact")
                ]
                covered = bool(basis)
            else:
                node = graph["nodes"][target["node_id"]]
                accepted = [
                    item
                    for item in graph["acceptances"].values()
                    if live(item) and item["status"] == "active" and item.get("claim_id") == node["id"]
                ]
                grounded = accepted_node(node["id"])
                if target["kind"] == "fact":
                    covered = grounded
                    basis = [node["id"], *(item["id"] for item in accepted)] if covered else []
                else:
                    mechanisms = [
                        item
                        for item in graph["mechanisms"].values()
                        if live(item)
                        and item.get("status") == "supported"
                        and item["conclusion_id"] == node["id"]
                        and all(accepted_node(key) for key in item["premise_ids"])
                    ]
                    covered = grounded and bool(mechanisms)
                    basis = [item["id"] for item in mechanisms] if covered else []
            disposed = target.get("disposition") in {"bounded", "out_of_scope"} and any(
                not graph["gaps"][key].get("retired") and target["id"] in graph["gaps"][key]["target_ids"]
                for key in target.get("gap_ids", [])
            )
            coverage.append(
                {
                    "target_id": target["id"],
                    "covered": covered,
                    "disposed": disposed,
                    "basis_ids": basis,
                    "gap_ids": target.get("gap_ids", []),
                    "reason": target.get("reason", ""),
                }
            )
    relevant_targets = {item["target_id"] for item in coverage}
    tasks = [
        item
        for item in graph["tasks"].values()
        if not item.get("retired") and (not item["target_ids"] or relevant_targets.intersection(item["target_ids"]))
    ]
    critical = [
        item["id"]
        for item in tasks
        if item["critical"] and (item["status"] in {"pending", "blocked"} or not live(item))
    ]
    disposed_gaps = {key for target in coverage if target["disposed"] for key in target["gap_ids"]}
    critical_gaps = []
    for gap in graph["gaps"].values():
        if (
            gap.get("retired")
            or (gap["target_ids"] and not relevant_targets.intersection(gap["target_ids"]))
            or gap.get("status", "open") == "resolved"
            or not gap.get("critical", gap["kind"] == "conflict")
        ):
            continue
        handling = [task for task in tasks if task.get("gap_id") == gap["id"]]
        if gap["id"] not in disposed_gaps and not (
            handling and all(task["status"] in {"completed", "exhausted", "out_of_scope"} for task in handling)
        ):
            critical_gaps.append(gap["id"])
    ready = bool(
        investigation
        and live(investigation)
        and investigation["status"] == "ready"
        and coverage
        and all(item["covered"] or item["disposed"] for item in coverage)
        and not critical
        and not critical_gaps
    )
    eligible = [
        item
        for item in tasks
        if item["status"] == "pending"
        and live(item)
        and all(live(catalog[key]) for key in item.get("prerequisite_ids", []))
    ]
    eligible.sort(key=lambda item: (not item["critical"], item.get("priority", 100), item["id"]))
    return {
        "ready_to_report": ready,
        "query_pending": not investigation or investigation["status"] != "ready",
        "target_coverage": coverage,
        "critical_task_ids": critical,
        "eligible_task_ids": [item["id"] for item in eligible],
        "critical_gap_ids": critical_gaps,
        "open_gap_ids": [
            item["id"]
            for item in graph["gaps"].values()
            if not item.get("retired") and item.get("status", "open") == "open"
        ],
        "stale_result_ids": [item["id"] for item in graph["computations"].values() if not live(item)],
    }


def stop_reason(graph, requested=None):
    state = status(graph)
    if state["ready_to_report"]:
        require(requested in (None, "scope_resolved", "budget"), "scope is resolved; limited is not applicable")
        return "scope_resolved"
    require(requested != "scope_resolved", "critical work or target disposition is incomplete")
    if requested == "budget":
        return "budget"
    require(not state["eligible_task_ids"], "eligible work remains; complete it or explicitly report budget")
    return "limited"


def discriminators(graph):
    groups = {}
    for result in available_results(graph):
        key = (result["branch_id"], result["intervention_id"], result["outcome"], result.get("scenario_id", ""))
        groups.setdefault(key, []).extend((result["id"], witness) for witness in result["result"]["witnesses"])
    output = []
    for key, witnesses in groups.items():
        for index, (left_id, left) in enumerate(witnesses):
            for right_id, right in witnesses[index + 1 :]:
                if left["counterfactual"][key[2]] == right["counterfactual"][key[2]]:
                    continue
                differences = [
                    {"variable": name, "left": value, "right": right["factual"][name]}
                    for name, value in left["factual"].items()
                    if value != right["factual"][name]
                ]
                output.append(
                    {
                        "branch_id": key[0],
                        "outcome": key[2],
                        "result_ids": [left_id, right_id],
                        "witness_ids": [left["id"], right["id"]],
                        "observable_differences": differences,
                        "next_kind": "fact" if differences else "mechanism",
                        "reason": "Query different factual values if accessible."
                        if differences
                        else "These witnesses agree on recorded facts; seek mechanism evidence or new variables.",
                    }
                )
                if len(output) >= 100:
                    return output
    return output
