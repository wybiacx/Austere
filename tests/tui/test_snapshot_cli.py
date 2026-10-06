from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.helpers.tui_snapshot import __main__ as cli


@pytest.mark.parametrize(
    ("commit", "status", "expected"),
    [
        ("abc123\n", "", {"commit": "abc123", "dirty": False}),
        ("abc123\n", " M file.py\n", {"commit": "abc123", "dirty": True}),
        ("abc123\n", subprocess.CalledProcessError(1, ["git", "status"]), {"commit": "abc123", "dirty": None}),
        (
            "abc123\n",
            UnicodeDecodeError("ascii", b"\xe4\xb8\xad", 0, 1, "ordinal not in range(128)"),
            {"commit": "abc123", "dirty": None},
        ),
        (
            FileNotFoundError("git unavailable"),
            FileNotFoundError("git unavailable"),
            {"commit": "unknown", "dirty": None},
        ),
        (
            subprocess.CalledProcessError(1, ["git", "rev-parse"]),
            " M file.py\n",
            {"commit": "unknown", "dirty": True},
        ),
    ],
)
def test_git_state_distinguishes_failed_queries(monkeypatch, commit, status, expected):
    results = [value if isinstance(value, Exception) else SimpleNamespace(stdout=value) for value in (commit, status)]
    monkeypatch.setattr(cli.subprocess, "run", Mock(side_effect=results))
    assert cli._git_state() == expected


def test_git_state_does_not_hide_programming_errors(monkeypatch):
    monkeypatch.setattr(cli.subprocess, "run", Mock(side_effect=TypeError("unexpected call")))
    with pytest.raises(TypeError, match="unexpected call"):
        cli._git_state()


@pytest.mark.parametrize(
    ("status", "suffix"),
    [
        ("", ""),
        (" M file.py\n", " (dirty)"),
        (
            UnicodeDecodeError("ascii", b"\xe4\xb8\xad", 0, 1, "ordinal not in range(128)"),
            " (working tree status unknown)",
        ),
    ],
)
def test_cli_reports_git_state_without_changing_artifacts(tmp_path, monkeypatch, capsys, status, suffix):
    monkeypatch.setattr(cli, "run_all", lambda **kwargs: {"sample/one": {"one.txt": "snapshot\n"}})
    monkeypatch.setattr(cli, "_versions", lambda: {})
    status_result = status if isinstance(status, Exception) else SimpleNamespace(stdout=status)
    monkeypatch.setattr(cli.subprocess, "run", Mock(side_effect=[SimpleNamespace(stdout="abc123\n"), status_result]))
    out = tmp_path / "snapshots"

    assert cli.main(["--out", str(out)]) == 0
    assert f"source: commit abc123{suffix} — stdout only, not written into artifacts" in capsys.readouterr().out
    assert (out / "sample" / "one.txt").read_text() == "snapshot\n"
    manifest = json.loads((out / "manifest.json").read_text())
    assert set(manifest) == {"scenario_count", "file_count", "default_geometry", "platform", "versions", "only"}
    assert manifest["scenario_count"] == manifest["file_count"] == 1
