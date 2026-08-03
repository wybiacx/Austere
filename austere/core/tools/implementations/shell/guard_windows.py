"""Windows command guards: blocklist, tokenizer, remove-target checks.

Pure functions of (command, roots) with no ContextVar state. Filesystem
touchpoints go through a `PathOps` bundle the facade builds per call from its
`_canonical`/`_path_lexists` module globals, so monkeypatching those facade
names keeps intercepting the guard-internal calls.
"""

from __future__ import annotations

import ntpath
import os
import re
from collections.abc import Callable
from typing import NamedTuple


class PathOps(NamedTuple):
    canonical: Callable[[str], str]
    lexists: Callable[[str], bool]


# Hard red line: refused unconditionally. Irreversible disk/boot/backup
# destruction, mounting, and privilege escalation.
_HARD_RED_LINE = [
    "bcdedit",
    "bootcfg",
    "cipher /w",
    "diskpart",
    "mountvol",
    "runas ",
    "wbadmin",
]

_HARD_RED_LINE_COMMAND_NAMES = frozenset(
    {
        "bcdedit",
        "bootcfg",
        # `cipher` is only destructive via /w (wipe free space), but the
        # pattern form ("cipher /w") is defeated by the cipher.exe / full-path
        # invocations. Ban the command name outright so every form is refused;
        # this also blocks non-wipe cipher modes, an acceptable cost for a red
        # line that must hold unconditionally.
        "cipher",
        "diskpart",
        "format",
        "mountvol",
        "runas",
        "wbadmin",
    }
)


def _blocked_pattern(pattern: str) -> str:
    return r"\s+".join(re.escape(part) for part in pattern.split(" "))


_HARD_RED_LINE_RE = re.compile("|".join(_blocked_pattern(item) for item in _HARD_RED_LINE), re.IGNORECASE)
_TOKEN_RE = re.compile(r'"([^"]*)"|\'([^\']*)\'|(\S+)')
_SHELL_SEPARATORS = {"&", "&&", "|", "||", ";"}
_COMMAND_WRAPPERS = {"call", "cmd", "command", "exec", "nohup", "start"}
_REDIRECT_OPERATORS = {"<", ">", ">>", "2>", "2>>", "1>", "1>>"}
_FD_REDIRECT_RE = re.compile(r"^(?:\d*)[<>]&-?$|^(?:\d*)[<>]&\d+$")
_ATTACHED_REDIRECT_RE = re.compile(r"^(?:\d*)(?:>>?|<)(.+)$")


def _strip_extended_path_prefix(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def _canonical_default(path: str) -> str:
    return ntpath.normcase(ntpath.realpath(ntpath.expanduser(_strip_extended_path_prefix(path))))


def _path_lexists_default(path: str) -> bool:
    return os.path.lexists(_strip_extended_path_prefix(path))


def _normalize_workspace_paths(paths: list[str]) -> list[str]:
    return [ntpath.realpath(ntpath.abspath(ntpath.expanduser(path))) for path in paths]


def _check_blocked(command: str) -> None:
    match = _HARD_RED_LINE_RE.search(command)
    if match:
        raise ValueError(f"command blocked (hard red line): '{match.group()}' matched in '{command[:120]}'")
    # Command-name matches only count in command position (segment start or
    # after a wrapper). Every red-line name (format, diskpart, ...) is a disk /
    # boot / privilege tool that is only invoked as a command — never as a
    # subcommand argument. Checking every token would false-positive on benign
    # subcommands like `ruff format` or `dotnet format`.
    #
    # KNOWN GAP: a red-line command hidden inside a *quoted* payload passed to a
    # wrapper — `cmd /c "format C:"`, `powershell -Command "format C:"` — is a
    # single token whose normalized name is not the bare command, so it is NOT
    # blocked here. The unquoted forms (`format C:`, `cmd /c format C:`) still
    # are. This is deliberate: the blocklist is a best-effort tripwire, not a
    # security boundary (per-command approval is the real control), so we accept
    # the quoted-payload gap rather than parse nested shell strings.
    for role, token in _iter_token_roles(_tokenize(command)):
        if role != "command":
            continue
        command_name = _normalize_command_name(token)
        if command_name in _HARD_RED_LINE_COMMAND_NAMES:
            raise ValueError(f"command blocked (hard red line): '{token}' matched in '{command[:120]}'")


def _tokenize(command: str) -> list[str]:
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(command):
        token = next(group for group in match.groups() if group is not None)
        if token:
            tokens.append(token)
    return tokens


def _normalize_command_name(token: str) -> str:
    command_name = ntpath.basename(token).lower()
    # Strip the executable launcher extensions (PATHEXT) so blocklist
    # command-name matching is not dodged by e.g. format.com / cipher.exe.
    if command_name.endswith((".com", ".exe", ".cmd", ".bat", ".ps1")):
        command_name = command_name.rsplit(".", 1)[0]
    return command_name


def _is_slash_option(token: str) -> bool:
    return bool(re.fullmatch(r"/[A-Za-z](?::[A-Za-z0-9_.-]+)?", token))


def _is_env_assignment(token: str) -> bool:
    name, sep, _value = token.partition("=")
    return bool(sep and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))


