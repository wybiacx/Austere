"""Private user files for interactive setup. Never copy a key into os.environ."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path


def _windows_access(path: Path, *, restrict: bool) -> None:
    import ntsecuritycon
    import win32api
    import win32security as security

    token = security.OpenProcessToken(win32api.GetCurrentProcess(), ntsecuritycon.TOKEN_QUERY)
    user = security.GetTokenInformation(token, security.TokenUser)[0]
    info = security.DACL_SECURITY_INFORMATION
    if restrict:
        acl = security.ACL()
        acl.AddAccessAllowedAce(security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, user)
        security.SetNamedSecurityInfo(
            str(path),
            security.SE_FILE_OBJECT,
            info | security.PROTECTED_DACL_SECURITY_INFORMATION,
            None,
            None,
            acl,
            None,
        )
    descriptor = security.GetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT, info)
    acl = descriptor.GetSecurityDescriptorDacl()
    if acl is None or acl.GetAceCount() != 1 or acl.GetAce(0)[2] != user:
        raise PermissionError("Not a user-only file")


def _check_access(path: Path, *, restrict: bool = False) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PermissionError("Expected a private regular file")
    if os.name == "nt":
        try:
            _windows_access(path, restrict=restrict)
        except Exception:
            raise PermissionError("Cannot confirm private Windows file permissions") from None
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Expected owner-only permissions")


def read_credentials(path: Path) -> dict:
    try:
        _check_access(path)
        records = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ValueError(f"Cannot read {path}. Check the JSON and owner-only permissions.") from None
    if not isinstance(records, dict) or not all(isinstance(record, dict) for record in records.values()):
        raise ValueError(f"Invalid credential store at {path}. Expected a JSON object of records.")
    return records


def bound_key(path: Path, ref: str, provider: str, base_url: str) -> str:
    record = read_credentials(path).get(ref, {})
    key = record.get("api_key")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Saved API key is not set. Run 'austere init' to configure it.")
    if record.get("provider") != provider or record.get("base_url") != base_url:
        raise ValueError("The saved service address or protocol changed. Run 'austere init' to confirm it.")
    return key


def write_private_json(path: Path, data: dict) -> None:
    """Restrict the empty file before writing anything, including legacy inline keys."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".setup-")
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            _check_access(temp, restrict=True)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def ensure_private_directory(directory: Path) -> None:
    """Create a private settings root, without changing permissions on existing directories."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("Cannot save setup through a linked configuration directory.")
    if os.name != "nt":
        info = directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("The configuration directory must be yours and not writable by others.")


@contextmanager
def setup_lock(directory: Path):
    ensure_private_directory(directory)
    # OS locks are released even if setup terminates between the two file replacements.
    with (directory / ".setup.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("Cannot lock settings. Finish any other setup and try again.") from None
        yield
