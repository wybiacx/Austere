"""Dynamic risk resolution for shell commands via prefix-based mapping.

This module implements a three-step validation pipeline that classifies shell
commands from a declared prefix. The prefix is a risk-classification hint, not
an approval bypass switch: high-risk prefixes still resolve to high-risk
levels and require approval under the default policy.
"""

from __future__ import annotations

import re
from typing import Any

from austere.core.tools.contracts.provider import RiskLevel

# ---------------------------------------------------------------------------
# Shell metacharacter detection
# ---------------------------------------------------------------------------

_SHELL_METACHAR_RE = re.compile(r"[;&|`$(){}\n><]")
_CMD_ENV_EXPANSION_RE = re.compile(
    r"%(?:~|[A-Za-z_][A-Za-z0-9_]*(?::[^%]*)?%|[0-9*])|![A-Za-z_][A-Za-z0-9_]*(?::[^!]*)?!"
)


def _is_simple_command(command: str) -> bool:
    """Return True if the command contains no shell metacharacters.

    Metacharacters: ; & | ` $ ( ) { } \\n > <, plus shell runtime
    variable expansion forms such as Windows cmd ``%VAR%`` and ``!VAR!``.

    Commands with metacharacters are structurally unsafe for risk downgrade
    because a simple prefix check cannot guarantee the entire command's
    behavior. Such commands retain their static default risk.
    """
    return _SHELL_METACHAR_RE.search(command) is None and _CMD_ENV_EXPANSION_RE.search(command) is None


def _prefix_matches_tokens(command: str, prefix: str) -> bool:
    """Return True if every token of *prefix* matches the corresponding
    token at the start of *command*.

    Tokens are whitespace-delimited.  This prevents ``git statusfoo``
    from matching prefix ``"git status"``.
    """
    cmd_tokens = _command_tokens(command)
    pfx_tokens = _command_tokens(prefix)
    if len(cmd_tokens) < len(pfx_tokens):
        return False
    return all(c == p for c, p in zip(cmd_tokens, pfx_tokens, strict=False))


def _command_tokens(command: str) -> list[str]:
    return command.strip().split()


# ---------------------------------------------------------------------------
# Prefix → risk mapping
# ---------------------------------------------------------------------------

PREFIX_RISK_MAP: dict[str, RiskLevel] = {
    # ── Python ──
    "pip show": RiskLevel.READS_FS,
    "python --version": RiskLevel.SAFE,
    "python -c": RiskLevel.RUNS_CODE,
    "pip install": RiskLevel.NETWORK,
    # ── Node ──
    "node --version": RiskLevel.SAFE,
    "npm list": RiskLevel.READS_FS,
    "npm --version": RiskLevel.SAFE,
    "npm install": RiskLevel.NETWORK,
    "npm test": RiskLevel.RUNS_CODE,
    # ── Docker ──
    "docker ps": RiskLevel.NETWORK,
    "docker images": RiskLevel.NETWORK,
    "docker info": RiskLevel.NETWORK,
    "docker --version": RiskLevel.SAFE,
    # ── File inspection ──
    # wc only reports counts, so even an out-of-workspace target leaks a size
    # rather than content. Content-reading readers (cat/rg/grep) stay out:
    # auto-approving them would bypass the filesystem tools' out-of-scope gate.
    "wc": RiskLevel.READS_FS,
    # ── System info ──
    "uname": RiskLevel.SAFE,
    "whoami": RiskLevel.SAFE,
    "pwd": RiskLevel.SAFE,
    "which": RiskLevel.SAFE,
    "echo": RiskLevel.SAFE,
}


def _resolve_pip_list(command: str, prefix: str) -> RiskLevel | None:
    tokens = _command_tokens(command)
    prefix_len = len(_command_tokens(prefix))
    args = tokens[prefix_len:]
    network_flags = {
        "--outdated",
        "-o",
        "--uptodate",
        "-u",
        "--index-url",
        "-i",
        "--extra-index-url",
        "--find-links",
        "-f",
    }
    for arg in args:
        name = arg.split("=", 1)[0]
        if name in network_flags or _pip_list_short_options_use_network(name):
            return RiskLevel.NETWORK
    return RiskLevel.READS_FS


def _pip_list_short_options_use_network(name: str) -> bool:
    if name.startswith("--") or not name.startswith("-") or name == "-":
        return False
    return bool({"o", "u", "i", "f"} & set(name[1:]))


PREFIX_RISK_RESOLVERS = {
    "pip list": _resolve_pip_list,
}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def resolve_command_risk(command: str, prefix: str | None) -> RiskLevel | None:
    """Resolve a dynamic risk level from a shell command and its declared prefix.

    Three-step validation pipeline:
    1. Prefix tokens must match the first N tokens of the command
    2. Command must contain no shell metacharacters
    3. Prefix must have a command-specific resolver or exist in PREFIX_RISK_MAP

    Returns None if any step fails — caller should fall back to the tool's
    static default risk.
    """
    if not prefix or not prefix.strip():
        return None
    if not command or not command.strip():
        return None

    cmd = command.strip()
    pfx = prefix.strip()

    # Step 1: shell-token-level prefix match
    if not _prefix_matches_tokens(cmd, pfx):
        return None

    # Step 2: structural safety
    if not _is_simple_command(cmd):
        return None

    # Step 3: command-specific resolver, then static lookup.
    resolver = PREFIX_RISK_RESOLVERS.get(pfx)
    if resolver is not None:
        return resolver(cmd, pfx)
    return PREFIX_RISK_MAP.get(pfx)


def resolve_bash_risk(arguments: dict[str, Any]) -> RiskLevel | None:
    """Adapter: extract command/prefix from bash/shell invocation arguments.

    A proactive sandbox escape (`sandbox=false`) removes physical confinement,
    so it is always DANGEROUS — manual approval in every mode but `auto`, and it
    is deliberately kept off the LLM safe-auto path (see the executor).
    """
    if "sandbox" in arguments:
        sandbox = arguments["sandbox"]
        if type(sandbox) is not bool or sandbox is False:
            return RiskLevel.DANGEROUS
    return resolve_command_risk(
        command=str(arguments.get("command", "")),
        prefix=arguments.get("prefix"),
    )
