from __future__ import annotations

import copy
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from research_graph.schema import CHANGES, COLLECTIONS, DERIVED, METADATA, RECORDS, RELATIONS, STATUSES, validate_shape
from research_graph.versions import append_versions, dependencies, live, validate_versions

SCHEMA_VERSION = 2
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
MAX_GRAPH_BYTES = 8 * 1024 * 1024


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _text(value: Any, label: str, *, optional: bool = False) -> None:
    _require(isinstance(value, str) and (optional or bool(value.strip())), f"{label} must be text")


def _ids(value: Any, label: str) -> list[str]:
    _require(isinstance(value, list) and all(isinstance(v, str) for v in value), f"{label} must be an ID list")
    _require(len(value) == len(set(value)), f"duplicate references in {label}")
    return value


def _active(record: dict) -> bool:
    return not record.get("retired", False)


def _acyclic(edges: list[tuple[str, str]], label: str) -> None:
    children: dict[str, set[str]] = {}
    degree: dict[str, int] = {}
    for source, target in edges:
        children.setdefault(source, set())
        degree.setdefault(source, 0)
        degree.setdefault(target, 0)
        if target not in children[source]:
            children[source].add(target)
            degree[target] += 1
    ready = [key for key, value in degree.items() if value == 0]
    seen = 0
    while ready:
        source = ready.pop()
        seen += 1
        for target in children.get(source, ()):
            degree[target] -= 1
            if degree[target] == 0:
                ready.append(target)
    _require(seen == len(degree), f"cycle in {label}; separate feedback into time-indexed events")


def graph_catalog(state: dict) -> dict[str, dict]:
    container = state.get("research")
    if container is None:
        return {}
    _require(
        isinstance(container, dict) and container.get("schema_version") == SCHEMA_VERSION,
        "unsupported research state schema; preserved without modification",
    )
    graphs = container.get("graphs")
    _require(isinstance(graphs, dict), "invalid research graph catalog")
    return graphs


