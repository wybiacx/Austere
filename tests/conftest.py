from __future__ import annotations

import errno

import pytest


@pytest.fixture(autouse=True)
def isolate_home(monkeypatch, tmp_path_factory):
    # Keep tests from writing default run, settings, or memory data into the real ~/.austere.
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


@pytest.fixture
def create_symlink():
    def create(link, target, *, target_is_directory=False) -> None:
        try:
            link.symlink_to(target, target_is_directory=target_is_directory)
        except NotImplementedError as exc:
            pytest.skip(f"symlink creation unavailable on this host: {exc}")
        except OSError as exc:
            if exc.errno in {errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP} or getattr(exc, "winerror", None) == 1314:
                pytest.skip(f"symlink creation unavailable on this host: {exc}")
            raise

    return create
