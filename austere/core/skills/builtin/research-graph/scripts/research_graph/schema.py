import math

STATUSES = ("unverified", "supported", "disputed", "refuted")
RELATIONS = ("precedes", "causes", "contributes_to", "supports", "refutes", "involves")

TEXT = {"type": "string"}
IDS = {"type": "array", "items": TEXT}
REF = {"type": "object", "properties": {"id": TEXT, "version": {"type": "integer"}}, "required": ["id", "version"]}
COMMON = {
    "id": TEXT,
    "retired": {"type": "boolean"},
    "superseded_by": TEXT,
    "needs_review": {"type": "boolean"},
    "version": {"type": "integer"},
    "stale": {"type": "boolean"},
    "dependency_refs": {"type": "array", "items": REF},
    "depends_on": IDS,
}
ASSESSMENT = {
    "status": {"type": "string", "enum": list(STATUSES)},
    "evidence_ids": IDS,
    "opposing_evidence_ids": IDS,
    "assumption_ids": IDS,
    "origin": {"type": "string", "enum": ["reported", "derived", "inferred"]},
    "branch_id": TEXT,
    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    "confidence_reason": TEXT,
}


def obj(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def validate_shape(value, schema, path="changes"):
    """Validate the small JSON-schema subset used by the research wire format."""
    if "oneOf" in schema:
        for choice in schema["oneOf"]:
            try:
                validate_shape(value, choice, path)
                return
            except ValueError:
                pass
        raise ValueError(f"invalid value for {path}")
    kind = schema["type"]
    valid = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "boolean": isinstance(value, bool),
        "integer": type(value) is int,
        "number": type(value) in (int, float) and math.isfinite(value),
    }
    if not valid.get(kind, False):
        raise ValueError(f"{path} must be {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"invalid value for {path}")
    if kind == "object":
        properties = schema.get("properties", {})
        extra = set(value) - set(properties)
        if (extra and not schema.get("additionalProperties", False)) or set(schema.get("required", ())) - set(value):
            raise ValueError(f"unknown or missing fields in {path}")
        for key, child in value.items():
            if key in properties:
                validate_shape(child, properties[key], f"{path}.{key}")
    if kind == "array":
        for index, child in enumerate(value):
            validate_shape(child, schema["items"], f"{path}[{index}]")


RECORDS = {
    "nodes": obj(
        {
            **COMMON,
            **ASSESSMENT,
            "kind": {"type": "string", "enum": ["entity", "event", "claim"]},
            "label": TEXT,
            "detail": TEXT,
            "time_start": TEXT,
            "time_end": TEXT,
        },
        ("id", "kind", "label"),
    ),
    "sources": obj(
        {**COMMON, "title": TEXT, "locator": TEXT, "publisher": TEXT, "published_at": TEXT, "origin_group": TEXT},
        ("id", "title", "locator"),
    ),
    "evidence": obj(
        {
            **COMMON,
            "source_id": TEXT,
            "excerpt": TEXT,
            "locator": TEXT,
            "collected_at": TEXT,
            "event_time": TEXT,
            "snapshot": TEXT,
        },
        ("id", "source_id", "excerpt", "locator", "collected_at"),
    ),
    "relations": obj(
        {
            **COMMON,
            **ASSESSMENT,
            "from_id": TEXT,
            "to_id": TEXT,
            "basis": TEXT,
            "kind": {"type": "string", "enum": list(RELATIONS)},
        },
        ("id", "from_id", "to_id", "basis", "kind"),
    ),
    "inferences": obj(
        {**COMMON, **ASSESSMENT, "premise_ids": IDS, "conclusion_id": TEXT, "basis": TEXT},
        ("id", "premise_ids", "conclusion_id", "basis"),
    ),
    "questions": obj(
        {
            **COMMON,
            "question": TEXT,
            "affected_ids": IDS,
            "next_step": TEXT,
            "status": {"type": "string", "enum": ["open", "resolved"]},
        },
        ("id", "question", "next_step"),
    ),
}
VALUE = {"oneOf": [{"type": "boolean"}, TEXT]}
VALUES = {"type": "array", "items": VALUE}
JSON_OBJECT = {"type": "object", "additionalProperties": True}


def array(item):
    return {"type": "array", "items": item}


def enum(*values):
    return {"type": "string", "enum": list(values)}


CONSTRAINT = obj(
    {"kind": enum("fact", "background", "equation"), "variable": TEXT, "allowed": VALUES},
    ("kind", "variable", "allowed"),
)
CONDITION = obj(
    {"world": enum("baseline", "intervention"), "variable": TEXT, "allowed": VALUES}, ("world", "variable", "allowed")
)
TARGET = obj(
    {
        "id": TEXT,
        "kind": enum("fact", "explanation", "counterfactual", "scenario"),
        "node_id": TEXT,
        "branch_id": TEXT,
        "outcome": TEXT,
        "intervention_id": TEXT,
        "scenario_id": TEXT,
        "disposition": enum("pending", "bounded", "out_of_scope"),
        "reason": TEXT,
        "gap_ids": IDS,
    },
    ("id", "kind"),
)
VARIABLE = obj(
    {
        "id": TEXT,
        "role": enum("background", "endogenous"),
        "domain": VALUES,
        "meaning": TEXT,
        "entity": TEXT,
        "time": TEXT,
        "node_id": TEXT,
    },
    ("id", "role", "domain", "meaning", "entity", "time"),
)
EQUATION = obj(
    {
        "id": TEXT,
        "target": TEXT,
        "expression": JSON_OBJECT,
        "evidence_ids": IDS,
        "assumption_ids": IDS,
        "acceptance_ids": IDS,
    },
    ("id", "target", "expression"),
)
RECORDS.update(
    {
        "assumptions": obj(
            {
                **COMMON,
                "label": TEXT,
                "rationale": TEXT,
                "scope": TEXT,
                "status": enum("active", "disputed"),
                "evidence_ids": IDS,
            },
            ("id", "label", "rationale", "scope"),
        ),
        "acceptances": obj(
            {
                **COMMON,
                "statement": TEXT,
                "rationale": TEXT,
                "evidence_ids": IDS,
                "assumption_ids": IDS,
                "claim_id": TEXT,
                "constraints": array(CONSTRAINT),
                "status": enum("proposed", "active", "disputed"),
            },
            ("id", "statement", "rationale", "status"),
        ),
        "mechanisms": obj(
            {
                **COMMON,
                **ASSESSMENT,
                "premise_ids": IDS,
                "conclusion_id": TEXT,
                "mechanism": TEXT,
                "conditions": TEXT,
                "predictions": IDS,
                "defeaters": IDS,
                "branch_id": TEXT,
                "equation_ids": IDS,
            },
            ("id", "premise_ids", "conclusion_id", "mechanism", "conditions"),
        ),
        "investigations": obj(
            {
                **COMMON,
                "original_question": TEXT,
                "scope": TEXT,
                "horizon": TEXT,
                "targets": array(TARGET),
                "user_premise_ids": IDS,
                "acceptance_criteria": IDS,
                "status": enum("pending", "ready"),
            },
            ("id", "original_question", "scope", "horizon", "targets", "acceptance_criteria", "status"),
        ),
        "gaps": obj(
            {
                **COMMON,
                "kind": enum(
                    "fact",
                    "mechanism",
                    "background",
                    "disagreement",
                    "conflict",
                    "applicability",
                    "search",
                    "capability",
                ),
                "question": TEXT,
                "affected_ids": IDS,
                "target_ids": IDS,
                "witness_ids": IDS,
                "status": enum("open", "resolved"),
                "reason": TEXT,
                "critical": {"type": "boolean"},
            },
            ("id", "kind", "question", "target_ids"),
        ),
        "tasks": obj(
            {
                **COMMON,
                "gap_id": TEXT,
                "target_ids": IDS,
                "action": TEXT,
                "critical": {"type": "boolean"},
                "status": enum("pending", "completed", "exhausted", "blocked", "out_of_scope"),
                "reason": TEXT,
                "coverage": TEXT,
                "prerequisite_ids": IDS,
                "priority": {"type": "integer"},
            },
            ("id", "action", "target_ids", "critical", "status"),
        ),
        "probes": obj(
            {
                **COMMON,
                "task_id": TEXT,
                "interface": TEXT,
                "parameters": JSON_OBJECT,
                "scope": TEXT,
                "window": TEXT,
                "requested_snapshot": TEXT,
                "snapshot": TEXT,
                "called_at": TEXT,
                "status": enum("ok", "no_match", "unavailable", "timeout", "partial"),
                "coverage": TEXT,
                "truncated": {"type": "boolean"},
                "response": TEXT,
                "response_ids": IDS,
                "cost": JSON_OBJECT,
                "retry_reason": TEXT,
            },
            (
                "id",
                "task_id",
                "interface",
                "parameters",
                "scope",
                "window",
                "requested_snapshot",
                "snapshot",
                "called_at",
                "status",
                "coverage",
                "truncated",
                "response",
            ),
        ),
        "specifications": obj(
            {**COMMON, "label": TEXT, "scope": TEXT, "variables": array(VARIABLE), "equations": array(EQUATION)},
            ("id", "label", "scope", "variables", "equations"),
        ),
        "branches": obj(
            {**COMMON, "label": TEXT, "specification_id": TEXT, "acceptance_ids": IDS},
            ("id", "label", "specification_id", "acceptance_ids"),
        ),
        "interventions": obj(
            {**COMMON, "label": TEXT, "specification_id": TEXT, "assignments": JSON_OBJECT},
            ("id", "label", "specification_id", "assignments"),
        ),
        "scenarios": obj(
            {
                **COMMON,
                "label": TEXT,
                "specification_id": TEXT,
                "horizon": TEXT,
                "conditions": array(CONDITION),
                "verification_indicators": IDS,
                "assumption_ids": IDS,
                "evidence_ids": IDS,
            },
            ("id", "label", "specification_id", "horizon", "conditions", "verification_indicators"),
        ),
        "computations": obj(
            {
                **COMMON,
                "investigation_id": TEXT,
                "branch_id": TEXT,
                "intervention_id": TEXT,
                "outcome": TEXT,
                "scenario_id": TEXT,
                "result": JSON_OBJECT,
                "input_revision": TEXT,
            },
            ("id", "investigation_id", "branch_id", "intervention_id", "outcome", "result", "input_revision"),
        ),
        "reports": obj(
            {
                **COMMON,
                "input_revision": TEXT,
                "stop_reason": enum("scope_resolved", "limited", "budget"),
                "answer": JSON_OBJECT,
            },
            ("id", "input_revision", "stop_reason", "answer"),
        ),
    }
)
COLLECTIONS = tuple(RECORDS)
DERIVED = frozenset({"computations", "reports"})
MANAGED = frozenset({"version", "dependency_refs", "stale", "needs_review", "retired", "superseded_by"})
METADATA = {key: TEXT for key in ("title", "question", "scope", "depth", "as_of", "investigation_id")}
METADATA["main_claim_ids"] = IDS
CHANGES = obj(
    {
        "metadata": obj(METADATA),
        **{name: {"type": "array", "items": schema} for name, schema in RECORDS.items()},
        "retire_ids": IDS,
        "reviewed_ids": IDS,
    }
)
