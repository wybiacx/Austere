"""One answer projection shared by text exports and the offline reader."""

from research_graph.expressions import expression_type, require
from research_graph.investigation import available_results, current_investigation, discriminators, status, stop_reason
from research_graph.versions import live, provenance

LEVEL_LABELS = {
    "class_determined": "声明模型类内确定",
    "candidate_agreement": "当前候选一致，搜索未完成",
    "known_disagreement": "已知反事实分歧",
    "no_witness": "尚无可用见证",
    "incompatible": "规格与事实约束不相容",
    "scenario_incompatible": "情景条件不相容",
}


def expression_text(expression):
    op = expression["op"]
    if op == "var":
        return expression["name"]
    if op == "const":
        return str(expression["value"])
    if op in {"and", "or"}:
        return "(" + (" AND " if op == "and" else " OR ").join(expression_text(arg) for arg in expression["args"]) + ")"
    if op == "not":
        return "NOT " + expression_text(expression["arg"])
    if op == "eq":
        return expression_text(expression["left"]) + " = " + expression_text(expression["right"])
    if op == "in":
        return expression_text(expression["arg"]) + " IN " + str(expression["values"])
    return (
        "IF "
        + expression_text(expression["test"])
        + " THEN "
        + expression_text(expression["then"])
        + " ELSE "
        + expression_text(expression["else"])
    )


def build_answer(graph, requested_stop=None, *, branch_id=None, computation_id=None):
    if branch_id:
        require(branch_id in graph["branches"], "unknown report branch")
    results = available_results(graph)
    if computation_id:
        require(any(item["id"] == computation_id for item in results), "unknown, stale, or retired report computation")
        selected = graph["computations"][computation_id]
        require(not branch_id or selected["branch_id"] == branch_id, "computation belongs to a different branch")
        branch_id = selected["branch_id"]
    selected_results = [
        item
        for item in results
        if (not branch_id or item["branch_id"] == branch_id) and (not computation_id or item["id"] == computation_id)
    ]
    groups = []
    for branch in graph["branches"].values():
        if not live(branch) or branch_id and branch["id"] != branch_id:
            continue
        calculations = [item for item in selected_results if item["branch_id"] == branch["id"]]
        groups.append(
            {
                "branch_id": branch["id"],
                "label": branch["label"],
                "specification_id": branch["specification_id"],
                "acceptance_ids": branch["acceptance_ids"],
                "mechanism_ids": [
                    item["id"]
                    for item in graph["mechanisms"].values()
                    if live(item) and item.get("branch_id") == branch["id"]
                ],
                "computations": calculations,
            }
        )
    state = status(graph)
    return {
        "input_revision": graph["revision"],
        "investigation": current_investigation(graph),
        "factual_node_ids": [
            item["id"] for item in graph["nodes"].values() if live(item) and item.get("status") == "supported"
        ],
        "model_groups": groups,
        "computations": selected_results,
        "scenarios": [item for item in graph["scenarios"].values() if live(item)],
        "gaps": [item for item in graph["gaps"].values() if not item.get("retired")],
        "status": state,
        "stop_reason": stop_reason(graph, requested_stop)
        if requested_stop
        else "scope_resolved"
        if state["ready_to_report"]
        else None,
        "discriminators": discriminators(graph),
        "basis": {item["id"]: provenance(graph, item["id"]) for item in selected_results},
        "limits": (
            "Conclusions apply only to the declared finite equations and accepted conditions; "
            "source meaning and real-world adequacy remain judgments."
        ),
    }


def model_views(graph, answer):
    output = {}
    for computation in answer["computations"]:
        branch = graph["branches"][computation["branch_id"]]
        spec = graph["specifications"][branch["specification_id"]]
        variables = {item["id"]: item for item in spec["variables"]}
        equations = {item["id"]: item for item in spec["equations"]}
        for witness in computation["result"]["witnesses"]:
            prefix = computation["id"] + ":" + witness["id"]
            nodes = [
                {
                    "id": prefix + ":" + name,
                    "kind": "model_variable",
                    "label": variable["meaning"],
                    "status": "computed",
                    "detail": f"{name}: {witness['background'].get(name, witness['factual'].get(name))} → "
                    f"{witness['background'].get(name, witness['counterfactual'].get(name))}",
                    "basis": "Computed under this witness's explicit mechanism and background assumptions.",
                    "evidence_ids": [],
                }
                for name, variable in variables.items()
            ]
            links = []
            for target, key in witness["equations"].items():
                equation = equations[key]
                _, parents = expression_type(equation["expression"], variables)
                for parent in sorted(parents):
                    links.append(
                        {
                            "id": prefix + ":" + parent + ":" + target,
                            "from_id": prefix + ":" + parent,
                            "to_id": prefix + ":" + target,
                            "kind": "equation_input",
                            "label": "方程输入",
                            "status": "computed",
                            "basis": target + " = " + expression_text(equation["expression"]),
                            "evidence_ids": equation.get("evidence_ids", []),
                            "assumption_ids": equation.get("assumption_ids", []),
                        }
                    )
            output[prefix] = {
                "nodes": nodes,
                "links": links,
                "witness": witness,
                "computation_id": computation["id"],
                "branch_id": branch["id"],
                "equations": [equations[key] for key in witness["equations"].values()],
            }
    return output
