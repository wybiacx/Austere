"""Bounded canonical queries, separate from the reader's visual projection."""

from research_graph.errors import ResearchError
from research_graph.model import COLLECTIONS


def page(items, offset=0, limit=20):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ResearchError("invalid_pagination", "offset must be nonnegative and limit must be 1..100")
    return {
        "items": items[offset : offset + limit],
        "total": len(items),
        "offset": offset,
        "limit": limit,
        "next_offset": offset + limit if offset + limit < len(items) else None,
    }


def record(graph, key):
    for collection in COLLECTIONS:
        if key in graph[collection]:
            return collection, graph[collection][key]
    raise ResearchError("not_found", "unknown record ID", record_id=key)


def summary(graph):
    return {
        "id": graph["id"],
        "title": graph["title"],
        "question": graph["question"],
        "revision": graph["revision"],
        "scope": graph["scope"],
        "depth": graph["depth"],
        "as_of": graph["as_of"],
        "main_claims": [graph["nodes"][key] for key in graph["main_claim_ids"]],
        "counts": {name: len(graph[name]) for name in COLLECTIONS},
        "needs_review": sum(bool(r.get("needs_review")) for name in COLLECTIONS for r in graph[name].values()),
    }


def evidence(graph, key, transitive=False, offset=0, limit=20):
    collection, item = record(graph, key)
    selected = set()
    # Direct inspection retains history; transitive queries only follow live objects.
    if not transitive or not item.get("retired"):
        selected.update(item.get("evidence_ids", []))
        if collection == "sources":
            selected.update(k for k, e in graph["evidence"].items() if e["source_id"] == key)
        elif collection == "evidence":
            selected.add(key)
    if transitive:
        pending, seen = [key], set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            _, entry = record(graph, current)
            if entry.get("retired"):
                continue
            selected.update(entry.get("evidence_ids", []))
            pending.extend(entry.get("premise_ids", []))
            if "from_id" in entry:
                pending.append(entry["from_id"])
            pending.extend(
                r["id"]
                for r in graph["relations"].values()
                if not r.get("retired") and r["to_id"] == current and r["kind"] in {"supports", "refutes"}
            )
            pending.extend(
                r["id"] for r in graph["inferences"].values() if not r.get("retired") and r["conclusion_id"] == current
            )
    result = page([graph["evidence"][k] for k in sorted(selected)], offset, limit)
    source_ids = sorted({e["source_id"] for e in result["items"]})
    result["sources"] = [graph["sources"][k] for k in source_ids]
    return result


def chain(graph, view, focus=None, offset=0, limit=20):
    kinds = {
        "timeline": {"precedes", "involves"},
        "causal": {"causes", "contributes_to", "involves"},
        "reasoning": {"supports", "refutes"},
    }[view]
    if focus:
        record(graph, focus)
    items = []
    for collection in ("relations", "inferences"):
        for key, entry in sorted(graph[collection].items()):
            if entry.get("retired"):
                continue
            if collection == "relations":
                if entry["kind"] not in kinds:
                    continue
                endpoints = [entry["from_id"], entry["to_id"]]
            else:
                if view != "reasoning":
                    continue
                endpoints = [*entry["premise_ids"], entry["conclusion_id"]]
            if focus and focus not in [key, *endpoints]:
                continue
            items.append({"collection": collection, "record": entry, "node_ids": endpoints})
    result = page(items, offset, limit)
    node_ids = sorted({key for item in result["items"] for key in item["node_ids"]})
    result["nodes"] = [graph["nodes"][key] for key in node_ids]
    return result


def gaps(graph, offset=0, limit=20):
    items = []
    for name in ("nodes", "relations", "inferences", "questions", "gaps", "mechanisms"):
        for _key, item in sorted(graph[name].items()):
            if (
                (name in {"questions", "gaps"} and item.get("status", "open") == "open" and not item.get("retired"))
                or item.get("needs_review")
                or item.get("stale")
                or item.get("status") in {"disputed", "refuted"}
            ):
                items.append({"collection": name, "record": item})
    return page(items, offset, limit)
