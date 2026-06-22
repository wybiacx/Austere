from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from austere.core.resources.memory import DEFAULT_PROJECT_MEMORY_INDEX


def _is_default_project_skeleton(path: Path) -> bool:
    if not path.is_dir():
        return False
    files = [child for child in path.rglob("*") if child.is_file()]
    index = path / "index.md"
    if files != [index]:
        return False
    try:
        return index.read_text(encoding="utf-8") == DEFAULT_PROJECT_MEMORY_INDEX
    except OSError:
        return False


def _candidate_dirs(root: Path) -> list[Path]:
    projects = root.expanduser() / "projects"
    if not projects.is_dir():
        return []
    return sorted(path for path in projects.iterdir() if _is_default_project_skeleton(path))


def main() -> None:
    parser = argparse.ArgumentParser(description="Preview or remove empty Austere project memory skeletons.")
    parser.add_argument(
        "--memory-root",
        type=Path,
        default=Path.home() / ".austere" / "memory",
        help="Austere memory root (default: ~/.austere/memory)",
    )
    parser.add_argument("--apply", action="store_true", help="Delete matching skeleton directories")
    args = parser.parse_args()

    candidates = _candidate_dirs(args.memory_root)
    action = "delete" if args.apply else "would delete"
    for path in candidates:
        print(f"{action}: {path}")
        if args.apply:
            shutil.rmtree(path)
    print(f"{len(candidates)} skeleton project memory directories matched.")
    if not args.apply:
        print("Dry run only. Re-run with --apply to delete these directories.")


if __name__ == "__main__":
    main()