def _is_command_wrapper(token: str) -> bool:
    return _normalize_command_name(token) in _COMMAND_WRAPPERS


def _is_fd_redirect(token: str) -> bool:
    return bool(_FD_REDIRECT_RE.fullmatch(token))


def _attached_redirect_target(token: str) -> str | None:
    if _is_fd_redirect(token):
        return None
    match = _ATTACHED_REDIRECT_RE.fullmatch(token)
    if not match:
        return None
    target = match.group(1)
    if target.startswith("&") and (target[1:].isdigit() or target == "&-"):
        return None
    return target


def _iter_token_roles(tokens: list[str]):
    at_command_start = True
    expecting_wrapped_command = False
    expecting_redirect_target = False
    for token in tokens:
        if token in _SHELL_SEPARATORS:
            at_command_start = True
            expecting_wrapped_command = False
            expecting_redirect_target = False
            yield "non_path", token
            continue
        if expecting_redirect_target:
            expecting_redirect_target = False
            yield "redirect_target", token
            continue
        if token in _REDIRECT_OPERATORS:
            expecting_redirect_target = True
            yield "non_path", token
            continue
        if _is_fd_redirect(token):
            yield "fd_redirect", token
            continue
        attached_redirect_target = _attached_redirect_target(token)
        if attached_redirect_target is not None:
            yield "redirect_target", attached_redirect_target
            continue
        if at_command_start:
            if _is_env_assignment(token):
                yield "non_path", token
                continue
            at_command_start = False
            expecting_wrapped_command = _is_command_wrapper(token)
            yield "command", token
            continue
        if expecting_wrapped_command:
            if token.startswith("-") or _is_slash_option(token) or _is_env_assignment(token):
                yield "non_path", token
                continue
            expecting_wrapped_command = _is_command_wrapper(token)
            yield "command", token
            continue
        yield "argument", token


def _is_remove_command(token: str) -> bool:
    command_name = _normalize_command_name(token)
    return command_name in {"del", "erase", "rd", "rmdir", "rm", "remove-item", "ri"}


def _has_glob(token: str) -> bool:
    return any(char in token for char in "*?[")


def _has_runtime_expansion(token: str) -> bool:
    return bool(
        re.search(r"%[^%]+%", token)
        or re.search(r"![^!]+!", token)
        or re.search(r"\$(?:env:|\{|\(|[A-Za-z_])", token, re.IGNORECASE)
    )


def _redirect_consumes_target(token: str) -> bool:
    return bool(re.fullmatch(r"(?:\d+|\*)?(?:>>?|<)", token))


def _is_attached_redirect(token: str) -> bool:
    return bool(re.fullmatch(r"(?:\d+|\*)?(?:>>?|<).+", token) or re.fullmatch(r"(?:\d+|\*)?>&\d+", token))


def _is_workspace_root(path: str, roots: list[str], ops: PathOps) -> bool:
    real = ops.canonical(path)
    return any(real == ops.canonical(root) for root in roots)


def _check_remove_targets(command: str, roots: list[str], ops: PathOps) -> None:
    tokens = _tokenize(command)
    i = 0
    while i < len(tokens):
        if not _is_remove_command(tokens[i]):
            i += 1
            continue

        i += 1
        targets: list[str] = []
        while i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
            token = tokens[i]
            if _is_attached_redirect(token):
                i += 1
                continue
            if _redirect_consumes_target(token):
                i += 1
                if i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
                    i += 1
                continue
            if token.startswith("-") or _is_slash_option(token):
                i += 1
                continue
            targets.append(token)
            i += 1

        for target in targets:
            if _has_glob(target):
                raise ValueError(f"wildcard deletion targets are not allowed: {target}")
            if _has_runtime_expansion(target):
                raise ValueError(f"runtime-expanded deletion targets are not allowed: {target}")

            normalized = ntpath.normpath(ntpath.expanduser(target))
            if normalized in {"", ".", ntpath.sep}:
                raise ValueError(f"refusing to delete unsafe target: {target}")
            if ntpath.basename(normalized) in {"", ".", ".."}:
                raise ValueError(f"refusing to delete unsafe target: {target}")

            resolved = normalized
            if not ntpath.isabs(resolved):
                resolved = ntpath.join(roots[0], resolved)
            if _is_workspace_root(resolved, roots, ops):
                raise ValueError(f"refusing to delete workspace root: {target}")

        if i < len(tokens) and tokens[i] in _SHELL_SEPARATORS:
            i += 1
