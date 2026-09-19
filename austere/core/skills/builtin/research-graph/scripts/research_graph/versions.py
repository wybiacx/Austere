"""Immutable record versions and reconstruction; no conversation state is involved."""

import copy

from research_graph.schema import COLLECTIONS, METADATA, RECORDS, validate_shape


def records(graph):
    return {key: item for name in COLLECTIONS for key, item in graph[name].items()}


def live(item):
    return not any(item.get(flag, False) for flag in ("retired", "stale", "needs_review"))


def dependencies(item, graph=None):
    """Semantic inputs, separate from navigational/affected-target links."""
    result = set(item.get("depends_on", []))
    for key in (
        "evidence_ids",
        "opposing_evidence_ids",
        "assumption_ids",
        "acceptance_ids",
        "premise_ids",
        "user_premise_ids",
        "prerequisite_ids",
    ):
        result.update(item.get(key, []))
    for key in (
        "source_id",
        "from_id",
        "specification_id",
        "branch_id",
        "intervention_id",
        "scenario_id",
        "investigation_id",
    ):
        if item.get(key):
            result.add(item[key])
    for equation in item.get("equations", []):
        for key in ("evidence_ids", "assumption_ids", "acceptance_ids"):
            result.update(equation.get(key, []))
    for variable in item.get("variables", []):
        if variable.get("node_id"):
            result.add(variable["node_id"])
    # Only positive arguments form provenance. Causal candidates may form loops.
    if graph and item["id"] in graph["nodes"]:
        for relation in graph["relations"].values():
            if not relation.get("retired") and relation["kind"] == "supports" and relation["to_id"] == item["id"]:
                result.add(relation["id"])
        for inference in graph["inferences"].values():
            if not inference.get("retired") and inference["conclusion_id"] == item["id"]:
                result.add(inference["id"])
    return result


def append_versions(graph, before, rebind):
    old = records(before) if before else {}
    current = records(graph)
    changed = {key for key, item in current.items() if item != old.get(key)}
    # New support arguments change the target's provenance even when its prose is unchanged.
    for key, item in current.items():
        if key in old and dependencies(item, graph) != dependencies(old[key], before):
            changed.add(key)
            rebind.add(key)
    for key in changed:
        current[key]["version"] = old.get(key, {}).get("version", 0) + 1
    for key in changed:
        item = current[key]
        if key in rebind or key not in old or live(item):
            deps = dependencies(item, graph)
            if key in deps or not deps <= current.keys():
                raise ValueError(f"unknown or self dependency: {key}")
            item["dependency_refs"] = [{"id": dep, "version": current[dep]["version"]} for dep in sorted(deps)]
        else:
            item["dependency_refs"] = copy.deepcopy(old[key].get("dependency_refs", []))
    versions = graph.setdefault("versions", {})
    collection_by_id = {key: name for name in COLLECTIONS for key in graph[name]}
    for key in sorted(changed):
        item = current[key]
        versions.setdefault(key, {})[str(item["version"])] = {
            "collection": collection_by_id[key],
            "revision": graph["revision"],
            "record": copy.deepcopy(item),
        }
    return {key: current[key]["version"] for key in sorted(changed)}


