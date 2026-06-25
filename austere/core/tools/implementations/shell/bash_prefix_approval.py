from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from austere.core.tools.flow.policy import PolicyDecision, PolicyRule, PolicySet

BASH_APPROVAL_PREFIX_RULE_NAME = "project_bash_prefix_auto_approve"
BASH_APPROVAL_PREFIX_FILE = "bash_approval_prefixes.local.json"
BASH_APPROVAL_CANCEL_REASON = "user canceled tool approval"

_EXECUTION_TOOL_NAMES = frozenset({"bash", "shell"})
_SHELL_WORD_BOUNDARY_CHARS = frozenset(";&|(){}\n<>")


@dataclass(frozen=True)
class BashApprovalPrefix:
    pattern: str
    tools: tuple[str, ...] = ("bash", "shell")
    enabled: bool = True


class BashApprovalPrefixStore:
    def __init__(self, workspace: str | Path):
        self.workspace = Path(workspace).expanduser().resolve(strict=False)
        self.path = self.workspace / ".austere" / BASH_APPROVAL_PREFIX_FILE
        self.last_error: str = ""

    def load(self) -> list[BashApprovalPrefix]:
        self.last_error = ""
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.last_error = f"Cannot load bash approval prefixes: {exc}"
            return []
        if not isinstance(raw, dict) or raw.get("version") != 1:
            self.last_error = f"Cannot load bash approval prefixes: unsupported format in {self.path}"
            return []
        prefixes = raw.get("prefixes", [])
        if not isinstance(prefixes, list):
            self.last_error = "Cannot load bash approval prefixes: 'prefixes' must be a list"
            return []
        loaded: list[BashApprovalPrefix] = []
        for item in prefixes:
            if not isinstance(item, dict):
                continue
            pattern = item.get("pattern")
            if not isinstance(pattern, str) or not pattern.strip():
                continue
            tools = item.get("tools", ["bash", "shell"])
            if not isinstance(tools, list):
                tools = ["bash", "shell"]
            tool_names = tuple(str(tool) for tool in tools if str(tool) in _EXECUTION_TOOL_NAMES)
            if not tool_names:
                continue
            loaded.append(
                BashApprovalPrefix(
                    pattern=_normalize_pattern(pattern),
                    tools=tool_names,
                    enabled=bool(item.get("enabled", True)),
                )
            )
        return loaded

    def add(self, pattern: str, tools: tuple[str, ...] = ("bash", "shell")) -> str:
        normalized = _normalize_pattern(pattern)
        if not normalized.endswith(" *"):
            raise ValueError("bash approval prefix patterns must end with ' *'")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = self._load_for_write()
        prefixes = data.setdefault("prefixes", [])
        if not isinstance(prefixes, list):
            raise ValueError("'prefixes' must be a list")
        allowed_tools = [tool for tool in tools if tool in _EXECUTION_TOOL_NAMES]
        if not allowed_tools:
            raise ValueError("bash approval prefix must apply to bash or shell")
        for item in prefixes:
            if not isinstance(item, dict):
                continue
            if _normalize_pattern(str(item.get("pattern", ""))) == normalized:
                item["pattern"] = normalized
                item["tools"] = allowed_tools
                item["enabled"] = True
                self._write(data)
                return normalized
        prefixes.append({"pattern": normalized, "tools": allowed_tools, "enabled": True})
        self._write(data)
        return normalized

    def matches(self, tool_name: str, arguments: dict[str, Any]) -> str | None:
        for prefix in self.load():
            if prefix.enabled and prefix_matches_invocation(prefix, tool_name, arguments):
                return prefix.pattern
        return None

    def install_into_policy(self, policy: PolicySet) -> None:
        existing = [rule for rule in policy.rules if rule.name != BASH_APPROVAL_PREFIX_RULE_NAME]
        allow_rules = [_policy_rule_for_prefix(prefix) for prefix in self.load() if prefix.enabled]
        deny_rules = [rule for rule in existing if rule.decision == PolicyDecision.DENY]
        non_deny_rules = [rule for rule in existing if rule.decision != PolicyDecision.DENY]
        policy.rules = deny_rules + allow_rules + non_deny_rules

    def _load_for_write(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "prefixes": []}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Cannot update bash approval prefixes: invalid JSON in {self.path}") from exc
        except OSError as exc:
            raise ValueError(f"Cannot update bash approval prefixes: {exc}") from exc
        if not isinstance(raw, dict) or raw.get("version") != 1:
            raise ValueError(f"Cannot update bash approval prefixes: unsupported format in {self.path}")
        return raw

    def _write(self, data: dict[str, Any]) -> None:
        self.path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def derive_bash_approval_pattern(arguments: dict[str, Any]) -> str:
    command = str(arguments.get("command") or "").strip()
    if not command:
        raise ValueError("Cannot derive bash approval prefix from an empty command")

    prefix = str(arguments.get("prefix") or "").strip()
    if prefix:
        if not _prefix_matches_tokens(command, prefix):
            raise ValueError("Cannot derive bash approval prefix from a prefix that does not match the command")
        return _normalize_pattern(f"{_approval_base_from_tokens(prefix.split())} *")

    tokens = _initial_shell_words(command)
    if not tokens:
        raise ValueError("Cannot derive bash approval prefix from an empty command")
    return _normalize_pattern(f"{_approval_base_from_tokens(tokens)} *")


