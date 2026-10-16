from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest

from tests.helpers.research import SCRIPT, SKILL_ROOT, GraphStore, atomic_write, graph_catalog, seeded_study


def run(root, *args, data=None, ok=True, script=SCRIPT):
    result = subprocess.run(
        [sys.executable, "-I", str(script), "--root", str(root), *args],
        input=json.dumps(data) if data is not None else None,
        text=True,
        capture_output=True,
    )
    assert (result.returncode == 0) == ok, result.stdout + result.stderr
    return json.loads(result.stdout if ok else result.stderr)


def imported(root):
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    run(root, "import", "--input", "-", data=graph)
    return graph


def test_standalone_copy_create_help_and_no_runtime_dependency(tmp_path):
    copied = tmp_path / "skill"
    shutil.copytree(SKILL_ROOT, copied, ignore=shutil.ignore_patterns("__pycache__"))
    script = copied / "scripts/research.py"
    help_result = subprocess.run(
        [sys.executable, "-I", "-S", str(script), "node", "patch", "--help"], text=True, capture_output=True
    )
    assert help_result.returncode == 0 and "unset" in help_result.stdout
    result = run(
        tmp_path / "data",
        "graph",
        "create",
        "--input",
        "-",
        data={"title": "Study", "question": "Why?", "scope": "sample", "depth": "standard"},
        script=script,
    )
    assert (tmp_path / "data" / (result["graph_id"] + ".json")).exists()
    assert not any("austere.core" in p.read_text(encoding="utf-8") for p in (copied / "scripts").rglob("*.py"))


def test_patch_preserves_fields_and_empty_edit_is_not_a_revision(tmp_path):
    graph = imported(tmp_path)
    key, revision = graph["id"], graph["revision"]
    result = run(
        tmp_path,
        "node",
        "patch",
        key,
        "N1",
        "--expected-revision",
        revision,
        "--reason",
        "rename",
        "--input",
        "-",
        data={"set": {"label": "Renamed"}},
    )
    node = run(tmp_path, "node", "get", key, "N1")["record"]
    assert node["label"] == "Renamed"
    assert node["evidence_ids"] == ["E1"] and node["time_start"] == "2026-09-01"
    assert "C1" in result["needs_review_ids"]
    no_op = run(
        tmp_path,
        "batch",
        key,
        "--expected-revision",
        result["revision"],
        "--reason",
        "no change",
        "--input",
        "-",
        data=[],
    )
    assert no_op["no_change"] and no_op["revision"] == result["revision"]
    before = (tmp_path / (key + ".json")).read_bytes()
    error = run(
        tmp_path,
        "node",
        "patch",
        key,
        "N1",
        "--expected-revision",
        revision,
        "--reason",
        "stale",
        "--input",
        "-",
        data={"set": {"label": "stale"}},
        ok=False,
    )
    assert error["error"]["code"] == "revision_conflict"
    assert (tmp_path / (key + ".json")).read_bytes() == before


def test_canonical_reads_and_focused_queries(tmp_path):
    graph = imported(tmp_path)
    key = graph["id"]
    inference = run(tmp_path, "inference", "get", key, "I1")["record"]
    assert inference == graph["inferences"]["I1"]
    evidence = run(tmp_path, "query", "evidence", key, "--for", "N1")
    assert [e["id"] for e in evidence["items"]] == ["E1"]
    assert [s["id"] for s in evidence["sources"]] == ["S1"]
    transitive = run(tmp_path, "query", "evidence", key, "--for", "C1", "--transitive")
    assert {e["id"] for e in transitive["items"]} == {"E1", "E2"}
    chain = run(tmp_path, "query", "chain", key, "--focus", "I1", "--limit", "1")
    assert chain["items"][0]["record"]["premise_ids"] == ["N1", "N2"]
    assert {n["id"] for n in chain["nodes"]} == {"N1", "N2", "C1"}


