"""快照生成 CLI。

用法（验收工作流见 doc/tui_contract.md §「验收：改 TUI 之后跑什么」）::

    uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-baseline-a
    # ……改动源码……
    uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-baseline-b
    diff -r /tmp/tui-baseline-a /tmp/tui-baseline-b

``diff -r`` 是验收命令本身，因此产物目录里的一切都必须只随渲染输出变化：

- manifest.json 只含场景数、几何、库版本、平台——刻意不含时间戳、临时路径，
  也不含 git 状态（commit/dirty 两次生成之间必变，写进产物会让「快照零差异」
  永不成立）；git 状态只打印到 stdout，由操作者自己记录。
- ``--out`` 必须是不存在或空的目录：复用旧目录会残留已删除/改名场景的陈旧
  产物，让 ``diff -r`` 的结论失真。
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from importlib import metadata
from pathlib import Path

from tests.helpers.tui_snapshot.harness import run_all
from tests.helpers.tui_snapshot.registry import all_scenarios

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _git_state() -> dict[str, object]:
    def _run(*args: str) -> str | None:
        try:
            return subprocess.run(
                ["git", *args], cwd=_REPO_ROOT, capture_output=True, text=True, check=True
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError, UnicodeDecodeError):
            return None

    commit = _run("rev-parse", "HEAD") or "unknown"
    status = _run("status", "--porcelain")
    return {"commit": commit, "dirty": None if status is None else bool(status)}


def _versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for package in ("rich", "prompt-toolkit", "pygments", "markdown-it-py"):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = "unknown"
    return versions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tests.helpers.tui_snapshot",
        description="生成 TUI 渲染快照基线（快照是可再生产物，不入库）。",
    )
    parser.add_argument("--out", help="输出目录（必填，除非 --list）；必须为全新/空目录，建议放在仓库之外，如 /tmp")
    parser.add_argument("--only", help="只跑一个 family 或场景名")
    parser.add_argument("--list", action="store_true", help="列出全部场景后退出")
    args = parser.parse_args(argv)

    scenarios = all_scenarios()
    if args.list:
        for entry in scenarios:
            print(f"{entry.key()}  [{entry.kind} {entry.width}x{entry.height}]")
        print(f"total: {len(scenarios)}")
        return 0
    if not args.out:
        parser.error("--out is required (or use --list)")

    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        print(
            f"refusing to write into non-empty directory: {out}\n"
            "use a fresh directory — stale artifacts from a previous generation would distort diff -r",
            file=sys.stderr,
        )
        return 2

    results = run_all(only=args.only)
    if not results:
        print(f"no scenario matches --only {args.only!r}", file=sys.stderr)
        return 1

    out.mkdir(parents=True, exist_ok=True)
    file_count = 0
    for key, artifacts in results.items():
        family_dir = out / key.split("/", 1)[0]
        family_dir.mkdir(parents=True, exist_ok=True)
        for filename, content in artifacts.items():
            (family_dir / filename).write_text(content, encoding="utf-8")
            file_count += 1

    # manifest 参与 diff -r 比对，因此只装与源码版本无关的运行数据；git 状态
    # 走 stdout（见模块 docstring）。
    manifest = {
        "scenario_count": len(results),
        "file_count": file_count,
        "default_geometry": {"width": 100, "height": 40},
        "platform": platform.system(),
        "versions": _versions(),
        "only": args.only,
    }
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    git = _git_state()
    dirty = " (working tree status unknown)" if git["dirty"] is None else " (dirty)" if git["dirty"] else ""
    print(f"wrote {file_count} artifacts for {len(results)} scenarios to {out}")
    print(f"source: commit {git['commit']}{dirty} — stdout only, not written into artifacts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
