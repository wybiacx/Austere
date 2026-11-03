from __future__ import annotations

import errno
import sys

import pytest

from austere.core.persistence.entity_cache import EntityEncodingCache


@pytest.fixture(autouse=True, scope="session")
def verify_persistence_caches():
    # Every cache hit is re-encoded and every incremental refs write is read
    # back, so the whole suite checks the "persisted entities are never
    # mutated in place" contract the checkpoint caches rely on.
    EntityEncodingCache.verify = True
    yield
    EntityEncodingCache.verify = False


@pytest.fixture(autouse=True)
def isolate_home(monkeypatch, tmp_path_factory):
    # Keep tests from writing default run, settings, or memory data into the real ~/.austere.
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    # DEFAULT_SETTINGS_PATH is bound at import time, usually during collection
    # (before this fixture), so it would still name the real setting.json and
    # let the developer's providers leak into default settings loads. A module
    # imported later already binds the isolated HOME.
    settings_file = sys.modules.get("austere.app.settings_file")
    if settings_file is not None:
        monkeypatch.setattr(settings_file, "DEFAULT_SETTINGS_PATH", home / ".austere" / "setting.json")


@pytest.fixture(autouse=True)
def isolate_display_workspace_root(monkeypatch):
    # The CLI pins the TUI's display root process-wide; start every test from
    # the cwd fallback so one test's workspace never rewrites another's paths.
    module = sys.modules.get("austere.tui.layout.paths")
    if module is not None:
        monkeypatch.setattr(module, "_workspace_root", None)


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