@pytest.mark.parametrize("kind", ["supports", "refutes", "inference"])
def test_transitive_evidence_stops_at_retired_arguments(tmp_path, kind):
    graph = imported(tmp_path)
    key = graph["id"]
    collection = "inferences" if kind == "inference" else "relations"
    group = "inference" if kind == "inference" else "relation"
    argument = {"id": "A1", "basis": "Provisional argument", "evidence_ids": ["E2"]}
    if kind == "inference":
        argument.update(premise_ids=["N1", "N3"], conclusion_id="C3")
    else:
        argument.update(kind=kind, from_id="N3", to_id="C3")
    updated = GraphStore(tmp_path).update(
        key,
        graph["revision"],
        [
            {"op": "add", "collection": "nodes", "record": {"id": "C3", "kind": "claim", "label": "Provisional"}},
            {"op": "add", "collection": collection, "record": argument},
        ],
        "Add provisional argument",
    )
    before = run(tmp_path, "query", "evidence", key, "--for", "C3", "--transitive")
    assert {item["id"] for item in before["items"]} == ({"E1", "E2", "E3"} if kind == "inference" else {"E2", "E3"})
    run(tmp_path, group, "retire", key, "A1", "--expected-revision", updated["revision"], "--reason", "Withdraw path")
    for target in ("C3", "A1"):
        after = run(tmp_path, "query", "evidence", key, "--for", target, "--transitive")
        assert after["items"] == after["sources"] == []
        assert after["total"] == 0
    # Historical inspection remains available when explicitly reading the withdrawn object.
    assert run(tmp_path, group, "get", key, "A1")["record"]["retired"]
    direct = run(tmp_path, "query", "evidence", key, "--for", "A1")
    assert [item["id"] for item in direct["items"]] == ["E2"]


def test_transitive_evidence_preserves_alternative_paths_and_stops_at_retired_nodes(tmp_path):
    graph = imported(tmp_path)
    key = graph["id"]
    store = GraphStore(tmp_path)
    changed = store.update(
        key,
        graph["revision"],
        [
            {"op": "retire", "collection": "relations", "id": "R4"},
            {
                "op": "add",
                "collection": "relations",
                "record": {
                    "id": "R5",
                    "kind": "refutes",
                    "from_id": "C1",
                    "to_id": "C2",
                    "basis": "Alternative argument",
                },
            },
        ],
        "Keep a separate live argument",
    )
    result = run(tmp_path, "query", "evidence", key, "--for", "C2", "--transitive")
    assert {item["id"] for item in result["items"]} == {"E1", "E2"}
    store.update(key, changed["revision"], [{"op": "retire", "collection": "nodes", "id": "C1"}], "Withdraw premise")
    assert run(tmp_path, "query", "evidence", key, "--for", "C2", "--transitive")["items"] == []


def test_batches_allow_forward_refs_and_are_atomic(tmp_path):
    graph = imported(tmp_path)
    key = graph["id"]
    operations = [
        {
            "op": "add",
            "collection": "nodes",
            "record": {"id": "C3", "kind": "claim", "label": "New", "status": "supported", "evidence_ids": ["E4"]},
        },
        {
            "op": "add",
            "collection": "evidence",
            "record": {
                "id": "E4",
                "source_id": "S1",
                "excerpt": "Additional fact",
                "locator": "p2",
                "collected_at": "2026-09-18",
            },
        },
    ]
    result = run(
        tmp_path,
        "batch",
        key,
        "--expected-revision",
        graph["revision"],
        "--reason",
        "new evidence",
        "--input",
        "-",
        data=operations,
    )
    before = (tmp_path / (key + ".json")).read_bytes()
    operations[0]["record"]["id"] = "C5"
    operations[1]["record"]["id"] = "E5"
    operations[1]["record"]["source_id"] = "missing"
    run(
        tmp_path,
        "batch",
        key,
        "--expected-revision",
        result["revision"],
        "--reason",
        "invalid",
        "--input",
        "-",
        data=operations,
        ok=False,
    )
    assert (tmp_path / (key + ".json")).read_bytes() == before


@pytest.mark.parametrize("format", ["json", "markdown", "mermaid", "html"])
def test_render_explicit_file_and_reject_overwrite(tmp_path, format):
    root = tmp_path / "graphs"
    graph = imported(root)
    target = tmp_path / ("report." + format)
    run(root, "render", graph["id"], "--format", format, "--output", str(target))
    assert target.is_file()
    error = run(root, "render", graph["id"], "--format", format, "--output", str(target), ok=False)
    assert error["error"]["code"] == "already_exists"
    run(root, "render", graph["id"], "--format", format, "--output", str(target), "--overwrite")


