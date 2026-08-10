from __future__ import annotations

from pathlib import Path

import pytest

from austere.core.persistence.plan_file import (
    PLAN_URI_PREFIX,
    PlanFileStore,
    normalize_plan_file_name,
    plan_uri,
)


def test_write_then_read_round_trip(tmp_path):
    store = PlanFileStore(tmp_path / "runs")

    assert store.read_text("run_1", "plan-fix-auth.md") is None
    written = store.write_text("run_1", "plan-fix-auth.md", "# Plan\n1. Do it\n")

    assert written == tmp_path / "runs" / "run_1" / "plan" / "plan-fix-auth.md"
    assert store.read_text("run_1", "plan-fix-auth.md") == "# Plan\n1. Do it\n"
    assert store.plan_path("run_1", "plan-fix-auth.md") == written


def test_write_is_atomic_and_leaves_no_temp_residue(tmp_path):
    store = PlanFileStore(tmp_path / "runs")
    store.write_text("run_1", "plan-1.md", "v1")
    store.write_text("run_1", "plan-1.md", "v2")

    plan_dir = store.plan_dir("run_1")
    # temp file + os.replace: only the final .md remains after each write.
    assert [path.name for path in sorted(plan_dir.iterdir())] == ["plan-1.md"]
    assert store.read_text("run_1", "plan-1.md") == "v2"


def test_multiple_named_plans_coexist(tmp_path):
    store = PlanFileStore(tmp_path / "runs")
    store.write_text("run_1", "plan-refactor.md", "refactor")
    store.write_text("run_1", "plan-bug-fix.md", "bug fix")
    store.write_text("run_1", "plan-refactor.md", "refactor v2")

    assert store.read_text("run_1", "plan-bug-fix.md") == "bug fix"
    assert store.read_text("run_1", "plan-refactor.md") == "refactor v2"
    assert store.list_names("run_1") == ["plan-bug-fix.md", "plan-refactor.md"]
    assert store.list_names("run_2") == []


def test_normalize_plan_file_name_appends_md_and_validates():
    assert normalize_plan_file_name("plan-fix-auth") == "plan-fix-auth.md"
    assert normalize_plan_file_name(" plan-1.md ") == "plan-1.md"
    assert plan_uri("plan-fix-auth") == f"{PLAN_URI_PREFIX}plan-fix-auth.md"

    for bad in (
        "",
        "   ",
        ".md",
        ".",
        "..",
        "..md",
        "a/b.md",
        "a\\b.md",
        "a\x00b.md",
        "plan fix.md",
        "计划.md",
        "x" * 65,
    ):
        with pytest.raises(ValueError):
            normalize_plan_file_name(bad)


@pytest.mark.parametrize("run_id", ["", "a/b", "a\\b", "run\x00id"])
def test_invalid_run_ids_are_rejected(tmp_path, run_id):
    store = PlanFileStore(tmp_path / "runs")
    with pytest.raises(ValueError):
        store.plan_dir(run_id)
    with pytest.raises(ValueError):
        store.read_text(run_id, "plan-1.md")


def test_display_uri_maps_only_plan_dir_children(tmp_path):
    store = PlanFileStore(tmp_path / "runs")
    written = store.write_text("run_1", "plan-bug-fix.md", "plan")

    assert store.display_uri_for_path("run_1", written) == f"{PLAN_URI_PREFIX}plan-bug-fix.md"
    assert store.display_uri_for_path("run_1", tmp_path / "elsewhere.md") is None
    # Not a direct child of the plan dir -> no mapping.
    assert store.display_uri_for_path("run_1", written.parent.parent / "other.md") is None


def test_memory_root_is_lazy_and_reads_do_not_materialize(tmp_path):
    store = PlanFileStore(None)

    # A read before any write must not create the fallback temp root.
    assert store.read_text("run_1", "plan-1.md") is None
    assert store.list_names("run_1") == []
    assert store.display_uri_for_path("run_1", tmp_path / "x.md") is None
    assert store._fallback_root is None

    written = store.write_text("run_1", "plan-1.md", "ephemeral plan")
    assert Path(written).read_text(encoding="utf-8") == "ephemeral plan"
    assert store.read_text("run_1", "plan-1.md") == "ephemeral plan"
    # The fallback root is cached: the same run keeps resolving to one place.
    assert store.plan_path("run_1", "plan-1.md") == written
    assert store.display_uri_for_path("run_1", written) == f"{PLAN_URI_PREFIX}plan-1.md"
