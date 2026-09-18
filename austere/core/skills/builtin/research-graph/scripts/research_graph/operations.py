"""Small explicit edits over canonical records, never presentation objects."""

import copy

from research_graph.errors import ResearchError
from research_graph.model import COLLECTIONS, prepare_update

IMMUTABLE = {"id", "kind", "needs_review", "retired", "superseded_by"}


def require(condition, message, **details):
    if not condition:
        raise ResearchError("invalid_operation", message, **details)


def patch_record(record, operation):
    values, unset = operation.get("set", {}), operation.get("unset", [])
    require(isinstance(values, dict), "set must be an object")
    require(isinstance(unset, list) and all(isinstance(k, str) for k in unset), "unset must be a field-name list")
    require(not (set(values) | set(unset)) & IMMUTABLE, "identity and managed fields cannot be patched")
    require(not set(values) & set(unset), "a field cannot occur in both set and unset")
    record.update(copy.deepcopy(values))
    for field in unset:
        require(field in record, f"cannot unset missing field: {field}")
        del record[field]


def revise(graph, operations, reason):
    require(isinstance(reason, str) and bool(reason.strip()), "reason is required")
    require(isinstance(operations, list), "batch input must be an array of operations")
    working = copy.deepcopy(graph)
    touched = {name: set() for name in COLLECTIONS}
    retired, reviewed = set(), set()
    metadata = {}
    for index, operation in enumerate(operations):
        try:
            require(isinstance(operation, dict), "operation must be an object")
            op = operation.get("op")
            allowed = {
                "add": {"op", "collection", "record"},
                "patch": {"op", "collection", "id", "set", "unset"},
                "retire": {"op", "collection", "id", "superseded_by"},
                "review": {"op", "collection", "id"},
            }
            require(op in allowed, "op must be add, patch, retire, or review")
            require(not set(operation) - allowed[op], "unexpected operation fields")
            collection = operation.get("collection")
            if collection == "metadata":
                require(op == "patch" and "id" not in operation, "metadata supports patch without id")
                current = {
                    key: working[key] for key in ("title", "question", "scope", "depth", "as_of", "main_claim_ids")
                }
                require(
                    not operation.get("unset"), "metadata fields cannot be unset; use empty as_of or main_claim_ids"
                )
                patch_record(current, operation)
                metadata.update(operation.get("set", {}))
                working.update(current)
                continue
            require(collection in COLLECTIONS, "unknown record collection")
            records = working[collection]
            if op == "add":
                record = operation.get("record")
                require(isinstance(record, dict) and isinstance(record.get("id"), str), "add needs a record with id")
                key = record["id"]
                require(not any(key in working[name] for name in COLLECTIONS), f"ID already exists: {key}")
                require(
                    not set(record) & {"needs_review", "retired", "superseded_by"},
                    "managed fields cannot be supplied to add",
                )
                records[key] = copy.deepcopy(record)
                touched[collection].add(key)
            else:
                key = operation.get("id")
                require(isinstance(key, str) and key in records, f"unknown {collection} ID: {key}")
                record = records[key]
                if op == "retire" and record.get("retired"):
                    require(not operation.get("superseded_by"), "retired records cannot be changed")
                    continue
                require(not record.get("retired"), f"retired ID cannot be changed: {key}")
                if op == "patch":
                    patch_record(record, operation)
                    touched[collection].add(key)
                elif op == "retire":
                    record["retired"] = True
                    if "superseded_by" in operation:
                        record["superseded_by"] = operation["superseded_by"]
                    touched[collection].add(key)
                    retired.add(key)
                else:
                    require(collection in {"nodes", "relations", "inferences"}, "only assessed records can be reviewed")
                    reviewed.add(key)
        except ResearchError as exc:
            exc.details.update(
                operation_index=index, collection=operation.get("collection") if isinstance(operation, dict) else None
            )
            raise
    changes = {
        name: [working[name][key] for key in sorted(keys) if working[name][key] != graph[name].get(key)]
        for name, keys in touched.items()
    }
    changes = {name: records for name, records in changes.items() if records}
    metadata = {key: value for key, value in metadata.items() if value != graph.get(key)}
    if metadata:
        changes["metadata"] = metadata
    if retired:
        changes["retire_ids"] = sorted(retired)
    if reviewed:
        changes["reviewed_ids"] = sorted(reviewed)
    if not changes:
        return graph
    state = {"research": {"schema_version": 1, "graphs": {graph["id"]: graph}}}
    candidate = prepare_update(
        state, graph_id=graph["id"], expected_revision=graph["revision"], changes=changes, reason=reason
    )["after"]
    # Clearing an absent/false review flag is not a material edit.
    normalized = copy.deepcopy(candidate)
    for name in COLLECTIONS:
        for record in normalized[name].values():
            if record.get("needs_review") is False:
                record.pop("needs_review", None)
    original = copy.deepcopy(graph)
    for name in COLLECTIONS:
        for record in original[name].values():
            if record.get("needs_review") is False:
                record.pop("needs_review", None)
    if all(normalized[k] == original[k] for k in graph if k not in {"revision", "updated_at", "history"}):
        return graph
    return candidate


def change_summary(graph, before=None):
    changed = [
        key
        for name in COLLECTIONS
        for key, value in graph[name].items()
        if before is None or before[name].get(key) != value
    ]
    return {
        "ok": True,
        "graph_id": graph["id"],
        "revision": graph["revision"],
        "no_change": before is not None and graph["revision"] == before["revision"],
        "changed_ids": sorted(changed),
        "needs_review_ids": sorted(
            key for name in COLLECTIONS for key, value in graph[name].items() if value.get("needs_review")
        ),
        "counts": {name: len(graph[name]) for name in COLLECTIONS},
    }
