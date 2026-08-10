from __future__ import annotations

import os
import shlex

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell.sandbox import (
    SandboxSpec,
    SeatbeltBackend,
    _darwin_user_scratch_dirs,
    _sbpl_quote,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


def test_seatbelt_profile_confines_writes(tmp_path):
    spec = SandboxSpec(writable_roots=(str(tmp_path),))
    wrapped = SeatbeltBackend().wrap_command("echo hi", spec)

    argv = shlex.split(wrapped)
    assert argv[0] == "sandbox-exec"
    assert argv[1] == "-p"
    assert argv[3:] == ["bash", "-c", "echo hi"]

    profile = argv[2]
    real = os.path.realpath(str(tmp_path))
    assert "(version 1)" in profile
    assert "(allow default)" in profile
    assert "(deny file-write*)" in profile
    assert f"(subpath {_sbpl_quote(real)})" in profile
    # /tmp and /var/tmp are always writable shared scratch (resolve under
    # /private on macOS).
    assert f"(subpath {_sbpl_quote(os.path.realpath('/tmp'))})" in profile
    assert f"(subpath {_sbpl_quote(os.path.realpath('/var/tmp'))})" in profile
    assert '(literal "/dev/null")' in profile


def test_seatbelt_profile_does_not_restrict_network(tmp_path):
    # Step 1 sandbox isolates filesystem writes only; network is left at
    # (allow default) so a coding agent can reach host 127.0.0.1 services.
    spec = SandboxSpec(writable_roots=(str(tmp_path),))
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", spec))[2]

    assert "network" not in profile


def test_seatbelt_profile_resolves_symlinked_roots(tmp_path, create_symlink):
    target = tmp_path / "real-root"
    target.mkdir()
    link = tmp_path / "link-root"
    create_symlink(link, target, target_is_directory=True)

    spec = SandboxSpec(writable_roots=(str(link),))
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", spec))[2]

    assert f"(subpath {_sbpl_quote(os.path.realpath(str(target)))})" in profile
    assert '"' + str(link) + '"' not in profile


def test_seatbelt_profile_escapes_quotes_and_backslashes_in_roots(tmp_path):
    weird = str(tmp_path / 'we"ird') + "\\root"

    spec = SandboxSpec(writable_roots=(weird,))
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", spec))[2]

    assert f"(subpath {_sbpl_quote(os.path.realpath(weird))})" in profile


def test_seatbelt_profile_allows_darwin_user_scratch_dirs(tmp_path):
    # The Xcode toolchain (xcrun, and the git/cc shims) hardcodes the per-user
    # DARWIN_USER_{TEMP,CACHE}_DIR via confstr, bypassing TMPDIR/XDG; the profile
    # must grant them or every toolchain command fails its cache write.
    scratch = _darwin_user_scratch_dirs()
    if not scratch:  # non-macOS host: nothing to grant
        pytest.skip("no Darwin per-user scratch dirs on this host")
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", SandboxSpec(writable_roots=(str(tmp_path),))))[2]
    for path in scratch:
        assert path == os.path.realpath(path)  # resolved (Seatbelt matches real paths)
        assert f'(subpath "{path}")' in profile