@dataclass(frozen=True)
class ResearchGraph:
    data: dict[str, Any]

    def validate(self) -> None:
        graph = self.data
        _require(isinstance(graph, dict), "research graph must be an object")
        _require(
            type(graph.get("schema_version")) is int and graph["schema_version"] == SCHEMA_VERSION,
            "unsupported research graph schema",
        )
        for field in ("id", "revision", "title", "question", "scope", "depth", "updated_at"):
            _text(graph.get(field), field)
        _require(bool(_ID.fullmatch(graph["id"])), "invalid graph id")
        _text(graph.get("as_of", ""), "as_of", optional=True)
        all_records: dict[str, dict] = {}
        for name in COLLECTIONS:
            records = graph.get(name)
            _require(isinstance(records, dict), f"{name} must be an object")
            for key, record in records.items():
                validate_shape(record, RECORDS[name], f"{name}.{key}")
                _require(isinstance(key, str) and bool(_ID.fullmatch(key)), f"invalid ID in {name}")
                _require(key not in all_records, f"duplicate ID: {key}")
                _require(isinstance(record, dict) and record.get("id") == key, f"invalid record: {key}")
                _require(isinstance(record.get("retired", False), bool), f"invalid retired flag: {key}")
                _require(isinstance(record.get("needs_review", False), bool), f"invalid review flag: {key}")
                all_records[key] = record
        nodes, sources, evidence = graph["nodes"], graph["sources"], graph["evidence"]

        def refs(record: dict, field: str, targets: dict, *, required: bool = False) -> list[str]:
            values = _ids(record.get(field, []), f"{record['id']}.{field}")
            _require(not required or bool(values), f"{record['id']}.{field} is required")
            _require(all(key in targets for key in values), f"unknown reference in {record['id']}.{field}")
            return values

        def assessment(record: dict) -> None:
            _require(record.get("status", "unverified") in STATUSES, f"invalid status: {record['id']}")
            confidence = record.get("confidence")
            if confidence is not None:
                _require(confidence in ("low", "medium", "high"), "confidence must be low, medium, or high")
                _text(record.get("confidence_reason"), "confidence_reason")
            refs(record, "evidence_ids", evidence)
            refs(record, "opposing_evidence_ids", evidence)
            refs(record, "assumption_ids", graph["assumptions"])

        for record in all_records.values():
            successor = record.get("superseded_by")
            if successor:
                _require(successor in all_records and successor != record["id"], "invalid replacement reference")
                _require(record.get("retired") is True, "replaced records must be retired")
        for source in sources.values():
            _text(source.get("title"), "source title")
            _text(source.get("locator"), "source locator")
            for field in ("publisher", "published_at", "origin_group"):
                _text(source.get(field, ""), field, optional=True)
        for item in evidence.values():
            _require(item.get("source_id") in sources, "evidence requires a known source")
            _text(item.get("excerpt"), "evidence excerpt")
            _text(item.get("locator"), "evidence locator")
            _text(item.get("collected_at"), "evidence collected_at")
        for node in nodes.values():
            _require(node.get("kind") in ("entity", "event", "claim"), "invalid node kind")
            _text(node.get("label"), "node label")
            _text(node.get("detail", ""), "node detail", optional=True)
            assessment(node)
            for field in ("time_start", "time_end"):
                if node.get(field):
                    _text(node[field], field)
                    try:
                        datetime.fromisoformat(node[field].replace("Z", "+00:00"))
                    except ValueError as exc:
                        raise ValueError(f"{field} must be an ISO date/datetime, or omitted when unknown") from exc
        chronology, reasoning = [], []
        for relation in graph["relations"].values():
            source, target = relation.get("from_id"), relation.get("to_id")
            kind = relation.get("kind")
            _require(
                source in nodes and target in nodes and source != target, "relation endpoints must be distinct nodes"
            )
            _require(kind in RELATIONS, "invalid relation kind")
            _text(relation.get("basis"), "relation basis")
            assessment(relation)
            if kind in ("precedes", "causes", "contributes_to"):
                _require(nodes[source]["kind"] == nodes[target]["kind"] == "event", "event relation requires events")
            if kind in ("supports", "refutes"):
                _require(nodes[source]["kind"] in ("event", "claim"), "argument premise must be an event or claim")
                _require(nodes[target]["kind"] == "claim", "argument must target a claim")
            if kind == "involves":
                _require(
                    nodes[source]["kind"] == "event" and nodes[target]["kind"] == "entity",
                    "involves must point from event to entity",
                )
            if _active(relation):
                if kind == "precedes":
                    chronology.append((source, target))
                if kind == "supports":
                    reasoning.append((source, target))
        for inference in graph["inferences"].values():
            premises = refs(inference, "premise_ids", nodes, required=True)
            _require(len(premises) >= 2, "joint inference requires at least two premises")
            target = inference.get("conclusion_id")
            _require(target in nodes and nodes[target]["kind"] == "claim", "inference conclusion must be a claim")
            _text(inference.get("basis"), "inference basis")
            assessment(inference)
            if _active(inference):
                reasoning.extend((premise, target) for premise in premises)
        for label, edges in (("chronology", chronology), ("support dependencies", reasoning)):
            _acyclic(edges, label)
        for question in graph["questions"].values():
            _text(question.get("question"), "open question")
            _text(question.get("next_step"), "next step")
            refs(question, "affected_ids", all_records)
            _require(question.get("status", "open") in ("open", "resolved"), "invalid question status")
        for key in _ids(graph.get("main_claim_ids", []), "main_claim_ids"):
            _require(key in nodes and nodes[key]["kind"] == "claim", "main judgments must be claim nodes")
        history = graph.get("history")
        _require(isinstance(history, list) and bool(history), "history must contain at least one revision")
        revisions = set()
        previous_revision = None
        for entry in history:
            _require(isinstance(entry, dict), "invalid revision record")
            for key in ("revision", "at", "reason"):
                _text(entry.get(key), f"history.{key}")
            _require(entry["revision"] not in revisions, "duplicate revision")
            _require(entry.get("base_revision") == previous_revision, "broken revision history")
            _ids(entry.get("changed_ids"), "history.changed_ids")
            revisions.add(entry["revision"])
            previous_revision = entry["revision"]
        _require(previous_revision == graph["revision"], "current revision does not match history")
        from research_graph.investigation import validate_investigation

        validate_investigation(graph)
        validate_versions(graph)

        # Structural grounding only, never an automated truth/confidence score.
        def eligible(key: str) -> bool:
            node = nodes[key]
            return live(node) and node.get("status") == "supported"

        grounded: set[str] = set()
        for node in nodes.values():
            if eligible(node["id"]) and (
                any(live(evidence[k]) and live(sources[evidence[k]["source_id"]]) for k in node.get("evidence_ids", []))
                or any(
                    live(graph["assumptions"][k]) and graph["assumptions"][k].get("status", "active") == "active"
                    for k in node.get("assumption_ids", [])
                )
            ):
                grounded.add(node["id"])
        for _ in range(len(nodes) + 1):
            previous = len(grounded)
            for relation in graph["relations"].values():
                if (
                    _active(relation)
                    and relation["kind"] == "supports"
                    and relation.get("status") == "supported"
                    and not relation.get("needs_review")
                    and eligible(relation["to_id"])
                    and relation["from_id"] in grounded
                ):
                    grounded.add(relation["to_id"])
            for inference in graph["inferences"].values():
                if (
                    _active(inference)
                    and inference.get("status") == "supported"
                    and not inference.get("needs_review")
                    and eligible(inference["conclusion_id"])
                    and all(key in grounded for key in inference["premise_ids"])
                ):
                    grounded.add(inference["conclusion_id"])
            if len(grounded) == previous:
                break
        for name in ("nodes", "relations", "inferences"):
            for record in graph[name].values():
                if not live(record) or record.get("status") != "supported":
                    continue
                if name == "nodes" and record["kind"] != "claim":
                    continue
                direct = any(
                    live(evidence[k]) and live(sources[evidence[k]["source_id"]])
                    for k in record.get("evidence_ids", [])
                ) or any(
                    live(graph["assumptions"][k]) and graph["assumptions"][k].get("status", "active") == "active"
                    for k in record.get("assumption_ids", [])
                )
                inferred = (
                    record["id"] in grounded
                    if name == "nodes"
                    else record.get("kind") == "supports" and record["from_id"] in grounded
                    if name == "relations"
                    else all(k in grounded for k in record["premise_ids"])
                )
                _require(direct or inferred, f"supported record {record['id']} lacks evidence or grounded premises")
        _require(
            len(json.dumps(graph, ensure_ascii=False, allow_nan=False).encode("utf-8")) <= MAX_GRAPH_BYTES,
            "research graph exceeds 8 MiB; narrow the study or split graphs",
        )


