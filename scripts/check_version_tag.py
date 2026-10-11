from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path

if __package__:
    from .project_version import validate_version
else:
    from project_version import validate_version

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify a release tag matches the packaged project version.")
    parser.add_argument("tag", help="Release tag, e.g. v0.8.261011 (a leading 'v' is optional).")
    args = parser.parse_args()

    try:
        packaged = _packaged_version()
        validate_version(packaged)
    except (OSError, ValueError, KeyError) as exc:
        print(f"invalid packaged version: {exc}", file=sys.stderr)
        return 1
    tag = args.tag.strip()
    # Tags use v<version>; a bare version is also accepted.
    normalized = tag[1:] if tag.startswith("v") else tag

    if not normalized:
        print("release tag is empty", file=sys.stderr)
        return 1

    if normalized != packaged:
        print(
            f"release tag {tag!r} does not match pyproject version {packaged!r}\n"
            f"  fix: run python scripts/project_version.py update before committing, or use tag v{packaged}",
            file=sys.stderr,
        )
        return 1

    print(f"release tag {tag} matches pyproject version {packaged}")
    return 0


def _packaged_version() -> str:
    with PYPROJECT.open("rb") as handle:
        data = tomllib.load(handle)
    return str(data["project"]["version"])


if __name__ == "__main__":
    raise SystemExit(main())
