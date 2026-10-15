from __future__ import annotations

import sys

import pytest

from austere.app import cli
from austere.app.settings_file import load_settings
from tests.helpers.settings_file import _write


@pytest.mark.parametrize("configured", [False, True])
def test_list_prompts_exits_without_runtime_or_credentials(monkeypatch, tmp_path, capsys, configured, restore_logging):
    data = {"prompts": {"active": "intelligence", "presets": {"security": str(tmp_path / "missing.md")}}}
    settings = load_settings(_write(tmp_path, data)) if configured else None
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["austere", "--list-prompts"])

    def unexpected(*args, **kwargs):
        pytest.fail("listing must not load environment, credentials, TUI, or runtime")

    for name in ("_load_env_file", "resolve_model_setup", "TerminalAdapter", "assemble_runtime", "_run", "_run_store"):
        monkeypatch.setattr(cli, name, unexpected)
    before = set(tmp_path.rglob("*"))
    assert cli.main() is None
    assert set(tmp_path.rglob("*")) == before
    output = capsys.readouterr()
    assert output.err == ""
    lines = output.out.splitlines()
    assert lines[0] == "NAME\tSOURCE\tDEFAULT\tOVERRIDES\tLOCATION\tDESCRIPTION"
    rows = {parts[0]: parts for parts in (line.split("\t") for line in lines[1:])}
    assert set(rows) == {"react", "security", "intelligence"}
    assert rows["intelligence"][1] == "builtin"
    if configured:
        assert rows["intelligence"][2] == "*"
        assert rows["security"][1:4] == ["user", "-", "builtin"]
        assert rows["security"][4] == str(tmp_path / "missing.md")
    else:
        assert rows["react"][2] == "*"


def test_list_prompts_keeps_settings_errors(monkeypatch, tmp_path, capsys, restore_logging):
    path = _write(tmp_path, {"prompts": {"active": "unknown"}})
    monkeypatch.setattr(cli, "load_settings", lambda: load_settings(path))
    monkeypatch.setattr(sys, "argv", ["austere", "--list-prompts"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    assert "prompts.active 'unknown'" in capsys.readouterr().err
