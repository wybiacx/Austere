"""Small evidence-backed study shared by domain, runtime, and UI tests."""

import importlib.util
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2] / "austere/core/skills/builtin/research-graph"
SCRIPT = SKILL_ROOT / "scripts/research.py"
_spec = importlib.util.spec_from_file_location("research_graph", SKILL_ROOT / "scripts/research_graph/__init__.py")
_module = importlib.util.module_from_spec(_spec)
sys.modules["research_graph"] = _module
_spec.loader.exec_module(_module)

from research_graph.model import ResearchGraph, apply_mutation, graph_catalog, prepare_update  # noqa: E402,F401
from research_graph.projection import read_graph, semantic_view  # noqa: E402,F401
from research_graph.render import markdown_report, render_graph  # noqa: E402,F401
from research_graph.store import GraphStore, atomic_write  # noqa: E402,F401


def study_changes():
    return {
        "metadata": {
            "title": "交付延期调查",
            "question": "交付为什么延期？",
            "scope": "示例公司与供应商",
            "depth": "标准研判",
            "as_of": "2026-09-18",
            "main_claim_ids": ["C1", "C2"],
        },
        "sources": [
            {
                "id": f"S{i}",
                "title": f"原始记录 {i}",
                "locator": f"https://example.test/record/{i}",
                "origin_group": "report-a" if i < 3 else "report-b",
            }
            for i in range(1, 4)
        ],
        "evidence": [
            {
                "id": f"E{i}",
                "source_id": f"S{i}",
                "excerpt": text,
                "locator": "第 1 段",
                "collected_at": "2026-09-18T10:00:00+08:00",
            }
            for i, text in enumerate(("供应商宣布停产。", "公司披露库存不足。", "公司调整交付计划。"), 1)
        ],
        "nodes": [
            {
                "id": "N1",
                "kind": "event",
                "label": "供应商停产",
                "status": "supported",
                "evidence_ids": ["E1"],
                "time_start": "2026-09-01",
            },
            {"id": "N2", "kind": "event", "label": "库存不足", "status": "supported", "evidence_ids": ["E2"]},
            {
                "id": "N3",
                "kind": "event",
                "label": "交付延期",
                "status": "supported",
                "evidence_ids": ["E3"],
                "time_start": "2026-09-15",
            },
            {"id": "C1", "kind": "claim", "label": "供应中断可能促成交付延期", "status": "supported"},
            {"id": "C2", "kind": "claim", "label": "需要评估替代供应", "status": "supported"},
        ],
        "relations": [
            {"id": "R1", "kind": "precedes", "from_id": "N1", "to_id": "N3", "basis": "公布日期先后"},
            {"id": "R2", "kind": "causes", "from_id": "N1", "to_id": "N2", "basis": "供应依赖仍待验证"},
            {"id": "R3", "kind": "contributes_to", "from_id": "N2", "to_id": "N3", "basis": "需核对生产记录"},
            {
                "id": "R4",
                "kind": "supports",
                "from_id": "C1",
                "to_id": "C2",
                "basis": "风险降低方向",
                "status": "supported",
            },
        ],
        "inferences": [
            {
                "id": "I1",
                "premise_ids": ["N1", "N2"],
                "conclusion_id": "C1",
                "basis": "停产和库存不足共同支持供应中断假说，并不证明唯一原因",
                "status": "supported",
            }
        ],
        "questions": [
            {
                "id": "Q1",
                "question": "是否存在替代供应商？",
                "affected_ids": ["R2", "C1"],
                "next_step": "查找采购与替代供应记录",
            }
        ],
    }


def seeded_study():
    state = {}
    mutation = prepare_update(state, changes=study_changes(), reason="初始调查")
    apply_mutation(state, mutation)
    return state, mutation["graph_id"]
