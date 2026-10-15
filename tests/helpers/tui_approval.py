from __future__ import annotations

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.preview import ToolPreview
from austere.core.tools.contracts.provider import RiskLevel, RiskReason, RiskResolution
from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter


def _frontend(remember_bash_prefix_callback=None) -> TerminalAdapter:
    return TerminalAdapter(PolicySet(), remember_bash_prefix_callback=remember_bash_prefix_callback)


def _invocation(tool_name: str = "run_bash", arguments=None) -> ToolInvocation:
    return ToolInvocation(
        tool_name=tool_name,
        arguments=arguments or {"command": "echo hi"},
        run_id="run-1",
        node_id="tools",
    )


class _TtyStdin:
    def isatty(self) -> bool:
        return True


def outside_approval_cases() -> dict[str, ToolInvocation]:
    path = "/outside/project/config.toml"
    cases = {
        "read": ("read_file", {"file_path": path, "offset": 3, "limit": 20}),
        "read-resolved": (
            "read_file",
            # An absolute request that resolves elsewhere (a symlinked tree): a
            # relative one would display against the snapshot's random temp root.
            {"file_path": "/outside/linked/configuration/development/services/project/config.toml"},
        ),
        "list": ("list_directory", {"path": "/outside/project", "depth": 2}),
        "find": ("find_files", {"path": "/outside/project", "include": "**/*.py", "exclude": "tests/**"}),
        "search": ("rg", {"path": "/outside/project", "pattern": "timeout|retry", "context_lines": 2}),
        "info": ("file_info", {"file_path": path}),
        "git-status": ("git_status", {"repo_path": "/outside/project"}),
        "git-log": ("git_log", {"repo_path": "/outside/project", "ref": "main", "max_count": 5}),
        "git-diff": (
            "git_diff",
            {"repo_path": "/outside/project", "from_ref": "HEAD~1", "to_ref": "HEAD", "path": "src/app.py"},
        ),
        "git-show": ("git_show", {"repo_path": "/outside/project", "ref": "HEAD", "path": "src/app.py"}),
        "git-refs": ("git_refs", {"repo_path": "/outside/project", "ref_type": "branches", "remote": True}),
        "write-create": ("write_file", {"file_path": path, "content": "[server]\nport = 9090\n"}),
        "write-overwrite": ("write_file", {"file_path": path, "content": "[server]\nport = 9090\n"}),
        "update": ("update_file", {"file_path": path, "old_string": "8080", "new_string": "9090"}),
        "update-long": (
            "update_file",
            {"file_path": path, "old_string": "8080", "new_string": "9090", "replace_all": True},
        ),
    }
    diff = f"--- {path}\n+++ {path}\n@@ -1,2 +1,2 @@\n [server]\n-port = 8080\n+port = 9090\n"
    invocations = {}
    for key, (name, arguments) in cases.items():
        target = arguments.get("file_path") or arguments.get("repo_path") or arguments["path"]
        if key == "read-resolved":
            target = "/outside/shared/configuration/development/services/project/config.toml"
        preview = None
        if key == "write-create":
            preview = ToolPreview(tool=name, path=path, kind="create", content=arguments["content"])
        elif key == "write-overwrite":
            preview = ToolPreview(tool=name, path=path, kind="overwrite", diff=diff)
        elif key == "update":
            preview = ToolPreview(tool=name, path=path, kind="diff", diff=diff, match_count=1)
        elif key == "update-long":
            long_diff = f"--- {path}\n+++ {path}\n@@ -1,80 +1,80 @@\n" + "".join(
                f"-port_{index} = 8080\n+port_{index} = 9090\n" for index in range(80)
            )
            preview = ToolPreview(tool=name, path=path, kind="diff", diff=long_diff, match_count=80)
        invocations[key] = ToolInvocation(
            name,
            arguments,
            "run-1",
            "tools",
            risk=RiskLevel.DANGEROUS,
            risk_resolution=RiskResolution(RiskLevel.DANGEROUS, RiskReason.OUTSIDE_WORKSPACE, target),
            preview=preview,
        )
    return invocations
