"""Shared semantic views; presentation never invents graph relationships."""

from __future__ import annotations

import copy
from typing import Any

from research_graph.model import COLLECTIONS, ResearchGraph, graph_catalog

STATUS_LABELS = {
    "unverified": "待验证",
    "supported": "有证据支持",
    "disputed": "存在争议",
    "refuted": "已被反驳",
    "computed": "模型条件下的计算",
}
RELATION_LABELS = {
    "precedes": "先于",
    "causes": "导致",
    "contributes_to": "促成",
    "supports": "支持",
    "refutes": "反驳",
    "involves": "涉及",
    "premise": "共同前提",
    "conclusion": "联合推断",
}
VIEWS = ("summary", "timeline", "causal", "reasoning", "evidence", "changes")


def catalog_rows(state: dict) -> list[dict]:
    rows = []
    for graph in graph_catalog(state).values():
        rows.append(
            {
                "id": graph.get("id"),
                "title": graph.get("title"),
                "revision": graph.get("revision"),
                "main_claim_ids": graph.get("main_claim_ids", []),
                "needs_review": sum(
                    bool(r.get("needs_review"))
                    for name in ("nodes", "relations", "inferences")
                    for r in graph.get(name, {}).values()
                ),
            }
        )
    return rows


def graph_snapshot(state: dict, graph_id: str) -> dict:
    graph = graph_catalog(state).get(graph_id)
    if graph is None:
        raise ValueError("unknown research graph")
    ResearchGraph(graph).validate()
    return copy.deepcopy(graph)


