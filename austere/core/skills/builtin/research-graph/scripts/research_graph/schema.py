STATUSES = ("unverified", "supported", "disputed", "refuted")
RELATIONS = ("precedes", "causes", "contributes_to", "supports", "refutes", "involves")

TEXT = {"type": "string"}
IDS = {"type": "array", "items": TEXT}
COMMON = {"id": TEXT, "retired": {"type": "boolean"}, "superseded_by": TEXT, "needs_review": {"type": "boolean"}}
ASSESSMENT = {
    "status": {"type": "string", "enum": list(STATUSES)},
    "evidence_ids": IDS,
    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    "confidence_reason": TEXT,
}


def obj(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def validate_shape(value, schema, path="changes"):
    """Validate the small JSON-schema subset used by the research wire format."""
    kind = schema["type"]
    valid = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "boolean": isinstance(value, bool),
    }
    if not valid.get(kind, False):
        raise ValueError(f"{path} must be {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"invalid value for {path}")
    if kind == "object":
        properties = schema["properties"]
        if set(value) - set(properties) or set(schema.get("required", ())) - set(value):
            raise ValueError(f"unknown or missing fields in {path}")
        for key, child in value.items():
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
        {**COMMON, "source_id": TEXT, "excerpt": TEXT, "locator": TEXT, "collected_at": TEXT},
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
CHANGES = obj(
    {
        "metadata": obj(
            {key: TEXT for key in ("title", "question", "scope", "depth", "as_of")} | {"main_claim_ids": IDS}
        ),
        **{name: {"type": "array", "items": schema} for name, schema in RECORDS.items()},
        "retire_ids": IDS,
        "reviewed_ids": IDS,
    }
)
