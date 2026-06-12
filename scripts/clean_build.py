from __future__ import annotations

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIRS = (
    "build",
    "dist",
)
GENERATED_SUFFIXES = (
    ".so",
    ".pyd",
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean Austere build artifacts.")
    parser.add_argument("--dry-run", action="store_true", help="Print paths without deleting them.")
    parser.add_argument("--include-dist", action="store_true", help="Also remove dist/ release artifacts.")
    args = parser.parse_args()

    paths = _collect_paths(include_dist=args.include_dist)
    if not paths:
        print("nothing to clean")
        return 0

    for path in paths:
        rel = path.relative_to(ROOT)
        if args.dry_run:
            print(rel)
            continue
        _remove(path)
        print(f"removed {rel}")
    return 0


def _collect_paths(*, include_dist: bool) -> list[Path]:
    paths: list[Path] = []
    for name in DEFAULT_DIRS:
        if name == "dist" and not include_dist:
            continue
        path = ROOT / name
        if path.exists():
            paths.append(path)

    paths.extend(path for path in sorted(ROOT.glob("*.egg-info")) if path.exists())
    paths.extend(_generated_extensions())
    return _dedupe(paths)


def _generated_extensions() -> list[Path]:
    package_root = ROOT / "austere"
    paths: list[Path] = []
    for suffix in GENERATED_SUFFIXES:
        paths.extend(sorted(package_root.rglob(f"*{suffix}")))
    return paths


def _dedupe(paths: list[Path]) -> list[Path]:
    seen: set[Path] = set()
    deduped: list[Path] = []
    for path in paths:
        resolved = path.resolve(strict=False)
        if resolved in seen:
            continue
        seen.add(resolved)
        deduped.append(path)
    return deduped


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
