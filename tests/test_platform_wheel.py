"""The wheel gate covers Host's compiled modules, Python entry and TS contract."""

from zipfile import ZipFile

import pytest

from scripts import check_platform_wheel


@pytest.mark.parametrize(
    ("removed", "added", "expected"),
    [
        (None, None, None),
        ("austere/host/__main__.py", None, "required Python entry files are missing"),
        ("austere/host/protocol.ts", None, "required built-in data files are missing"),
        (None, "austere/host/session.py", "compiled source files are present"),
    ],
    ids=["valid-host", "missing-entry", "missing-types", "uncompiled-session"],
)
def test_host_wheel_layout(tmp_path, removed, added, expected):
    entries = {
        **dict.fromkeys(check_platform_wheel.REQUIRED_DATA_FILES, b"fixture"),
        **dict.fromkeys(check_platform_wheel.KEPT_ENTRY_FILES, b"fixture"),
        "austere/host/__init__.py": b"",
        "austere/host/session.cpython-312-test.so": b"compiled fixture",
        "austere-0.8.0.dist-info/METADATA": b"Name: austere\nVersion: 0.8.0\n",
    }
    if removed is not None:
        del entries[removed]
    if added is not None:
        entries[added] = b"uncompiled fixture"
    wheel = tmp_path / "austere-0.8.0-cp312-cp312-test.whl"
    with ZipFile(wheel, "w") as archive:
        for name, contents in entries.items():
            archive.writestr(name, contents)

    errors = check_platform_wheel._validate_wheel(wheel)

    if expected is None:
        assert errors == []
    else:
        assert len(errors) == 1
        assert errors[0] == f"{expected}: {removed or added}"
