from __future__ import annotations

from austere.core.resources.memory import DEFAULT_PROJECT_MEMORY_INDEX
from scripts.clean_memory_skeletons import _candidate_dirs


def test_clean_memory_skeletons_only_matches_top_level_default_index(tmp_path):
    root = tmp_path / "memory"
    projects = root / "projects"
    valid = projects / "valid"
    nested = projects / "nested"
    real_memory = projects / "real"
    valid.mkdir(parents=True)
    (nested / "subdir").mkdir(parents=True)
    real_memory.mkdir()
    (valid / "index.md").write_text(DEFAULT_PROJECT_MEMORY_INDEX, encoding="utf-8")
    (nested / "subdir" / "index.md").write_text(DEFAULT_PROJECT_MEMORY_INDEX, encoding="utf-8")
    (real_memory / "index.md").write_text(DEFAULT_PROJECT_MEMORY_INDEX, encoding="utf-8")
    (real_memory / "facts.md").write_text("important\n", encoding="utf-8")

    assert _candidate_dirs(root) == [valid]