def validate_versions(graph):
    versions = graph.get("versions")
    if not isinstance(versions, dict):
        raise ValueError("immutable versions are required")
    revision_order = {entry["revision"]: i for i, entry in enumerate(graph["history"])}
    vertices, edges = set(), []
    for key, entries in versions.items():
        if not isinstance(entries, dict) or set(entries) != {str(i) for i in range(1, len(entries) + 1)}:
            raise ValueError(f"broken record version sequence: {key}")
        for number, entry in entries.items():
            collection, item = entry["collection"], entry["record"]
            if collection not in COLLECTIONS or entry["revision"] not in revision_order:
                raise ValueError("unknown version collection or revision")
            validate_shape(item, RECORDS[collection], f"versions.{key}.{number}")
            if item["id"] != key or type(item.get("version")) is not int or item["version"] != int(number):
                raise ValueError("record version identity mismatch")
            vertex = (key, int(number))
            vertices.add(vertex)
            seen = set()
            for ref in item.get("dependency_refs", []):
                parent = (ref["id"], ref["version"])
                if parent in seen or type(parent[1]) is not int or parent[1] < 1:
                    raise ValueError("invalid or duplicate dependency version")
                seen.add(parent)
                dependency = versions.get(parent[0], {}).get(str(parent[1]))
                if dependency is None or revision_order[dependency["revision"]] > revision_order[entry["revision"]]:
                    raise ValueError("unknown or future dependency version")
                edges.append((parent, vertex))
    children = {v: set() for v in vertices}
    degree = dict.fromkeys(vertices, 0)
    for parent, child in edges:
        children[parent].add(child)
        degree[child] += 1
    ready = [v for v, count in degree.items() if count == 0]
    visited = 0
    while ready:
        vertex = ready.pop()
        visited += 1
        for child in children[vertex]:
            degree[child] -= 1
            if degree[child] == 0:
                ready.append(child)
    if visited != len(vertices):
        raise ValueError("cycle in version dependencies")
    pointers = {}
    for entry in graph["history"]:
        for key, version in entry.get("record_versions", {}).items():
            stored = versions.get(key, {}).get(str(version))
            if stored is None or stored["revision"] != entry["revision"]:
                raise ValueError("revision references an invalid record version")
            if version != pointers.get(key, 0) + 1:
                raise ValueError("revision skipped a record version")
            pointers[key] = version
    current = records(graph)
    if set(pointers) != set(current) or set(versions) != set(current):
        raise ValueError("current records differ from version history")
    for key, item in current.items():
        version = pointers[key]
        if len(versions[key]) != version or versions[key][str(version)]["record"] != item:
            raise ValueError(f"current record differs from immutable version: {key}")
        if live(item) and key not in graph["reports"]:
            refs = item.get("dependency_refs", [])
            if {ref["id"] for ref in refs} != dependencies(item, graph):
                raise ValueError(f"live record has incomplete version dependencies: {key}")
            if any(ref["version"] != current[ref["id"]]["version"] for ref in refs):
                raise ValueError(f"live record depends on a superseded version: {key}")
    if graph["history"][-1].get("metadata") != {key: graph[key] for key in METADATA}:
        raise ValueError("current metadata differs from immutable history")


def at_revision(graph, revision):
    if revision == graph["revision"]:
        return copy.deepcopy(graph)
    indices = [i for i, entry in enumerate(graph["history"]) if entry["revision"] == revision]
    if not indices:
        raise ValueError("unknown historical revision")
    history = copy.deepcopy(graph["history"][: indices[0] + 1])
    result = {
        "schema_version": graph["schema_version"],
        "id": graph["id"],
        "revision": revision,
        "updated_at": history[-1]["at"],
        "history": history,
        "versions": {},
        **copy.deepcopy(history[-1]["metadata"]),
        **{name: {} for name in COLLECTIONS},
    }
    for commit in history:
        for key, version in commit["record_versions"].items():
            entry = copy.deepcopy(graph["versions"][key][str(version)])
            result["versions"].setdefault(key, {})[str(version)] = entry
            result[entry["collection"]][key] = copy.deepcopy(entry["record"])
    return result


def pinned_record(graph, ref):
    return graph["versions"][ref["id"]][str(ref["version"])]["record"]


def provenance(graph, key):
    pending = [(key, records(graph)[key]["version"])]
    seen, leaves = set(), []
    while pending:
        identity = pending.pop()
        if identity in seen:
            continue
        seen.add(identity)
        entry = graph["versions"][identity[0]][str(identity[1])]
        item = entry["record"]
        if entry["collection"] in {"evidence", "assumptions"}:
            leaves.append({"collection": entry["collection"], "id": identity[0], "version": identity[1]})
        pending.extend((ref["id"], ref["version"]) for ref in item.get("dependency_refs", []))
    return sorted(leaves, key=lambda ref: (ref["id"], ref["version"]))
