from __future__ import annotations

import os

from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider


def build_execution_provider(
    *,
    mode: str,
    workspace: list[str],
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    trust: bool = False,
) -> LocalToolProvider:
    if os.name == "nt":
        from austere.core.tools.execution.windows import WindowsExecutionToolset

        toolset = WindowsExecutionToolset(
            mode=mode,
            workspace=workspace,
            minimal_env=minimal_env,
            env_allow=env_allow,
            trust=trust,
        )
        provider = LocalToolProvider(provider_name="first_party")
        provider.register(
            "shell",
            "Execute a Windows shell command and capture stdout, stderr, and exit code.",
            _execution_schema(),
            toolset.shell,
            risk=RiskLevel.RUNS_CODE,
        )
        return provider

    from austere.core.tools.execution.posix import PosixExecutionToolset

    toolset = PosixExecutionToolset(
        mode=mode,
        workspace=workspace,
        minimal_env=minimal_env,
        env_allow=env_allow,
        trust=trust,
    )
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        "bash",
        "Execute a shell command and capture stdout, stderr, and exit code.",
        _execution_schema(),
        toolset.bash,
        risk=RiskLevel.RUNS_CODE,
    )
    return provider


def _execution_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "explanation": {
                "type": "string",
                "description": "One short sentence stating why this command is being run.",
            },
            "timeout": {"type": "integer"},
        },
        "required": ["command", "explanation"],
    }
