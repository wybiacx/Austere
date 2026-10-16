from __future__ import annotations

import argparse
import sys
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

MAX_METADATA_BYTES = 6_000
FORBIDDEN_METADATA_TERMS = (
    "DEEPSEEK_API_KEY",
    "OPENROUTER_API_KEY",
    "LOCAL_BASE_URL",
    "MCP_FS_TOKEN",
    "MCP_BASH_TOKEN",
    "Runtime Contracts",
    "Architecture Rules",
    "Build And Release",
    "rollback checkpoints",
)
COMPILED_PREFIXES = (
    "austere/core/",
    "austere/api/",
    "austere/app/",
    "austere/tui/",
    "austere/host/",
)
COMPILED_EXACT = {
    "austere/logging.py",
}
# wheel 中预期保留为 .py 的特定入口文件（精确路径，非 __init__.py 通配）。
# 所有 __init__.py 通过 _is_init_py() 豁免 leaked-source 检查，不需在此枚举。
KEPT_ENTRY_FILES: set[str] = {
    "austere/host/__main__.py",
    "austere/core/tools/implementations/shell/windows_bootstrap.py",
}
REQUIRED_PYTHON_FILES = (
    "austere/__init__.py",
    "austere/__main__.py",
    "austere/logging.py",
    "austere/api/client.py",
    "austere/app/cli.py",
    "austere/app/factory.py",
    "austere/tui/stream/tool_output.py",
    "austere/core/prompts/presets.py",
    "austere/host/server.py",
    "austere/host/session.py",
)
# 内置 skill 与角色以 package-data 形式发布；防止资源静默丢失。
REQUIRED_DATA_FILES = (
    "austere/host/protocol.ts",
    "austere/core/skills/builtin/minimax-tts/SKILL.md",
    "austere/core/skills/builtin/minimax-tts/scripts/synthesize.py",
    "austere/core/skills/builtin/minimax-tts/references/voices.md",
    "austere/core/skills/builtin/chrome-screenshot/SKILL.md",
    "austere/core/skills/builtin/chrome-screenshot/scripts/screenshot.py",
    "austere/core/skills/builtin/code-review/SKILL.md",
    "austere/core/skills/builtin/skill-creator/SKILL.md",
    "austere/core/skills/builtin/skill-installer/SKILL.md",
    "austere/core/prompts/builtin/security.md",
    "austere/core/prompts/builtin/intelligence.md",
    "austere/core/skills/builtin/research-graph/SKILL.md",
    "austere/core/skills/builtin/research-graph/references/model.md",
    "austere/core/skills/builtin/research-graph/references/causal.md",
    "austere/core/skills/builtin/research-graph/references/examples.md",
    "austere/core/skills/builtin/research-graph/references/reading.md",
    "austere/core/skills/builtin/research-graph/scripts/research.py",
    *(
        f"austere/core/skills/builtin/research-graph/scripts/research_graph/{name}.py"
        for name in (
            "__init__",
            "errors",
            "help",
            "model",
            "operations",
            "projection",
            "query",
            "render",
            "schema",
            "store",
            "versions",
            "investigation",
            "expressions",
            "solver",
            "answers",
        )
    ),
    *(
        f"austere/core/skills/builtin/research-graph/scripts/research_graph/viewer/{name}"
        for name in ("index.html", "style.css", "app.js")
    ),
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate Austere wheel contents.")
    parser.add_argument("--pure-python", action="store_true", help="Require a portable pure Python wheel.")
    parser.add_argument("paths", nargs="+", help="Wheel files or directories containing wheels.")
    args = parser.parse_args()

    wheels = _collect_wheels(args.paths)
    if not wheels:
        print("no wheel files found", file=sys.stderr)
        return 1

    failed = False
    for wheel in wheels:
        errors = _validate_wheel(wheel, pure_python=args.pure_python)
        if errors:
            failed = True
            print(f"{wheel}:", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
    return 1 if failed else 0


def _collect_wheels(paths: list[str]) -> list[Path]:
    wheels: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            wheels.extend(sorted(path.glob("*.whl")))
        elif path.suffix == ".whl":
            wheels.append(path)
    return wheels


def _validate_wheel(wheel: Path, *, pure_python: bool = False) -> list[str]:
    errors: list[str] = []
    name = wheel.name
    if pure_python:
        if not name.endswith("-py3-none-any.whl"):
            errors.append("expected a pure Python py3-none-any wheel")
    elif "py3-none-any" in name:
        errors.append("wheel is pure Python py3-none-any")
    if not name.endswith(".whl"):
        errors.append("file does not use .whl suffix")

    with ZipFile(wheel) as archive:
        names = set(archive.namelist())

    leaked_sources = sorted(
        name
        for name in names
        if name.endswith(".py")
        and name not in KEPT_ENTRY_FILES
        and not _is_init_py(name)
        and not _is_skill_script(name)
        and (_is_compiled_source_path(name) or name in COMPILED_EXACT)
    )
    if not pure_python and leaked_sources:
        errors.append("compiled source files are present: " + ", ".join(leaked_sources[:10]))

    compiled_extensions = [
        name
        for name in names
        if name.endswith((".so", ".pyd"))
        and (name.startswith(COMPILED_PREFIXES) or name.startswith("austere/logging."))
    ]
    if pure_python:
        native_files = sorted(name for name in names if name.endswith((".so", ".pyd", ".dll", ".dylib")))
        if native_files:
            errors.append("native binaries are present in pure Python wheel: " + ", ".join(native_files[:10]))
        missing_python = sorted(path for path in REQUIRED_PYTHON_FILES if path not in names)
        if missing_python:
            errors.append("required Python modules are missing: " + ", ".join(missing_python))
        wheel_metadata = sorted(name for name in names if name.endswith(".dist-info/WHEEL"))
        if len(wheel_metadata) != 1:
            errors.append("expected exactly one wheel WHEEL file")
        else:
            with ZipFile(wheel) as archive:
                headers = BytesParser().parsebytes(archive.read(wheel_metadata[0]))
            if headers.get_all("Root-Is-Purelib") != ["true"]:
                errors.append("pure Python wheel must declare Root-Is-Purelib: true")
            if headers.get_all("Tag") != ["py3-none-any"]:
                errors.append("pure Python wheel must declare only Tag: py3-none-any")
    elif not compiled_extensions:
        errors.append("no compiled Austere extension modules found")

    missing_keep_files = sorted(path for path in KEPT_ENTRY_FILES if path not in names)
    if missing_keep_files:
        errors.append("required Python entry files are missing: " + ", ".join(missing_keep_files))

    missing_data_files = sorted(path for path in REQUIRED_DATA_FILES if path not in names)
    if missing_data_files:
        errors.append("required built-in data files are missing: " + ", ".join(missing_data_files))

    metadata_files = sorted(name for name in names if name.endswith(".dist-info/METADATA"))
    if len(metadata_files) != 1:
        errors.append("expected exactly one wheel METADATA file")
    else:
        with ZipFile(wheel) as archive:
            metadata = archive.read(metadata_files[0])
        if len(metadata) > MAX_METADATA_BYTES:
            errors.append(f"wheel METADATA is too large: {len(metadata)} bytes")
        metadata_text = metadata.decode("utf-8", errors="replace")
        leaked_terms = [term for term in FORBIDDEN_METADATA_TERMS if term in metadata_text]
        if leaked_terms:
            errors.append("wheel METADATA contains internal/sensitive terms: " + ", ".join(leaked_terms))

    return errors


def _is_compiled_source_path(path: str) -> bool:
    return path.startswith(COMPILED_PREFIXES)


def _is_skill_script(path: str) -> bool:
    parts = Path(path).parts
    return len(parts) > 6 and parts[:4] == ("austere", "core", "skills", "builtin") and parts[5] == "scripts"


def _is_init_py(path: str) -> bool:
    """Return True for package __init__ markers, which we keep as plain .py."""
    return Path(path).name == "__init__.py"


if __name__ == "__main__":
    raise SystemExit(main())
