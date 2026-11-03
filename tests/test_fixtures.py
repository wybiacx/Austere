from __future__ import annotations

import errno
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

# Imported at collection time, before isolate_home runs, so the module-level
# DEFAULT_SETTINGS_PATH is bound to the real HOME unless the fixture rebinds it.
from austere.app import settings_file


def test_create_symlink_forwards_arguments(create_symlink):
    link = SimpleNamespace(symlink_to=Mock())
    create_symlink(link, "target", target_is_directory=True)
    link.symlink_to.assert_called_once_with("target", target_is_directory=True)


@pytest.mark.parametrize(
    "error",
    [
        FileExistsError(errno.EEXIST, "link already exists"),
        FileNotFoundError(errno.ENOENT, "parent missing"),
        PermissionError(errno.EACCES, "permission denied"),
        PermissionError(errno.EPERM, "operation not permitted"),
        OSError(errno.EIO, "I/O failed"),
    ],
)
def test_create_symlink_propagates_setup_errors(create_symlink, error):
    link = SimpleNamespace(symlink_to=Mock(side_effect=error))
    try:
        with pytest.raises(type(error)) as caught:
            create_symlink(link, "target")
    except pytest.skip.Exception as exc:
        pytest.fail(f"setup error was incorrectly skipped: {exc}")
    assert caught.value is error


@pytest.mark.parametrize("code", [None, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, 1314])
def test_create_symlink_skips_only_unavailable_capabilities(create_symlink, code):
    if code is None:
        error = NotImplementedError("symlinks unavailable")
    elif code == 1314:
        error = OSError("Windows symlink privilege unavailable")
        error.winerror = 1314
    else:
        error = OSError(code, "symlinks unsupported")
    link = SimpleNamespace(symlink_to=Mock(side_effect=error))
    with pytest.raises(pytest.skip.Exception):
        create_symlink(link, "target")


def test_isolate_home_rebinds_default_settings_path():
    assert settings_file.DEFAULT_SETTINGS_PATH == Path.home() / ".austere" / "setting.json"
    assert settings_file.load_settings() is None