def prefix_matches_invocation(prefix: BashApprovalPrefix, tool_name: str, arguments: dict[str, Any]) -> bool:
    if tool_name not in prefix.tools:
        return False
    base = _pattern_base(prefix.pattern)
    if base is None:
        return False

    command = str(arguments.get("command") or "").strip()
    if not command:
        return False

    return _prefix_matches_tokens(command, base)


def _approval_base_from_tokens(tokens: list[str]) -> str:
    if not tokens:
        raise ValueError("Cannot derive bash approval prefix from an empty command")
    if len(tokens) >= 2:
        return " ".join(tokens[:2])
    return tokens[0]


def _policy_rule_for_prefix(prefix: BashApprovalPrefix) -> PolicyRule:
    return PolicyRule(
        decision=PolicyDecision.ALLOW,
        tool_names=frozenset(prefix.tools),
        name=BASH_APPROVAL_PREFIX_RULE_NAME,
        reason=f"Project bash approval prefix matched: {prefix.pattern}",
        argument_matcher=lambda inv, prefix=prefix: prefix_matches_invocation(
            prefix,
            inv.tool_name,
            inv.arguments,
        ),
        metadata={
            "bash_approval_prefix": prefix.pattern,
            "policy_source": "project_bash_approval_prefixes",
        },
    )


def _normalize_pattern(pattern: str) -> str:
    return " ".join(pattern.strip().split())


def _pattern_base(pattern: str) -> str | None:
    normalized = _normalize_pattern(pattern)
    if not normalized.endswith(" *"):
        return None
    base = normalized[:-2].strip()
    return base or None


def _prefix_matches_tokens(command: str, prefix: str) -> bool:
    cmd_tokens = _initial_shell_words(command)
    pfx_tokens = prefix.strip().split()
    if len(cmd_tokens) < len(pfx_tokens):
        return False
    return all(c == p for c, p in zip(cmd_tokens, pfx_tokens, strict=False))


def _initial_shell_words(command: str) -> list[str]:
    words: list[str] = []
    length = len(command)
    index = 0
    while index < length:
        while index < length and command[index].isspace():
            index += 1
        if index >= length or command[index] in _SHELL_WORD_BOUNDARY_CHARS:
            break
        start = index
        while index < length and not command[index].isspace() and command[index] not in _SHELL_WORD_BOUNDARY_CHARS:
            index += 1
        word = command[start:index]
        if word:
            words.append(word)
    return words
