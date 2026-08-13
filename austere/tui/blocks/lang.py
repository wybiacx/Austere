"""扩展名 → pygments lexer 的探测表（纯字符串函数，零依赖）。"""

from __future__ import annotations


def _guess_lang(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    lowered = name.lower()
    lowered_path = path.lower()

    if lowered in ("makefile", "gnumakefile") or lowered.endswith((".mk", ".mak")):
        return "make"
    if lowered in ("dockerfile", "containerfile") or lowered.endswith((".dockerfile",)):
        return "dockerfile"
    if lowered.endswith((".py", ".pyw")):
        return "python"
    if lowered.endswith((".c", ".h")):
        return "c"
    if lowered.endswith((".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx")):
        return "cpp"
    if lowered.endswith((".rs",)):
        return "rust"
    if lowered.endswith((".go",)):
        return "go"
    if lowered.endswith((".java",)):
        return "java"
    if lowered.endswith((".cs",)):
        return "csharp"
    if lowered.endswith((".js", ".mjs", ".cjs", ".jsx")):
        return "javascript"
    if lowered.endswith((".ts", ".tsx")):
        return "typescript"
    if lowered.endswith((".html", ".htm")):
        return "html"
    if lowered.endswith((".css",)):
        return "css"
    if lowered.endswith((".scss", ".sass")):
        return "scss"
    if lowered.endswith((".md", ".markdown")):
        return "markdown"
    if lowered.endswith((".json",)):
        return "json"
    if lowered.endswith((".yaml", ".yml")):
        return "yaml"
    if lowered.endswith((".sh", ".bash", ".zsh")):
        return "bash"
    if lowered.endswith((".toml",)):
        return "toml"
    if lowered.endswith((".sql",)):
        return "sql"
    if lowered.endswith((".xml", ".svg")):
        return "xml"
    if lowered.endswith((".rb",)):
        return "ruby"
    if lowered.endswith((".php",)):
        return "php"
    if lowered.endswith((".swift",)):
        return "swift"
    if lowered.endswith((".kt", ".kts")):
        return "kotlin"
    if lowered.endswith((".scala", ".sc")):
        return "scala"
    if lowered.endswith((".lua",)):
        return "lua"
    if lowered.endswith((".r",)):
        return "r"
    if lowered.endswith((".jl",)):
        return "julia"
    if lowered.endswith((".ex", ".exs")):
        return "elixir"
    if lowered.endswith((".erl", ".hrl")):
        return "erlang"
    if lowered.endswith((".dart",)):
        return "dart"
    if lowered.endswith((".pl", ".pm")):
        return "perl"
    if lowered.endswith((".m", ".mm")):
        return "objective-c"
    if lowered.endswith((".zig",)):
        return "zig"
    if lowered.endswith((".nim",)):
        return "nim"
    if lowered.endswith((".ini", ".cfg")):
        return "ini"
    if lowered.endswith((".properties",)):
        return "properties"
    if "nginx" in lowered_path and lowered.endswith(".conf"):
        return "nginx"
    return "text"
