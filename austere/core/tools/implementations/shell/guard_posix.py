"""POSIX command guards: blocklist, tokenizer, rm-target checks.

Pure functions of (command, roots) with no ContextVar state. The bash facade
re-exports the entry points (`_check_blocked`, `_check_rm_targets`) so callers
and tests keep reaching them through the facade namespace.
"""

import os
import re
import shlex

# Hard red line: patterns refused unconditionally. These cause host-level
# irreversible damage or escape process/environment containment entirely.
_HARD_RED_LINE = [
    # Irreversible disk / partition destruction
    "mkfs",
    "mkswap",
    "swapon",
    "losetup",
    "dd if=",
    "of=/dev/sd",
    "of=/dev/hd",
    "of=/dev/xvd",
    "of=/dev/nvme",
    "> /dev/sd",
    "> /dev/hd",
    "> /dev/xvd",
    "> /dev/nvme",
    "fdisk ",
    "parted ",
    "sfdisk ",
    "write /dev",
    "cat /dev/sd",
    # Device memory
    "/dev/mem",
    "/dev/kmem",
    # Privilege escalation (defeats isolation once it succeeds)
    "sudo ",
    "su ",
    "pkexec ",
    "doas ",
    # Fork bomb
    ":(){",
    "forkbomb",
    # Mount / root pivot
    "mount ",
    "umount ",
    "chroot ",
    "pivot_root",
    # Overwrite system / user config
    "> /etc/",
    "> ~/",
    ">> /etc/",
]


def _blocked_pattern(pattern: str) -> str:
    return r"\s+".join(re.escape(part) for part in pattern.split(" "))


_HARD_RED_LINE_RE = re.compile("|".join(_blocked_pattern(p) for p in _HARD_RED_LINE), re.IGNORECASE)
_SHELL_SEPARATORS = {";", "&&", "||", "|", "&"}
_REDIRECT_OPERATORS = {"<", ">", ">>", ">|", "<>", "&>", "&>>"}
_FD_DUP_REDIRECT_OPERATORS = {">&", "<&"}
_FD_REDIRECT_RE = re.compile(r"^(?:\d*)[<>]&-?$|^(?:\d*)[<>]&\d+$")
_ATTACHED_REDIRECT_RE = re.compile(r"^(?:\d*)(?:>\||<>|>>?|<)(.+)$|^&>>(.+)$|^&>(.+)$")


def _check_blocked(command: str) -> None:
    m = _HARD_RED_LINE_RE.search(command)
    if m:
        raise ValueError(f"command blocked (hard red line): '{m.group()}' matched in '{command[:120]}'")


def _is_fd_redirect(token: str) -> bool:
    return bool(_FD_REDIRECT_RE.fullmatch(token))


def _tokenize_command(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;<>")
    lexer.whitespace_split = True
    return list(lexer)


def _attached_redirect_target(token: str) -> str | None:
    if _is_fd_redirect(token):
        return None
    match = _ATTACHED_REDIRECT_RE.fullmatch(token)
    if not match:
        return None
    target = next(group for group in match.groups() if group)
    if target.startswith("&") and (target[1:].isdigit() or target == "&-"):
        return None
    return target


def _is_rm_command(token: str) -> bool:
    return token in {"rm", "rmdir"} or token.endswith("/rm") or token.endswith("/rmdir")


def _has_glob(token: str) -> bool:
    return any(char in token for char in "*?[")


def _has_runtime_expansion(token: str) -> bool:
    return "$" in token or "`" in token


def _is_home_deletion_target(token: str) -> bool:
    return token.startswith("~")


def _is_fd_redirect_prefix(token: str, next_token: str | None) -> bool:
    return token.isdigit() and next_token in _REDIRECT_OPERATORS | _FD_DUP_REDIRECT_OPERATORS


def _is_workspace_root(path: str, roots: list[str] | None) -> bool:
    if roots is None:
        return False
    real = os.path.realpath(os.path.expanduser(path))
    return any(real == os.path.realpath(os.path.expanduser(root)) for root in roots)


def _check_rm_targets(command: str, roots: list[str] | None) -> None:
    try:
        tokens = _tokenize_command(command)
    except ValueError as e:
        raise ValueError(f"invalid shell syntax: {e}") from e

    i = 0
    while i < len(tokens):
        if not _is_rm_command(tokens[i]):
            i += 1
            continue

        i += 1
        targets: list[str] = []
        parse_options = True
        while i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
            token = tokens[i]
            if token in _FD_DUP_REDIRECT_OPERATORS:
                i += 1
                if i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
                    i += 1
                continue
            if _is_fd_redirect(token):
                i += 1
                continue
            if _attached_redirect_target(token) is not None:
                i += 1
                continue
            if _is_fd_redirect_prefix(token, tokens[i + 1] if i + 1 < len(tokens) else None):
                i += 2
                if i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
                    i += 1
                continue
            if token in _REDIRECT_OPERATORS:
                i += 1
                if i < len(tokens) and tokens[i] not in _SHELL_SEPARATORS:
                    i += 1
                continue
            if parse_options and token == "--":
                parse_options = False
                i += 1
                continue
            if parse_options and token.startswith("-") and token != "-":
                i += 1
                continue
            targets.append(token)
            i += 1

        for target in targets:
            if _has_glob(target):
                raise ValueError(f"wildcard deletion targets are not allowed: {target}")
            if _has_runtime_expansion(target):
                raise ValueError(f"runtime-expanded deletion targets are not allowed: {target}")
            if _is_home_deletion_target(target):
                raise ValueError(f"home-directory deletion targets are not allowed: {target}")

            normalized = os.path.normpath(os.path.expanduser(target))
            if normalized in {"", ".", os.sep}:
                raise ValueError(f"refusing to delete unsafe target: {target}")
            if os.path.basename(normalized) in {"", ".", ".."}:
                raise ValueError(f"refusing to delete unsafe target: {target}")

            if roots is not None:
                resolved = normalized
                if not os.path.isabs(resolved):
                    resolved = os.path.join(roots[0], resolved)
                if _is_workspace_root(resolved, roots):
                    raise ValueError(f"refusing to delete workspace root: {target}")

        if i < len(tokens) and tokens[i] in _SHELL_SEPARATORS:
            i += 1
