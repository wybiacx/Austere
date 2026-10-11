from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Beijing uses UTC+8; a fixed offset also works without a system timezone database.
BEIJING = timezone(timedelta(hours=8), name="Beijing")
VERSION_PATTERN = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def read_version(root: Path) -> str:
    with (root / "pyproject.toml").open("rb") as handle:
        version = tomllib.load(handle)["project"]["version"]
    if not isinstance(version, str):
        raise ValueError("[project].version must be a string")
    return version


def version_parts(version: str) -> tuple[str, str, str]:
    match = VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise ValueError(
            f"invalid project version {version!r}: expected three numeric components without leading zeros"
        )
    return match[1], match[2], match[3]


def validate_version(version: str) -> None:
    _major, _minor, stamp = version_parts(version)
    if len(stamp) != 6:
        raise ValueError(f"invalid project version {version!r}: expected major.minor.YYMMDD")
    try:
        # Parse explicitly: strptime's %y switches centuries at 69.
        date(2000 + int(stamp[:2]), int(stamp[2:4]), int(stamp[4:]))
    except ValueError as exc:
        raise ValueError(f"invalid date in project version {version!r}") from exc


def beijing_version(version: str, *, now: datetime | None = None) -> str:
    major, minor, _stamp = version_parts(version)
    instant = now if now is not None else datetime.now(BEIJING)
    if instant.utcoffset() is None:
        raise ValueError("version generation requires a timezone-aware datetime")
    today = instant.astimezone(BEIJING).date()
    # Six digits must remain a canonical Python numeric version component.
    if not 2010 <= today.year <= 2099:
        raise ValueError("YYMMDD versions support years 2010 through 2099")
    return f"{major}.{minor}.{today:%y%m%d}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Maintain major.minor.YYMMDD versions using the Beijing date.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "update", help="Keep major/minor and update pyproject.toml and uv.lock without syncing the venv."
    )
    check = commands.add_parser("check", help="Validate the stored version without changing files.")
    check.add_argument("--today", action="store_true", help="Also require today's Beijing date before committing.")
    args = parser.parse_args(argv)

    try:
        current = read_version(ROOT)
        if args.command == "check":
            validate_version(current)
            if args.today and current != (expected := beijing_version(current)):
                raise ValueError(
                    f"project version {current} must be {expected}; run python scripts/project_version.py update"
                )
            print(f"project version {current} is valid" + (" for today in Beijing" if args.today else ""))
            return 0

        updated = beijing_version(current)
        if tuple(map(int, version_parts(updated))) < tuple(map(int, version_parts(current))):
            raise ValueError(f"refusing to move project version backwards from {current} to {updated}")
        # uv owns TOML edits and lock synchronization; do not upgrade dependencies.
        subprocess.run(["uv", "version", updated, "--no-sync"], cwd=ROOT, check=True)
        return 0
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"version check/update failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
