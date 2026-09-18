from __future__ import annotations

import html
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from research_graph.projection import RELATION_LABELS, STATUS_LABELS, semantic_view

FORMATS = {
    "json": ("json", "application/json"),
    "markdown": ("md", "text/markdown"),
    "mermaid": ("mmd", "text/plain"),
    "html": ("html", "text/html"),
}


def _plain(value: object) -> str:
    # Treat source text as data, including terminal controls and Markdown links.
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(value)).replace("\n", " ")


def _md(value: object) -> str:
    return re.sub(r"([\\`*_{}\[\]()<>#!|])", r"\\\1", _plain(value))


def _status(record: dict) -> str:
    parts = [STATUS_LABELS.get(record.get("status", "unverified"), record.get("status", ""))]
    if record.get("needs_review"):
        parts.append("需要复核")
    if record.get("retired"):
        parts.append("已撤回")
    return " / ".join(parts)


def markdown_report(
    graph: dict, view: str = "summary", focus_id: str | None = None, *, offset: int = 0, limit: int | None = None
) -> str:
    data = semantic_view(graph, view, focus_id)
    totals = {key: len(data[key]) for key in ("nodes", "links", "evidence", "disputes", "questions", "changes")}
    if limit is not None:
        for key in totals:
            data[key] = data[key][offset : offset + limit]
    lines = [
        f"# {_md(graph['title'])}",
        "",
        f"问题：{_md(graph['question'])}",
        f"范围：{_md(graph['scope'])}；深度：{_md(graph['depth'])}；资料截止：{_md(graph['as_of'] or '未知')}",
        f"图：{graph['id']}；版本：{graph['revision']}；只读快照。",
        "",
        "## 主要判断",
        "",
    ]
    for key in data["main_claim_ids"]:
        node = graph["nodes"][key]
        lines.append(f"- [{key}] {_md(node['label'])}【{_status(node)}】")
    lines.extend(["", "## 链条与节点", ""])
    for node in data["nodes"]:
        lines.append(
            f"- [{node['id']}] {_md(node.get('label', node.get('basis', '')))}【{_status(node)}】"
            f" 时间：{_md(node.get('time_start') or '未知')}；证据：{', '.join(node.get('evidence_ids', [])) or '待补'}"
        )
    for link in data["links"]:
        lines.append(
            f"- [{link['id']}] {link['from_id']} → {link['label']} → {link['to_id']}"
            f"【{_status(link)}】；依据：{_md(link['basis'])}；"
            f"证据：{', '.join(link.get('evidence_ids', [])) or '见前提'}"
        )
    if data["focus"]:
        lines.extend(["", "## 对象明细", "", "```json", json.dumps(data["focus"], ensure_ascii=False, indent=2), "```"])
    lines.extend(["", "## 证据与出处", ""])
    for evidence in data["evidence"]:
        source = graph["sources"][evidence["source_id"]]
        lines.extend(
            [
                f"- [{evidence['id']}] {_md(evidence['excerpt'])}" + ("【已撤回】" if evidence.get("retired") else ""),
                f"  出处：[{source['id']}] {_md(source['title'])} — {_md(source['locator'])}",
                f"  定位：{_md(evidence['locator'])}；采集：{_md(evidence['collected_at'])}",
            ]
        )
    lines.extend(["", "## 争议与缺口", "", "### 争议与待复核", ""])
    for record in data["disputes"]:
        lines.append(f"- [{record['id']}] {_status(record)}：{_md(record.get('label', record.get('basis', '')))}")
    lines.extend(["", "### 未决问题", ""])
    for question in data["questions"]:
        lines.append(
            f"- [{question['id']}] {_md(question['question'])}【{_md(question.get('status', 'open'))}】"
            f" 下一步：{_md(question['next_step'])}"
        )
    if view == "changes":
        lines.extend(["", "## 修订记录", ""])
        lines.extend(f"- {entry['revision']} {_md(entry['reason'])} ({entry['at']})" for entry in data["changes"])
    if limit is not None:
        lines.append(f"\n分页起点：{offset}；每节最多 {limit} 项；各节总数：{totals}。下一页起点：{offset + limit}。")
    return "\n".join(lines) + "\n"


def render_graph(graph: dict, format: str, *, view: str = "summary", focus_id: str | None = None) -> str:
    if format not in FORMATS:
        raise ValueError(f"unsupported format; choose {tuple(FORMATS)}")
    projection = semantic_view(graph, view, focus_id)
    if format == "json":
        return json.dumps(graph, ensure_ascii=False, indent=2) + "\n"
    if format == "markdown":
        return markdown_report(graph, view, focus_id)
    if format == "mermaid":
        nodes = projection["nodes"]
        ids = {node["id"]: f"n{index}" for index, node in enumerate(nodes)}
        lines = ["flowchart TD"]
        for node in nodes:
            label = html.escape(_plain(node.get("label", "共同前提")), quote=True).replace("`", "&#96;")
            lines.append(f'  {ids[node["id"]]}["{node["id"]}: {label} / {_status(node)}"]')
        for link in projection["links"]:
            lines.append(f'  {ids[link["from_id"]]} -->|"{link["label"]} / {_status(link)}"| {ids[link["to_id"]]}')
        return "\n".join(lines) + "\n"
    root = Path(__file__).resolve().parent / "viewer"
    payload = {
        "graph": graph,
        "generated_at": datetime.now(UTC).isoformat(),
        "views": {key: semantic_view(graph, key) for key in ("timeline", "causal", "reasoning")},
        "status_labels": STATUS_LABELS,
        "relation_labels": RELATION_LABELS,
        "initial_view": view if view in ("timeline", "causal", "reasoning") else "reasoning",
        "initial_focus": focus_id,
    }
    encoded = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028")
    return (
        (root / "index.html")
        .read_text(encoding="utf-8")
        .replace("/*STYLE*/", (root / "style.css").read_text(encoding="utf-8"))
        .replace("/*SCRIPT*/", (root / "app.js").read_text(encoding="utf-8"))
        .replace("/*DATA*/", encoded)
    )
