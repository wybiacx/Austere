from __future__ import annotations

from austere.tui.prompt import (
    create_input_history,
)

# ── persistent input history hardening ───────────────────────────────────────
# NOTE: `create_input_history` is imported at module load, so the autouse
# conftest fixture that monkeypatches the module attribute does not affect it.


def test_create_input_history_keeps_file_private_and_ignores_leading_space(tmp_path):
    import os

    target = tmp_path / "history"
    history = create_input_history(target)
    if os.name != "nt":
        assert (target.stat().st_mode & 0o777) == 0o600

    history.append_string("hello world")
    history.append_string(" secret token")  # ignorespace convention: not recorded
    text = target.read_text()
    assert "hello world" in text
    assert "secret token" not in text


def test_create_input_history_trims_retention_to_newest_entries(tmp_path):
    target = tmp_path / "history"
    seed = create_input_history(target)
    for index in range(30):
        seed.append_string(f"entry {index}")

    create_input_history(target, max_entries=10)

    text = target.read_text()
    assert "entry 29" in text
    assert "entry 20" in text
    assert "entry 19\n" not in text


def test_create_input_history_falls_back_to_memory_when_dir_unusable(tmp_path):
    from prompt_toolkit.history import InMemoryHistory

    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    history = create_input_history(blocker / "sub" / "history")
    assert isinstance(history, InMemoryHistory)
