"""POSIX command guards: blocklist, tokenizer, path checks, rm-target checks.

Pure functions of (command, roots) with no ContextVar state. The bash facade
re-exports the entry points (`_check_blocked`, `_check_paths`,
`_check_rm_targets`) so callers and tests keep reaching them through the
facade namespace.
"""

import os
import re
import shlex
from urllib.parse import unquote, urlparse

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
_ABS_PATH_RE = re.compile(r"(?<![\w:.-])/(?:[^\s'\"`;|&<>()]+)")
_HTTP_URL_RE = re.compile(r"https?://[^\s'\"`;|&<>()]+", re.IGNORECASE)
_SHELL_PATH_EXPANSION_RE = re.compile(r"\$\(|\$\{|\$[A-Za-z_]")
_SHELL_SEPARATORS = {";", "&&", "||", "|", "&"}
_COMMAND_WRAPPERS = {"command", "exec", "nohup"}
_ENV_COMMANDS = {"env"}
_CONTROL_KEYWORDS = {"do", "then", "else"}
_TEXT_OUTPUT_COMMANDS = {"echo", "printf"}
_REDIRECT_OPERATORS = {"<", ">", ">>", ">|", "<>", "&>", "&>>"}
_FD_DUP_REDIRECT_OPERATORS = {">&", "<&"}
_FD_REDIRECT_RE = re.compile(r"^(?:\d*)[<>]&-?$|^(?:\d*)[<>]&\d+$")
_ATTACHED_REDIRECT_RE = re.compile(r"^(?:\d*)(?:>\||<>|>>?|<)(.+)$|^&>>(.+)$|^&>(.+)$")

_SAFE_PATHS: set[str] = {
    "/dev/null",
    "/dev/zero",
    "/dev/stdin",
    "/dev/stdout",
    "/dev/stderr",
    "/dev/random",
    "/dev/urandom",
}
_SAFE_PATH_PREFIXES: tuple[str, ...] = (
    "/dev/fd/",
    "/proc/self/fd/",
)


def _check_blocked(command: str) -> None:
    m = _HARD_RED_LINE_RE.search(command)
    if m:
        raise ValueError(f"command blocked (hard red line): '{m.group()}' matched in '{command[:120]}'")


def _is_inside(path: str, root: str) -> bool:
    path_real = os.path.realpath(os.path.expanduser(path))
    root_real = os.path.realpath(os.path.expanduser(root))
    return path_real == root_real or path_real.startswith(root_real + os.sep)


def _is_safe_path(token: str) -> bool:
    """Return True for well-known harmless absolute paths (e.g. /dev/null)."""
    if token in _SAFE_PATHS:
        return True
    if token.startswith(_SAFE_PATH_PREFIXES):
        return True
    return False


def _is_http_url_token(token: str) -> bool:
    return bool(_HTTP_URL_RE.fullmatch(token))


def _is_within_http_url(command: str, start: int) -> bool:
    for match in _HTTP_URL_RE.finditer(command):
        if match.start() <= start < match.end():
            return True
    return False


def _check_shell_expansion(token: str) -> None:
    # Legacy path-checker behavior: static path analysis cannot resolve runtime
    # expansion. The execution entrypoint no longer calls this workspace path
    # guard.
    if _SHELL_PATH_EXPANSION_RE.search(token):
        raise ValueError(f"shell expansion is not allowed in paths: {token}")


def _check_path_shape(token: str) -> None:
    if token.startswith("~"):
        raise ValueError(f"home-directory paths are not allowed: {token}")

    path_parts = [part for part in token.split("/") if part]
    if ".." in path_parts:
        raise ValueError(f"parent-directory traversal is not allowed: {token}")


def _is_lexically_inside(path: str, root: str) -> bool:
    path_abs = os.path.abspath(os.path.expanduser(path))
    root_abs = os.path.abspath(os.path.expanduser(root))
    return path_abs == root_abs or path_abs.startswith(root_abs + os.sep)


def _check_absolute_path(token: str, roots: list[str] | None, *, allow_host_command: bool = False) -> None:
    if _is_safe_path(token):
        return

    if roots is None:
        raise ValueError(f"absolute paths are not allowed in bash sandbox mode: {token}")

    if allow_host_command:
        return

    if not any(_is_inside(token, root) for root in roots):
        raise ValueError(f"path is outside allowed workspace: {token}")


def _file_url_path(token: str) -> str | None:
    parsed = urlparse(token)
    if parsed.scheme.lower() != "file":
        return None
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return "/" + parsed.netloc + unquote(parsed.path)
    return unquote(parsed.path)


