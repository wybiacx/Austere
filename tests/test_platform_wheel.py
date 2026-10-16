"""The wheel gate covers pure Python and compiled layouts, entries and resources."""

from zipfile import ZipFile

import pytest

from scripts import check_platform_wheel


@pytest.mark.parametrize(
    ("removed", "added", "expected"),
    [
        (None, None, None),
        ("austere/host/__main__.py", None, "required Python entry files are missing"),
        (
            "austere/core/tools/implementations/shell/windows_bootstrap.py",
            None,
            "required Python entry files are missing",
        ),
        ("austere/host/protocol.ts", None, "required built-in data files are missing"),
        (None, "austere/host/session.py", "compiled source files are present"),
    ],
    ids=["valid-host", "missing-entry", "missing-shell-entry", "missing-types", "uncompiled-session"],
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


@pytest.mark.parametrize(
    ("removed", "added", "tag", "purelib", "filename_tag", "expected"),
    [
        (None, None, "py3-none-any", "true", "py3-none-any", None),
        (None, None, "py3-none-any", "true", "cp312-cp312-test", "expected a pure Python"),
        (None, None, "cp312-cp312-test", "true", "py3-none-any", "must declare only Tag"),
        (None, None, "py3-none-any", "false", "py3-none-any", "must declare Root-Is-Purelib"),
        (None, "austere/host/session.so", "py3-none-any", "true", "py3-none-any", "native binaries"),
        (None, "austere/host/session.pyd", "py3-none-any", "true", "py3-none-any", "native binaries"),
        (None, "vendor/library.dll", "py3-none-any", "true", "py3-none-any", "native binaries"),
        (None, "vendor/library.dylib", "py3-none-any", "true", "py3-none-any", "native binaries"),
        ("austere/host/server.py", None, "py3-none-any", "true", "py3-none-any", "required Python modules"),
        ("austere/host/__main__.py", None, "py3-none-any", "true", "py3-none-any", "required Python entry"),
        (
            "austere/core/tools/implementations/shell/windows_bootstrap.py",
            None,
            "py3-none-any",
            "true",
            "py3-none-any",
            "required Python entry",
        ),
        ("austere/host/protocol.ts", None, "py3-none-any", "true", "py3-none-any", "required built-in data"),
        ("austere-0.8.0.dist-info/WHEEL", None, "py3-none-any", "true", "py3-none-any", "exactly one wheel WHEEL"),
        (
            "austere-0.8.0.dist-info/METADATA",
            None,
            "py3-none-any",
            "true",
            "py3-none-any",
            "exactly one wheel METADATA",
        ),
    ],
    ids=[
        "valid-pure",
        "platform-filename",
        "platform-metadata",
        "not-purelib",
        "stale-so",
        "stale-pyd",
        "vendored-dll",
        "vendored-dylib",
        "missing-module",
        "missing-entry",
        "missing-shell-entry",
        "missing-data",
        "missing-wheel-metadata",
        "missing-package-metadata",
    ],
)
def test_pure_python_wheel_layout(tmp_path, removed, added, tag, purelib, filename_tag, expected):
    entries = {
        **dict.fromkeys(check_platform_wheel.REQUIRED_DATA_FILES, b"fixture"),
        **dict.fromkeys(check_platform_wheel.KEPT_ENTRY_FILES, b"fixture"),
        **dict.fromkeys(check_platform_wheel.REQUIRED_PYTHON_FILES, b"fixture"),
        "austere-0.8.0.dist-info/METADATA": b"Name: austere\nVersion: 0.8.0\n",
        "austere-0.8.0.dist-info/WHEEL": (f"Wheel-Version: 1.0\nRoot-Is-Purelib: {purelib}\nTag: {tag}\n").encode(),
    }
    if removed is not None:
        del entries[removed]
    if added is not None:
        entries[added] = b"stale native binary"
    wheel = tmp_path / f"austere-0.8.0-{filename_tag}.whl"
    with ZipFile(wheel, "w") as archive:
        for name, contents in entries.items():
            archive.writestr(name, contents)

    errors = check_platform_wheel._validate_wheel(wheel, pure_python=True)
    if expected is None:
        assert errors == []
        assert "wheel is pure Python py3-none-any" in check_platform_wheel._validate_wheel(wheel)
    else:
        assert len(errors) == 1
        assert expected in errors[0]


def test_content_check_cli_selects_pure_mode(monkeypatch, tmp_path):
    wheel = tmp_path / "austere-0.8.0-py3-none-any.whl"
    calls = []

    def validate(path, *, pure_python):
        calls.append((path, pure_python))
        return []

    monkeypatch.setattr(check_platform_wheel, "_validate_wheel", validate)
    monkeypatch.setattr("sys.argv", ["check_platform_wheel.py", str(wheel), "--pure-python"])
    assert check_platform_wheel.main() == 0
    assert calls == [(wheel, True)]
