from __future__ import annotations

import pytest

from austere.app.notices import NOTICE_SPECS, notice


def test_notice_takes_level_from_the_registry_and_stringifies_params(tmp_path):
    path = tmp_path / "x.png"
    view = notice("attach.not_found", path=path)

    assert view.code == "attach.not_found"
    assert view.level == NOTICE_SPECS["attach.not_found"].level == "error"
    assert dict(view.params) == {"path": str(path)}


def test_notice_rejects_unregistered_codes():
    with pytest.raises(ValueError, match="unregistered"):
        notice("no.such.code")


@pytest.mark.parametrize("params", [{}, {"command": "/x", "extra": "y"}, {"cmd": "/x"}])
def test_notice_rejects_params_that_differ_from_the_registry(params):
    with pytest.raises(ValueError, match="command.unknown"):
        notice("command.unknown", **params)


def test_notice_params_are_read_only():
    view = notice("approval.mode", mode="auto")

    with pytest.raises(TypeError):
        view.params["mode"] = "manual"  # type: ignore[index]