def _mark_dependents(graph: dict, changed: set[str], before: dict | None = None, *, disposed=()) -> None:
    affected = set(changed)
    dependents: set[str] = set()
    records = {key: value for name in COLLECTIONS for key, value in graph[name].items()}
    # A redirected argument invalidates both its old and new conclusions.
    # Traverse the union so downstream links changed in the same batch count too.
    dependency_records = [
        record
        for snapshot in (before, graph)
        if snapshot is not None
        for name in COLLECTIONS
        for record in snapshot[name].values()
    ]
    while True:
        previous = len(affected)
        for record in dependency_records:
            key = record["id"]
            inputs = dependencies(record)
            if inputs & affected:
                affected.add(key)
                dependents.add(key)
            if key in affected:
                if record.get("kind") in ("supports", "refutes", "causes", "contributes_to"):
                    affected.add(record["to_id"])
                    dependents.add(record["to_id"])
                if "conclusion_id" in record:
                    affected.add(record["conclusion_id"])
                    dependents.add(record["conclusion_id"])
        if len(affected) == previous:
            break
    # Replacing a dependent record does not itself count as reassessment;
    # only reviewed_ids may explicitly clear its invalidation flag.
    for key in dependents:
        if key in records:
            records[key]["stale"] = True
            if key in graph["nodes"] or key in graph["relations"] or key in graph["inferences"]:
                records[key]["needs_review"] = True
    for gap in graph["gaps"].values():
        if gap["id"] not in disposed and not gap.get("retired") and set(gap.get("affected_ids", [])) & affected:
            gap["status"] = "open"
            gap["reason"] = "Affected input versions changed."
    for task in graph["tasks"].values():
        gap = graph["gaps"].get(task.get("gap_id"), {})
        if dependencies(task) & affected or set(gap.get("affected_ids", [])) & affected:
            if not task.get("retired") and task["status"] != "out_of_scope":
                if task["id"] not in disposed:
                    task["status"] = "pending"
                    task["reason"] = "Input versions changed; reassessment required."
                    task.pop("coverage", None)
                task["stale"] = False