def semantic_view(
    graph: dict, view: str = "summary", focus_id: str | None = None, branch_id: str | None = None
) -> dict[str, Any]:
    if view not in VIEWS:
        raise ValueError(f"unknown research view; choose {VIEWS}")
    nodes = {key: node for key, node in graph["nodes"].items() if node.get("branch_id") in (None, branch_id)}
    links = []
    allowed = {
        "timeline": {"precedes", "involves"},
        "causal": {"causes", "contributes_to", "involves"},
        "reasoning": {"supports", "refutes"},
    }
    for relation in graph["relations"].values():
        if relation.get("branch_id") not in (None, branch_id):
            continue
        if relation.get("retired") or (view in allowed and relation["kind"] not in allowed[view]):
            continue
        links.append({**relation, "label": RELATION_LABELS[relation["kind"]]})
    arguments = [*graph["inferences"].values()] if view in ("summary", "reasoning") else []
    if view in ("summary", "causal"):
        arguments.extend(
            {**item, "basis": item["mechanism"] + "; " + item["conditions"]} for item in graph["mechanisms"].values()
        )
    if arguments:
        for inference in arguments:
            if inference.get("branch_id") not in (None, branch_id):
                continue
            for key in (*inference["premise_ids"], inference["conclusion_id"]):
                nodes[key] = graph["nodes"][key]
            if inference.get("retired"):
                continue
            withdrawn_premise = any(graph["nodes"][key].get("retired") for key in inference["premise_ids"])
            nodes[inference["id"]] = {
                **inference,
                "kind": "inference",
                "label": "含已撤回的必要前提" if withdrawn_premise else "需要全部前提成立",
            }
            for premise in inference["premise_ids"]:
                links.append(
                    {
                        **inference,
                        "id": f"{inference['id']}:{premise}",
                        "record_id": inference["id"],
                        "from_id": premise,
                        "to_id": inference["id"],
                        "kind": "premise",
                        "label": "共同前提（已撤回）" if graph["nodes"][premise].get("retired") else "共同前提",
                    }
                )
            links.append(
                {
                    **inference,
                    "id": f"{inference['id']}:out",
                    "record_id": inference["id"],
                    "from_id": inference["id"],
                    "to_id": inference["conclusion_id"],
                    "kind": "conclusion",
                    "label": "联合推断",
                }
            )
    selected = set(nodes)
    if view == "timeline":
        selected = {key for key, node in nodes.items() if node["kind"] == "event"}
    elif view == "causal":
        selected = {key for key, node in nodes.items() if node["kind"] in ("event", "entity", "inference")}
    elif view == "reasoning":
        selected = {key for key, node in nodes.items() if node["kind"] != "entity"}
    if focus_id:
        all_records = {key: value for name in COLLECTIONS for key, value in graph[name].items()}
        if focus_id not in all_records:
            raise ValueError("unknown focus ID")
        selected = {focus_id}
        for link in links:
            if focus_id in (link["from_id"], link["to_id"], link.get("record_id"), link["id"]):
                selected.update((link["from_id"], link["to_id"]))
        if focus_id in graph["evidence"] or focus_id in graph["sources"]:
            evidence_ids = {focus_id} | {k for k, e in graph["evidence"].items() if e["source_id"] == focus_id}
            selected.update(k for k, n in nodes.items() if evidence_ids & set(n.get("evidence_ids", [])))
    # Keep every endpoint of a displayed joint argument, including withdrawn premises.
    # Hiding one would incorrectly suggest the remaining premises are sufficient.
    required_inference_nodes = set()
    for inference in arguments:
        if inference["id"] in nodes and inference["id"] in selected:
            required_inference_nodes.update((*inference["premise_ids"], inference["conclusion_id"]))
    selected.update(required_inference_nodes)
    visible_nodes = [
        node
        for key, node in nodes.items()
        if key in selected and (not node.get("retired") or key in required_inference_nodes)
    ]
    visible_nodes.sort(key=lambda n: (not bool(n.get("time_start")), n.get("time_start", ""), n["id"]))
    node_ids = {node["id"] for node in visible_nodes}
    links = [link for link in links if link["from_id"] in node_ids and link["to_id"] in node_ids]
    focused = (
        next((graph[name][focus_id] for name in COLLECTIONS if focus_id in graph[name]), None) if focus_id else None
    )
    relevant = selected | {link.get("record_id", link["id"]) for link in links}
    if focus_id:
        relevant.add(focus_id)
    evidence_ids = {
        key for name in COLLECTIONS for key, entry in graph[name].items() if key in relevant and name == "evidence"
    }
    evidence_ids.update(
        e
        for name in COLLECTIONS
        for key, entry in graph[name].items()
        if key in relevant
        for e in entry.get("evidence_ids", [])
    )
    evidence_ids.update(key for key, entry in graph["evidence"].items() if entry["source_id"] == focus_id)
    sources = {graph["evidence"][key]["source_id"] for key in evidence_ids}
    return {
        "view": view,
        "nodes": visible_nodes,
        "links": links,
        "main_claim_ids": [key for key in graph["main_claim_ids"] if not focus_id or key in selected],
        "focus": focused,
        "disputes": sorted(
            (
                record
                for name in ("nodes", "relations", "inferences")
                for record in graph[name].values()
                if (record.get("status") in ("disputed", "refuted") or record.get("needs_review"))
                and (not focus_id or record["id"] in relevant)
            ),
            key=lambda record: record["id"],
        ),
        "questions": [
            entry
            for entry in graph["questions"].values()
            if not focus_id or entry["id"] == focus_id or relevant.intersection(entry.get("affected_ids", []))
        ],
        "evidence": [entry for key, entry in graph["evidence"].items() if not focus_id or key in evidence_ids],
        "sources": [entry for key, entry in graph["sources"].items() if not focus_id or key in sources],
        "changes": [entry for entry in graph["history"] if not focus_id or relevant.intersection(entry["changed_ids"])],
        "counts": {name: len(graph[name]) for name in COLLECTIONS},
    }


def read_graph(
    state: dict,
    graph_id: str | None = None,
    *,
    view: str = "summary",
    focus_id: str | None = None,
    offset: int = 0,
    limit: int = 30,
) -> dict:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a nonnegative integer")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if graph_id is None:
        rows = catalog_rows(state)
        return {"graphs": rows[offset : offset + limit], "total": len(rows)}
    graph = graph_snapshot(state, graph_id)
    projection = semantic_view(graph, view, focus_id)
    sections = ("nodes", "links", "disputes", "questions", "evidence", "sources", "changes")
    totals = {key: len(projection[key]) for key in sections}
    for key in sections:
        if view == "summary" and key in ("evidence", "sources", "changes"):
            projection[key] = []
        else:
            projection[key] = projection[key][offset : offset + limit]
    return {
        "graph_id": graph_id,
        "revision": graph["revision"],
        "title": graph["title"],
        "question": graph["question"],
        "scope": graph["scope"],
        "depth": graph["depth"],
        "as_of": graph["as_of"],
        **projection,
        "totals": totals,
        "offset": offset,
        "limit": limit,
    }