def test_invalid_render_combinations_and_import_preserves_history(tmp_path):
    graph = imported(tmp_path / "graphs")
    assert GraphStore(tmp_path / "graphs").load(graph["id"]) == graph
    run(tmp_path / "graphs", "import", "--input", "-", data=graph, ok=False)
    run(
        tmp_path / "graphs",
        "render",
        graph["id"],
        "--format",
        "json",
        "--view",
        "reasoning",
        "--output",
        str(tmp_path / "report.json"),
        ok=False,
    )
    run(
        tmp_path / "graphs",
        "render",
        graph["id"],
        "--view",
        "changes",
        "--output",
        str(tmp_path / "report.html"),
        ok=False,
    )


def test_atomic_write_failure_and_process_lock(tmp_path, monkeypatch):
    import os

    target = tmp_path / "file.json"
    target.write_text("original")

    def fail(*args):
        raise OSError("commit failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="commit failed"):
        atomic_write(target, "changed", overwrite=True)
    assert target.read_text() == "original"
    store = GraphStore(tmp_path / "graphs")
    with store.locked():
        result = run(
            store.root,
            "graph",
            "create",
            "--input",
            "-",
            data={"title": "Study", "question": "Why", "scope": "test", "depth": "standard"},
            ok=False,
        )
        assert result["error"]["code"] == "busy"
    assert not list(store.root.glob("*.json"))


def test_concurrent_edits_do_not_lose_updates(tmp_path):
    graph = imported(tmp_path)
    command = [
        sys.executable,
        "-I",
        str(SCRIPT),
        "--root",
        str(tmp_path),
        "node",
        "patch",
        graph["id"],
        "N1",
        "--expected-revision",
        graph["revision"],
        "--reason",
        "concurrent",
        "--input",
        "-",
    ]
    processes = [
        subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(2)
    ]
    for index, process in enumerate(processes):
        process.stdin.write(json.dumps({"set": {"label": f"writer {index}"}}))
        process.stdin.close()
        process.stdin = None
    results = [process.communicate(timeout=20) for process in processes]
    assert sorted(process.returncode for process in processes) == [0, 1]
    failure = next(
        json.loads(stderr) for process, (_, stderr) in zip(processes, results, strict=True) if process.returncode
    )
    assert failure["error"]["code"] in {"busy", "revision_conflict"}
    current = GraphStore(tmp_path).load(graph["id"])
    assert len(current["history"]) == len(graph["history"]) + 1
    assert current["nodes"]["N1"]["evidence_ids"] == ["E1"]


def test_interruption_before_replace_preserves_original(tmp_path, monkeypatch):
    import os

    target = tmp_path / "graph.json"
    target.write_text("original")

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        atomic_write(target, "new", overwrite=True)
    assert target.read_text() == "original"
    assert not list(tmp_path.glob(".research-*"))


def test_gap_pages_and_immutable_record_fields(tmp_path):
    result = run(
        tmp_path,
        "graph",
        "create",
        "--input",
        "-",
        data={"title": "test", "question": "why", "scope": "test", "depth": "standard"},
    )
    key = result["graph_id"]
    operations = [
        {
            "op": "add",
            "collection": "nodes",
            "record": {"id": f"C{i:02d}", "kind": "claim", "label": str(i), "status": "disputed"},
        }
        for i in range(25)
    ]
    result = run(
        tmp_path,
        "batch",
        key,
        "--expected-revision",
        result["revision"],
        "--reason",
        "hypotheses",
        "--input",
        "-",
        data=operations,
    )
    first = run(tmp_path, "query", "gaps", key)
    second = run(tmp_path, "query", "gaps", key, "--offset", "20")
    assert (len(first["items"]), len(second["items"])) == (20, 5)
    assert first["total"] == second["total"] == 25 and second["next_offset"] is None
    for field in ("id", "kind", "needs_review"):
        error = run(
            tmp_path,
            "node",
            "patch",
            key,
            "C00",
            "--expected-revision",
            result["revision"],
            "--reason",
            "bad",
            "--input",
            "-",
            data={"set": {field: "changed"}},
            ok=False,
        )
        assert error["error"]["code"] == "invalid_operation"
