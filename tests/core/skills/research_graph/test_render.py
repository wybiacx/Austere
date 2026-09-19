from __future__ import annotations

import json
import re

import pytest

from tests.helpers.research import (
    apply_mutation,
    graph_catalog,
    markdown_report,
    prepare_update,
    read_graph,
    render_graph,
    seeded_study,
    semantic_view,
)


def test_views_preserve_relation_semantics_and_joint_premises():
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    timeline = semantic_view(graph, "timeline")
    assert {edge["kind"] for edge in timeline["links"]} == {"precedes"}
    causal = semantic_view(graph, "causal")
    assert {edge["kind"] for edge in causal["links"]} == {"causes", "contributes_to"}
    assert {node["id"] for node in causal["nodes"]} == {"N1", "N2", "N3"}
    reasoning = semantic_view(graph, "reasoning")
    assert any(n["id"] == "I1" and n["kind"] == "inference" for n in reasoning["nodes"])
    assert len([edge for edge in reasoning["links"] if edge["kind"] == "premise"]) == 2
    assert not any(edge["from_id"] == "N1" and edge["to_id"] == "C1" for edge in reasoning["links"])
    page = read_graph(state, key, view="evidence", limit=1, offset=1)
    assert len(page["evidence"]) == 1
    assert page["totals"]["evidence"] == 3


def test_html_embeds_inert_json_and_self_contained_assets():
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    attack = '</script><img src="https://evil.test/x" onerror="alert(1)">'
    graph["nodes"]["N1"]["label"] = attack
    graph["sources"]["S1"]["locator"] = "javascript:alert(1)"
    document = render_graph(graph, "html")
    assert attack not in document
    payload = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', document, re.S)[1])
    assert payload["graph"]["nodes"]["N1"]["label"] == attack
    assert "connect-src 'none'" in document
    assert "innerHTML" not in document
    assert "script src=" not in document
    assert all(payload["views"][name] == semantic_view(graph, name) for name in ("timeline", "causal", "reasoning"))


@pytest.mark.parametrize("retire_ids,focus", [(["N1", "N3"], None), (["N1"], "C1"), (["N1", "N2"], "I1")])
def test_joint_inference_keeps_withdrawn_necessary_premises_in_all_exports(retire_ids, focus):
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    graph = prepare_update(
        state,
        graph_id=key,
        expected_revision=graph["revision"],
        changes={"retire_ids": retire_ids},
        reason="Withdraw premise",
    )["after"]
    projection = semantic_view(graph, "reasoning", focus)
    nodes = {node["id"]: node for node in projection["nodes"]}
    assert {"N1", "N2", "I1", "C1"} <= nodes.keys()
    assert nodes["N1"]["retired"] and nodes["I1"]["needs_review"]
    assert "已撤回" in nodes["I1"]["label"]
    assert {link["from_id"] for link in projection["links"] if link["kind"] == "premise"} == {"N1", "N2"}
    if "N3" in retire_ids:
        assert "N3" not in nodes  # Unrelated withdrawn nodes are still omitted.

    markdown = render_graph(graph, "markdown", view="reasoning", focus_id=focus)
    assert any(line.startswith("- [N1]") and "已撤回" in line for line in markdown.splitlines())
    assert "N1 → 共同前提" in markdown and "N2 → 共同前提" in markdown
    mermaid = render_graph(graph, "mermaid", view="reasoning", focus_id=focus)
    assert any("N1:" in line and "已撤回" in line for line in mermaid.splitlines())
    assert sum("共同前提" in line and "-->|" in line for line in mermaid.splitlines()) == 2
    html = render_graph(graph, "html", view="reasoning", focus_id=focus)
    payload = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)[1])
    exported = payload["views"]["reasoning"]
    assert next(n for n in exported["nodes"] if n["id"] == "N1")["retired"]
    assert {link["from_id"] for link in exported["links"] if link["kind"] == "premise"} == {"N1", "N2"}


def test_retired_inference_does_not_restore_its_withdrawn_premises_to_the_view():
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    graph = prepare_update(
        state,
        graph_id=key,
        expected_revision=graph["revision"],
        changes={"retire_ids": ["N1", "I1"]},
        reason="Withdraw whole argument",
    )["after"]
    nodes = {node["id"] for node in semantic_view(graph, "reasoning")["nodes"]}
    assert not nodes & {"N1", "I1"}


@pytest.mark.parametrize("view", ["summary", "timeline"])
def test_disputes_paginate_across_record_types_and_keep_full_export(view):
    state, key = seeded_study()
    graph = graph_catalog(state)[key]
    mutation = prepare_update(
        state,
        graph_id=key,
        expected_revision=graph["revision"],
        changes={
            "nodes": [
                {"id": f"D{i:02d}", "kind": "claim", "label": f"Disputed claim {i}", "status": "disputed"}
                for i in range(23)
            ],
            "relations": [
                {
                    "id": "R6",
                    "kind": "refutes",
                    "from_id": "N1",
                    "to_id": "D00",
                    "basis": "Disputed",
                    "status": "disputed",
                }
            ],
            "inferences": [
                {
                    "id": "I2",
                    "premise_ids": ["N1", "N2"],
                    "conclusion_id": "D01",
                    "basis": "Disputed",
                    "status": "disputed",
                }
            ],
        },
        reason="Add contested explanations",
    )
    apply_mutation(state, mutation)
    graph = graph_catalog(state)[key]
    expected = [*(f"D{i:02d}" for i in range(23)), "I2", "R6"]

    def dispute_ids(report):
        section = report.split("## 争议与缺口\n", 1)[1]
        return [key for key in re.findall(r"^- \[([A-Za-z0-9_.-]+)\]", section, re.M) if key in expected]

    for offset in (0, 20, 40):
        report = markdown_report(graph, view, offset=offset, limit=20)
        assert dispute_ids(report) == expected[offset : offset + 20]
        assert "'disputes': 25" in report
        page = read_graph(state, key, view=view, offset=offset, limit=20)
        assert [item["id"] for item in page["disputes"]] == expected[offset : offset + 20]
        assert page["totals"]["disputes"] == 25
    assert dispute_ids(render_graph(graph, "markdown", view=view)) == expected


def test_common_causal_view_does_not_merge_scoped_alternatives():
    from tests.helpers.research_v2 import factory_changes

    changes = factory_changes()
    changes["nodes"].extend(
        [
            {"id": "rain", "kind": "event", "label": "Rain"},
            {"id": "power", "kind": "event", "label": "Power interruption"},
        ]
    )
    changes["branches"].append(
        {"id": "other", "label": "Other reading", "specification_id": "spec", "acceptance_ids": []}
    )
    changes["relations"] = [
        {
            "id": "rain_path",
            "kind": "causes",
            "from_id": "rain",
            "to_id": "event",
            "basis": "Candidate rain path",
            "branch_id": "branch",
        },
        {
            "id": "power_path",
            "kind": "causes",
            "from_id": "power",
            "to_id": "event",
            "basis": "Candidate power path",
            "branch_id": "other",
        },
    ]
    graph = prepare_update({}, changes=changes, reason="Separate explanations")["after"]
    assert not semantic_view(graph, "causal")["links"]
    assert [link["id"] for link in semantic_view(graph, "causal", branch_id="branch")["links"]] == ["rain_path"]
    assert [link["id"] for link in semantic_view(graph, "causal", branch_id="other")["links"]] == ["power_path"]
