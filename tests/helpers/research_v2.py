"""Constructed factory case shared by solver, CLI, and reader tests."""

from tests.helpers.research import prepare_update


def var(name):
    return {"op": "var", "name": name}


def boolean(op, *names):
    return {"op": op, "args": [var(name) for name in names]}


def factory_changes():
    variables = [
        {
            "id": name,
            "role": "background" if name.startswith("U_") else "endogenous",
            "domain": [False, True],
            "meaning": meaning,
            "entity": "factory-a",
            "time": "2026-09-12",
        }
        for name, meaning in (
            ("U_R", "Rain background"),
            ("U_D", "Drainage background"),
            ("U_P", "Potential power fault"),
            ("R", "Heavy rain"),
            ("D", "Insufficient drainage"),
            ("F", "Flooded operating area"),
            ("P", "Power interruption"),
            ("S", "Production stopped"),
        )
    ]
    equations = [
        {"id": key, "target": target, "expression": expression, "assumption_ids": [assumption]}
        for key, target, expression, assumption in (
            ("eR", "R", var("U_R"), "base"),
            ("eD", "D", var("U_D"), "base"),
            ("eF", "F", boolean("and", "R", "D"), "base"),
            ("eS", "S", boolean("or", "F", "P"), "base"),
            ("eP0", "P", var("U_P"), "power_independent"),
            ("eP1", "P", boolean("and", "R", "U_P"), "power_rain"),
        )
    ]
    return {
        "metadata": {
            "title": "Factory investigation",
            "question": "Would production stop without rain?",
            "scope": "Constructed factory on one day",
            "depth": "standard",
            "investigation_id": "case",
        },
        "sources": [{"id": "source", "title": "Constructed operating log", "locator": "fixture:log"}],
        "evidence": [
            {
                "id": "observed",
                "source_id": "source",
                "excerpt": "Rain, poor drainage, flood, and shutdown observed.",
                "locator": "lines 1-4",
                "collected_at": "2026-09-19",
                "snapshot": "fixture-v1",
            }
        ],
        "nodes": [
            {
                "id": "event",
                "kind": "event",
                "label": "Factory stopped",
                "status": "supported",
                "evidence_ids": ["observed"],
            }
        ],
        "assumptions": [
            {
                "id": key,
                "label": label,
                "rationale": "Explicit candidate mechanism, not an observed fact.",
                "scope": "Factory case",
            }
            for key, label in (
                ("base", "Simplified joint and alternative paths"),
                ("power_independent", "Power unaffected by rain"),
                ("power_rain", "Rain triggers power failure"),
            )
        ],
        "acceptances": [
            {
                "id": "facts",
                "statement": "R=D=F=S=true",
                "rationale": "Read the operating log",
                "status": "active",
                "evidence_ids": ["observed"],
                "claim_id": "event",
                "constraints": [{"kind": "fact", "variable": name, "allowed": [True]} for name in ("R", "D", "F", "S")],
            }
        ],
        "specifications": [
            {
                "id": "spec",
                "label": "Two power mechanisms",
                "scope": "Declared finite class",
                "variables": variables,
                "equations": equations,
            }
        ],
        "branches": [
            {"id": "branch", "label": "Accepted operating log", "specification_id": "spec", "acceptance_ids": ["facts"]}
        ],
        "interventions": [
            {"id": "no_rain", "label": "Remove heavy rain", "specification_id": "spec", "assignments": {"R": False}}
        ],
        "investigations": [
            {
                "id": "case",
                "original_question": "Would production stop without rain?",
                "scope": "Factory case",
                "horizon": "One day",
                "status": "ready",
                "acceptance_criteria": ["Compute and explain the declared candidates, or expose gaps."],
                "targets": [
                    {
                        "id": "counterfactual",
                        "kind": "counterfactual",
                        "branch_id": "branch",
                        "intervention_id": "no_rain",
                        "outcome": "S",
                    }
                ],
            }
        ],
    }


def factory_graph():
    return prepare_update({}, changes=factory_changes(), reason="Constructed factory case")["after"]
