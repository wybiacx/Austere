from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = Path("dist")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and validate Austere platform wheels.")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Wheel output directory.")
    parser.add_argument("--skip-clean", action="store_true", help="Do not clean build artifacts before building.")
    parser.add_argument("--skip-check", action="store_true", help="Do not validate built wheel contents.")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    if not args.skip_clean:
        clean_args = [sys.executable, "scripts/clean_build.py"]
        if out_dir == DEFAULT_OUT_DIR:
            clean_args.append("--include-dist")
        _run(clean_args)

    _run(["uv", "build", "--wheel", "--out-dir", str(out_dir)])

    if not args.skip_check:
        _run([sys.executable, "scripts/check_platform_wheel.py", str(out_dir)])
    return 0


def _run(command: list[str]) -> None:
    env = os.environ.copy()
    env.setdefault("UV_CACHE_DIR", ".cache/uv")
    env["AUSTERE_BUILD_CYTHON"] = "1"
    print("+ " + " ".join(command))
    subprocess.run(command, cwd=ROOT, env=env, check=True)


if __name__ == "__main__":
    raise SystemExit(main())
