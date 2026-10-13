from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime

import pytest

from scripts import check_version_tag, project_version


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        (datetime(2026, 10, 10, 15, 59, 59, tzinfo=UTC), "0.8.261010"),
        (datetime(2026, 10, 10, 16, tzinfo=UTC), "0.8.261011"),
        (datetime(2026, 12, 31, 16, tzinfo=UTC), "0.8.270101"),
        (datetime(2028, 2, 28, 16, tzinfo=UTC), "0.8.280229"),
    ],
)
def test_version_uses_utc_plus_8_date_across_boundaries(instant, expected):
    assert project_version.version_for_today("0.8.0", now=instant) == expected


def test_version_preserves_user_selected_major_and_minor():
    assert project_version.version_for_today("12.34.260101", now=datetime(2026, 10, 11, tzinfo=UTC)) == "12.34.261011"


@pytest.mark.parametrize("version", ["0.8.261011", "12.34.280229", "0.8.680229", "0.8.690228", "0.8.991231"])
def test_valid_calendar_versions(version):
    project_version.validate_version(version)


@pytest.mark.parametrize(
    "version",
    [
        "0.8.0",
        "0.8.a11",
        "0.8.261011.post1",
        "0.8.261011+local",
        "0.8.26101",
        "0.8.20261011",
        "0.8.260229",
        "0.8.261301",
        "0.8.261000",
        "0.8.261032",
        "0.8.690229",
        "00.8.261011",
        "0.08.261011",
        "0.8.091231",
        "0.8.２６１０１１",
        " 0.8.261011",
    ],
)
def test_invalid_versions_are_rejected(version):
    with pytest.raises(ValueError):
        project_version.validate_version(version)


@pytest.mark.parametrize(
    "instant", [datetime(2026, 10, 11), datetime(2009, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC)]
)
def test_generation_rejects_ambiguous_or_unsupported_dates(instant):
    with pytest.raises(ValueError):
        project_version.version_for_today("0.8.0", now=instant)


@pytest.fixture
def version_project(tmp_path, monkeypatch):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "austere"\nversion = "0.8.261010"\n', encoding="utf-8")
    monkeypatch.setattr(project_version, "ROOT", tmp_path)
    monkeypatch.setattr(check_version_tag, "PYPROJECT", pyproject)
    real_version_for_today = project_version.version_for_today
    monkeypatch.setattr(
        project_version,
        "version_for_today",
        lambda version: real_version_for_today(version, now=datetime(2026, 10, 11, tzinfo=UTC)),
    )
    return pyproject


def test_ci_accepts_old_date_but_commit_check_requires_today(version_project, capsys):
    before = version_project.read_bytes()
    assert project_version.main(["check"]) == 0
    assert project_version.main(["check", "--today"]) == 1
    assert "must be 0.8.261011" in capsys.readouterr().err
    assert version_project.read_bytes() == before


def test_same_day_commit_check_does_not_write(version_project):
    version_project.write_text('[project]\nversion = "0.8.261011"\n', encoding="utf-8")
    before = version_project.read_bytes()
    assert project_version.main(["check", "--today"]) == 0
    assert version_project.read_bytes() == before


def test_update_delegates_version_and_lock_changes_to_uv_without_sync(version_project, monkeypatch):
    calls = []
    monkeypatch.setattr(project_version.subprocess, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    assert project_version.main(["update"]) == 0
    assert calls == [((["uv", "version", "0.8.261011", "--no-sync"],), {"cwd": version_project.parent, "check": True})]


def test_update_rejects_version_downgrade_without_invoking_uv(version_project, monkeypatch, capsys):
    version_project.write_text('[project]\nversion = "0.8.261012"\n', encoding="utf-8")
    before = version_project.read_bytes()

    def unexpected_update(*args, **kwargs):
        pytest.fail("uv must not run for a backwards version update")

    monkeypatch.setattr(project_version.subprocess, "run", unexpected_update)
    assert project_version.main(["update"]) == 1
    assert "backwards" in capsys.readouterr().err
    assert version_project.read_bytes() == before


def test_update_reports_lock_failure(version_project, monkeypatch, capsys):
    def fail(command, **kwargs):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(project_version.subprocess, "run", fail)
    assert project_version.main(["update"]) == 1
    assert "failed" in capsys.readouterr().err


@pytest.mark.parametrize(("tag", "expected"), [("v0.8.261010", 0), ("0.8.261010", 0), ("v0.8.261011", 1), ("v", 1)])
def test_release_tag_checks_stored_version_without_using_today(version_project, monkeypatch, tag, expected):
    monkeypatch.setattr(sys, "argv", ["check_version_tag.py", tag])
    assert check_version_tag.main() == expected


def test_matching_tag_cannot_bypass_invalid_calendar_date(version_project, monkeypatch, capsys):
    version_project.write_text('[project]\nversion = "0.8.260229"\n', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["check_version_tag.py", "v0.8.260229"])
    assert check_version_tag.main() == 1
    assert "invalid date" in capsys.readouterr().err