def prepare_update(
    state: dict,
    *,
    changes: dict,
    reason: str,
    graph_id: str | None = None,
    expected_revision: str | None = None,
    internal: bool = False,
) -> dict:
    _text(reason, "change reason")
    validate_shape(changes, CHANGES)
    _require(isinstance(changes, dict), "changes must be an object")
    _require(set(changes) <= {*COLLECTIONS, "metadata", "retire_ids", "reviewed_ids"}, "unknown change field")
    graphs = graph_catalog(state)
    before = graphs.get(graph_id) if graph_id else None
    if graph_id is not None:
        _require(before is not None, "unknown research graph")
        ResearchGraph(before).validate()
        _require(expected_revision == before["revision"], "revision conflict; read the graph again")
    else:
        _require(expected_revision is None, "new graph must not have expected_revision")
    now = datetime.now(UTC).isoformat()
    graph = (
        copy.deepcopy(before)
        if before
        else {
            "schema_version": SCHEMA_VERSION,
            "id": "g-" + uuid.uuid4().hex[:16],
            "revision": "",
            "title": "",
            "question": "",
            "scope": "",
            "depth": "",
            "as_of": "",
            "investigation_id": "",
            "main_claim_ids": [],
            "history": [],
            "versions": {},
            **{name: {} for name in COLLECTIONS},
        }
    )
    metadata = changes.get("metadata", {})
    _require(
        isinstance(metadata, dict) and set(metadata) <= set(METADATA),
        "invalid graph metadata fields",
    )
    graph.update(copy.deepcopy(metadata))
    changed: set[str] = set()
    modified_existing: set[str] = set()
    for name in COLLECTIONS:
        values = changes.get(name, [])
        _require(isinstance(values, list), f"{name} updates must be an array of complete records")
        _require(
            internal or name not in DERIVED or not values, "computed records can only be generated by solve/report"
        )
        batch_ids: set[str] = set()
        for record in values:
            _require(isinstance(record, dict) and isinstance(record.get("id"), str), f"{name} record needs an id")
            key = record["id"]
            _require(key not in batch_ids, f"duplicate update: {key}")
            batch_ids.add(key)
            previous = graph[name].get(key)
            _require(name not in DERIVED or previous is None, "computed records are immutable; generate a new result")
            if record.get("needs_review") and not (previous and previous.get("needs_review")):
                raise ValueError("needs_review is managed by dependency invalidation, not supplied for new records")
            if previous == record:
                continue
            if previous is not None:
                _require(not previous.get("retired"), f"retired ID cannot be reused: {key}")
                _require(previous.get("kind") == record.get("kind"), f"cannot change kind of {key}")
                modified_existing.add(key)
            graph[name][key] = copy.deepcopy(record)
            if previous is not None and previous.get("needs_review"):
                graph[name][key]["needs_review"] = True
            if previous is not None and previous.get("stale"):
                graph[name][key]["stale"] = True
            changed.add(key)
    records = {key: value for name in COLLECTIONS for key, value in graph[name].items()}
    for key in _ids(changes.get("retire_ids", []), "retire_ids"):
        _require(key in records, f"unknown retired ID: {key}")
        records[key]["retired"] = True
        changed.add(key)
        modified_existing.add(key)
    if before:
        for key, item in records.items():
            old = next((before[name][key] for name in COLLECTIONS if key in before[name]), None)
            if old is not None and dependencies(item, graph) != dependencies(old, before):
                modified_existing.add(key)
    disposed = {
        item["id"]
        for collection in ("tasks", "gaps")
        for item in changes.get(collection, [])
        if before
        and item["id"] in before[collection]
        and any(item.get(field) != before[collection][item["id"]].get(field) for field in ("status", "reason"))
    }
    _mark_dependents(graph, modified_existing, before, disposed=disposed)
    if before:
        for item in graph["reports"].values():
            if item["id"] in before["reports"]:
                item["stale"] = True
        if before.get("investigation_id") != graph.get("investigation_id"):
            for item in graph["computations"].values():
                item["stale"] = True
    for key in _ids(changes.get("reviewed_ids", []), "reviewed_ids"):
        _require(key in records, f"unknown reviewed ID: {key}")
        _require(all(key not in graph[name] for name in DERIVED), "computed results require recomputation, not review")
        _require(not records[key].get("retired"), "retired records cannot be reviewed")
        records[key]["needs_review"] = False
        records[key]["stale"] = False
        changed.add(key)
    # A new investigation definition invalidates previous result snapshots, not vice versa.
    graph["revision"] = uuid.uuid4().hex
    graph["updated_at"] = now
    rebound = set(changed) - {key for key in records if records[key].get("stale")}
    version_changes = append_versions(graph, before, rebound)
    graph["history"].append(
        {
            "revision": graph["revision"],
            "base_revision": before["revision"] if before else None,
            "at": now,
            "reason": reason,
            "changed_ids": sorted(version_changes),
            "metadata_fields": sorted(metadata),
            "metadata": {key: copy.deepcopy(graph[key]) for key in METADATA},
            "record_versions": version_changes,
        }
    )
    ResearchGraph(graph).validate()
    return {"graph_id": graph["id"], "base_revision": before["revision"] if before else None, "after": graph}


def apply_mutation(state: dict, mutation: dict, *, replay: bool = False) -> None:
    graph = mutation["after"]
    ResearchGraph(graph).validate()
    _require(mutation["graph_id"] == graph["id"], "mutation graph mismatch")
    graphs = graph_catalog(state)
    current = graphs.get(graph["id"])
    if replay and current and any(entry["revision"] == graph["revision"] for entry in current["history"]):
        return
    _require(
        (current["revision"] if current else None) == mutation["base_revision"],
        "revision conflict; read the graph again",
    )
    updated = {**graphs, graph["id"]: copy.deepcopy(graph)}
    state["research"] = {"schema_version": SCHEMA_VERSION, "graphs": updated}
