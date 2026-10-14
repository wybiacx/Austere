from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = Path("dist")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and validate Austere wheels (pure Python by default).")
    parser.add_argument("--cython", action="store_true", help="Compile a platform-specific wheel with Cython.")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Wheel output directory.")
    parser.add_argument("--skip-clean", action="store_true", help="Do not clean build artifacts before building.")
    parser.add_argument(
        "--skip-check",
        action="store_true",
        help="Skip wheel content validation; installed-wheel runtime checks still run.",
    )
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    if not args.skip_clean:
        clean_args = [sys.executable, "scripts/clean_build.py"]
        if out_dir == DEFAULT_OUT_DIR:
            clean_args.append("--include-dist")
        _run(clean_args)

    # An isolated output directory prevents validating an older wheel from a
    # previous build; publish this invocation's artifact only after it passes.
    with TemporaryDirectory(prefix="austere-wheel-") as directory:
        staging = Path(directory)
        wheel_dir = staging / "wheel"
        _run(
            ["uv", "build", "--wheel", "--python", sys.executable, "--out-dir", str(wheel_dir)],
            cython=args.cython,
        )
        wheels = sorted(wheel_dir.glob("*.whl"))
        if len(wheels) != 1:
            raise RuntimeError(f"expected one built wheel, found {len(wheels)}")
        wheel = wheels[0]
        mode_args = [] if args.cython else ["--pure-python"]
        if not args.skip_check:
            _run([sys.executable, "scripts/check_platform_wheel.py", str(wheel), *mode_args])
        _check_runtime(wheel, staging / "venv", pure_python=not args.cython)
        destination = ROOT / out_dir
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copy2(wheel, destination / wheel.name)
        print(f"Validated wheel: {destination / wheel.name}")
    return 0


def _check_runtime(wheel: Path, environment: Path, *, pure_python: bool) -> None:
    _run(["uv", "venv", "--no-project", "--python", sys.executable, str(environment)])
    python = environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    _run(["uv", "pip", "install", "--python", str(python), str(wheel)])
    mode_args = ["--pure-python"] if pure_python else []
    _run([str(python), "-I", str(ROOT / "scripts/check_wheel_runtime.py"), *mode_args])


def _run(command: list[str], *, cython: bool = False) -> None:
    env = os.environ.copy()
    env.setdefault("UV_CACHE_DIR", ".cache/uv")
    env["AUSTERE_BUILD_CYTHON"] = "1" if cython else "0"
    print("+ " + " ".join(command), flush=True)
    subprocess.run(command, cwd=ROOT, env=env, check=True)


if __name__ == "__main__":
    raise SystemExit(main())