def _check_file_url(token: str, roots: list[str] | None) -> bool:
    path = _file_url_path(token)
    if path is None:
        return False
    if not path:
        raise ValueError(f"file URL path is empty: {token}")
    _check_strict_path_token(path, roots)
    return True


def _check_embedded_absolute_paths(token: str, roots: list[str] | None) -> None:
    for match in _ABS_PATH_RE.finditer(token):
        if _is_within_http_url(token, match.start()):
            continue
        _check_absolute_path(match.group(0), roots)


def _is_option_token(token: str) -> bool:
    return token.startswith("-") and token != "-"


def _command_name(token: str) -> str:
    return os.path.basename(token)


def _is_env_assignment(token: str) -> bool:
    name, sep, _value = token.partition("=")
    return bool(sep and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))


def _is_command_wrapper(token: str) -> bool:
    name = _command_name(token)
    return name in _COMMAND_WRAPPERS or name in _ENV_COMMANDS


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


def _check_command_token(token: str, roots: list[str] | None) -> None:
    if _is_http_url_token(token):
        return
    if _check_file_url(token, roots):
        return

    _check_shell_expansion(token)
    _check_path_shape(token)

    if os.path.isabs(token):
        _check_absolute_path(token, roots, allow_host_command=roots is not None)
        return

    _check_embedded_absolute_paths(token, roots)

    if "/" in token and roots is not None:
        candidate = os.path.join(roots[0], token)
        if not any(_is_lexically_inside(candidate, root) for root in roots):
            raise ValueError(f"path is outside allowed workspace: {token}")


def _check_strict_path_token(token: str, roots: list[str] | None) -> None:
    if token in _SHELL_SEPARATORS:
        return
    if _is_http_url_token(token):
        return
    if _check_file_url(token, roots):
        return

    _check_shell_expansion(token)
    _check_path_shape(token)
    if _is_option_token(token):
        _check_embedded_absolute_paths(token, roots)
        return

    if os.path.isabs(token):
        _check_absolute_path(token, roots)
        return

    if roots is not None:
        _check_existing_relative_path(token, roots)


def _check_existing_relative_path(token: str, roots: list[str]) -> None:
    if token in _SHELL_SEPARATORS or _is_option_token(token):
        return
    if _is_http_url_token(token):
        return
    if os.path.isabs(token) and _is_safe_path(token):
        return
    if any(char in token for char in "$<>`"):
        return
    candidate = token
    if not os.path.isabs(candidate):
        candidate = os.path.join(roots[0], candidate)
    if os.path.lexists(candidate):
        if not any(_is_inside(candidate, root) for root in roots):
            raise ValueError(f"path is outside allowed workspace: {token}")
        return

    parent = os.path.dirname(candidate) or roots[0]
    while parent and not os.path.lexists(parent):
        next_parent = os.path.dirname(parent)
        if next_parent == parent:
            break
        parent = next_parent
    if parent and os.path.lexists(parent) and not any(_is_inside(parent, root) for root in roots):
        raise ValueError(f"path is outside allowed workspace: {token}")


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
            if token in _CONTROL_KEYWORDS:
                at_command_start = True
                expecting_wrapped_command = False
                yield "non_path", token
                continue
            if _is_env_assignment(token):
                yield "non_path", token
                continue
            at_command_start = False
            expecting_wrapped_command = _is_command_wrapper(token)
            yield "command", token
            continue
        if expecting_wrapped_command:
            if _is_option_token(token) or _is_env_assignment(token):
                yield "non_path", token
                continue
            expecting_wrapped_command = _is_command_wrapper(token)
            yield "command", token
            continue
        yield "argument", token


def _check_paths(command: str, roots: list[str] | None) -> None:
    try:
        tokens = _tokenize_command(command)
    except ValueError as e:
        raise ValueError(f"invalid shell syntax: {e}") from e

    current_command = ""
    for role, token in _iter_token_roles(tokens):
        if role in {"non_path", "fd_redirect"}:
            if token in _SHELL_SEPARATORS:
                current_command = ""
            continue
        if role == "command":
            current_command = _command_name(token)
            _check_command_token(token, roots)
            continue
        if (
            role == "argument"
            and current_command in _TEXT_OUTPUT_COMMANDS
            and not _is_option_token(token)
            and not _SHELL_PATH_EXPANSION_RE.search(token)
        ):
            continue
        _check_strict_path_token(token, roots)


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
