"""Field semantics printed only for the requested add/patch command."""

from research_graph.schema import MANAGED, RECORDS

FIELD_HELP = {
    "id": "Stable graph-wide ID; start with a letter/digit, then letters/digits/_.-; at most 64 characters.",
    "kind": "Record type. Relation directions are defined below; kind cannot later be patched.",
    "label": "Short user-language label; put qualifications in detail.",
    "detail": "Explanation, limitations or context for this node.",
    "status": "Assessment of this record, independent of endpoint states; defaults to unverified (questions: open).",
    "evidence_ids": "IDs of evidence excerpts that directly bear on this record; not source IDs.",
    "confidence": "Qualitative confidence; requires confidence_reason. Never a computed probability.",
    "confidence_reason": "Why independence, directness, recency and conflicts justify the confidence level.",
    "time_start": "ISO event date/datetime when known; omit if unknown. Not the publication or collection date.",
    "time_end": "Optional ISO end date/datetime for the event.",
    "title": "Source title, preserving enough detail to locate the original.",
    "locator": "Source: URL or file location. Evidence: precise passage/page/line within its source.",
    "publisher": "Original publishing organization or author, when known.",
    "published_at": "Original publication time, when known; not the collection time.",
    "origin_group": "Shared identifier for reposts/copies of one original; copies are not independent corroboration.",
    "source_id": "ID of the source record containing this excerpt.",
    "excerpt": "Relevant quotation or clearly attributed excerpt; do not invent missing source text.",
    "collected_at": "When this investigation obtained the evidence (ISO date/datetime).",
    "from_id": "Source node: earlier event, cause, argument premise, or participating event.",
    "to_id": "Target node: later event, effect, claim, or involved entity.",
    "basis": "Brief explanation of the link or inference; not proof merely because it is nonempty.",
    "premise_ids": "At least two distinct node IDs that must jointly hold; each alone is not sufficient.",
    "conclusion_id": "Claim node ID supported by all joint premises together.",
    "question": "The unresolved research question.",
    "affected_ids": "Record IDs whose interpretation depends on resolving this question.",
    "next_step": "Concrete evidence to seek next to close the gap.",
}


def field_help(collection):
    schema = RECORDS[collection]
    lines = ["Fields (omitted optional values remain absent):"]
    for key, definition in schema["properties"].items():
        if key in MANAGED:
            continue
        required = "required" if key in schema["required"] else "optional"
        choices = "; choices=" + "/".join(definition["enum"]) if "enum" in definition else ""
        description = FIELD_HELP.get(key, "See references/model.md and references/causal.md for the typed contract.")
        if collection == "mechanisms" and key == "premise_ids":
            description = "One or more antecedent node IDs, jointly considered under the stated conditions."
        if collection == "mechanisms" and key == "conclusion_id":
            description = "Event or state-claim node explained by this candidate mechanism."
        lines.append(f"  {key} ({required}, {definition.get('type', 'value')}{choices}): {description}")
    if collection == "relations":
        lines.append(
            "Directions: precedes/causes/contributes_to: event -> event; supports/refutes: event/claim -> claim; "
            "involves: event -> entity. Order alone is not causation."
        )
    lines.append(
        "Supported claims/arguments require active evidence or grounded premises. "
        "IDs may refer to records added in the same batch. Use retire/review for managed flags."
    )
    return "\n".join(lines)
