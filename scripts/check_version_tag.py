from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify a release tag matches the packaged project version.")
    parser.add_argument("tag", help="Release tag, e.g. v0.6.0 (a leading 'v' is optional).")
    args = parser.parse_args()

    packaged = _packaged_version()
    tag = args.tag.strip()
    # 仓库的 tag 规范是 v<version>（v0.2.0 ... v0.6.0），裸版本号也接受。
    normalized = tag[1:] if tag.startswith("v") else tag

    if not normalized:
        print("release tag is empty", file=sys.stderr)
        return 1

    if normalized != packaged:
        print(
            f"release tag {tag!r} does not match pyproject version {packaged!r}\n"
            f"  fix: bump [project].version in pyproject.toml, or retag as v{packaged}",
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
