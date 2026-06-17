from __future__ import annotations

import multiprocessing
import os
from pathlib import Path

from Cython.Build import cythonize
from Cython.Compiler import Options
from setuptools import setup
from setuptools.command.build_py import build_py

_NPROC = max(1, multiprocessing.cpu_count())
_BUILD_CYTHON = os.environ.get("AUSTERE_BUILD_CYTHON", "").strip() == "1"

COMPILED_PATTERNS = (
    "austere/core/**/*.py",
    "austere/api/**/*.py",
    "austere/app/**/*.py",
    "austere/tui/**/*.py",
    "austere/logging.py",
)

# 处于 COMPILED_PATTERNS glob 范围内，但因运行时需求必须保留为 .py 的文件。
# 当前仅有 MCP stdio 入口点：这些模块会被 subprocess 以 `python -m` 方式启动，
# Cython .so 模块虽然可 import，但不能作为 `python -m` 的直接入口。
#
# 注意：`austere/__init__.py` 和 `austere/__main__.py` 不在任何 COMPILED_PATTERNS
# glob 范围内（它们位于 `austere/` 顶层，不在 `austere/core/`、`austere/api/` 等
# 子目录下），天然就是 .py，不需要在此列举。
#
# 所有子包 `__init__.py` 通过 `should_compile()` 中的 `path.name == "__init__.py"`
# 规则全局排除，不在此按路径枚举。
COMPILE_EXCLUDED_FILES = {
    "austere/core/mcp/servers/bash_server.py",
    "austere/core/mcp/servers/filesystem_server.py",
    "austere/core/mcp/servers/safe_server.py",
    "austere/core/mcp/servers/shell_server.py",
}

Options.docstrings = False


def _normalized(path: Path) -> str:
    return path.as_posix()


def should_compile(path: Path) -> bool:
    # 所有 __init__.py 保留为纯 Python，确保 mypy / IDE / 调试工具
    # 能正确识别包结构，也便于线上 emergency-patch。
    if path.name == "__init__.py":
        return False
    if _normalized(path) in COMPILE_EXCLUDED_FILES:
        return False
    return True


def compiled_sources() -> list[str]:
    sources: list[str] = []
    seen: set[str] = set()
    for pattern in COMPILED_PATTERNS:
        for path in sorted(Path(".").glob(pattern)):
            if path.is_file() and should_compile(path):
                source = _normalized(path)
                if source not in seen:
                    sources.append(source)
                    seen.add(source)
    return sources


if _BUILD_CYTHON:
    COMPILED_SOURCES = compiled_sources()
    os.environ.setdefault("MAKEFLAGS", f"-j{_NPROC}")
else:
    COMPILED_SOURCES = []
COMPILED_MODULES = {
    Path(source).with_suffix("").as_posix().replace("/", ".")
    for source in COMPILED_SOURCES
}


class BuildPyWithoutCompiledSources(build_py):
    def find_package_modules(self, package, package_dir):
        modules = super().find_package_modules(package, package_dir)
        return [
            item
            for item in modules
            if f"{item[0]}.{item[1]}" not in COMPILED_MODULES
        ]


if _BUILD_CYTHON:
    ext_modules = cythonize(
        COMPILED_SOURCES,
        compiler_directives={
            "language_level": "3",
            "embedsignature": False,
            "binding": False,
            "emit_code_comments": False,
        },
        annotate=False,
        build_dir="build/cython",
        nthreads=_NPROC,
    )
else:
    ext_modules = []

setup(
    ext_modules=ext_modules,
    cmdclass={"build_py": BuildPyWithoutCompiledSources},
)
