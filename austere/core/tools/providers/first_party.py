from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from austere.core.resources import AustereResourceResolver
from austere.core.tools.execution import build_execution_provider
from austere.core.tools.filesystem import build_filesystem_provider
from austere.core.tools.git import build_git_provider
from austere.core.tools.providers.base import ToolProvider
from austere.core.tools.providers.composite import CompositeToolProvider
from austere.core.tools.safe_tools import build_safe_tools_provider
from austere.core.tools.user_question import build_user_question_provider


@dataclass(frozen=True)
class FirstPartyToolConfig:
    tool_mode: str = "host"
    workspace: list[str] = field(default_factory=list)
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)
    trust: bool = False
    readonly_roots_provider: Callable[[], list[str]] | None = None
    resource_resolver: AustereResourceResolver | None = None


def build_first_party_provider(config: FirstPartyToolConfig) -> CompositeToolProvider:
    providers: list[ToolProvider] = [
        build_user_question_provider(),
        build_safe_tools_provider(),
        build_filesystem_provider(
            mode=config.tool_mode,
            workspace=config.workspace,
            readonly_roots_provider=config.readonly_roots_provider,
            resource_resolver=config.resource_resolver,
        ),
        build_execution_provider(
            mode=config.tool_mode,
            workspace=config.workspace,
            minimal_env=config.minimal_env,
            env_allow=config.env_allow,
            trust=config.trust,
        ),
        build_git_provider(workspace=config.workspace),
    ]
    return CompositeToolProvider(providers)
