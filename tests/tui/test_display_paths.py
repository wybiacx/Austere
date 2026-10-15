"""Path display (layout/paths.py, D53): relative inside the first workspace
root, absolute everywhere else, resource URIs untouched."""

from __future__ import annotations

import pytest

from austere.tui.layout import display_path, display_path_arguments, set_display_workspace_root
from austere.tui.tools import ToolRenderContext


@pytest.fixture
def root():
    set_display_workspace_root("/ws/proj")
    return "/ws/proj"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("/ws/proj/src/a.py", "src/a.py"),
        ("/ws/proj", "."),
        ("/ws/proj/", "."),
        ("src/a.py", "src/a.py"),
        ("./src/a.py", "src/a.py"),
        (".", "."),
        ("/ws/proj/../proj/b.py", "b.py"),
        ("../other/x.py", "/ws/other/x.py"),
        ("/ws/proj2/a.py", "/ws/proj2/a.py"),
        ("/tmp/austere_tool_test/sample.txt", "/tmp/austere_tool_test/sample.txt"),
        ("austere://memory/global/preferences.md", "austere://memory/global/preferences.md"),
        ("", ""),
    ],
)
def test_display_path_is_relative_only_inside_the_first_root(root, value, expected):
    assert display_path(value) == expected
    # Idempotent: a displayed path displays as itself.
    assert display_path(display_path(value)) == expected


def test_home_paths_outside_the_workspace_stay_absolute(root, monkeypatch):
    monkeypatch.setattr("austere.tui.layout.paths.os_path.expanduser", lambda value: value.replace("~", "/home/me", 1))
    assert display_path("/home/me/.config/foo.toml") == "/home/me/.config/foo.toml"
    assert display_path("~/.config/foo.toml") == "/home/me/.config/foo.toml"


def test_unset_root_falls_back_to_cwd(monkeypatch):
    set_display_workspace_root(None)
    monkeypatch.setattr("austere.tui.layout.paths.os.getcwd", lambda: "/repo")
    assert display_path("/repo/src/a.py") == "src/a.py"
    assert display_path("/elsewhere/a.py") == "/elsewhere/a.py"


def test_only_the_declared_arguments_are_rewritten(root):
    arguments = {"file_path": "/ws/proj/a.py", "repo_path": "/ws/proj", "path": "/ws/proj", "content": "/ws/proj/a.py"}
    assert display_path_arguments(arguments, ("file_path", "repo_path")) == {
        "file_path": "a.py",
        "repo_path": ".",
        "path": "/ws/proj",
        "content": "/ws/proj/a.py",
    }
    assert arguments["file_path"] == "/ws/proj/a.py"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # `..` after a caller-supplied component may follow a symlink: kept.
        ("link/../config", "link/../config"),
        ("/ws/proj/link/../config", "link/../config"),
        ("/ws/a/../b", "/ws/a/../b"),
        # `..` stepping back through the (resolved) root prefix is real.
        ("../x", "/ws/x"),
        ("../../x", "/x"),
        ("/ws/proj/../x", "/ws/x"),
        ("/../x", "/x"),
        # POSIX keeps an implementation-defined `//` anchor.
        ("//server/share/x", "//server/share/x"),
    ],
)
def test_dotdot_only_collapses_through_the_trusted_root(root, value, expected):
    assert display_path(value) == expected


def test_a_symlinked_dotdot_never_displays_another_file(tmp_path, create_symlink):
    import os

    workspace = tmp_path / "ws"
    (workspace / "sub" / "deep").mkdir(parents=True)
    create_symlink(workspace / "link", workspace / "sub" / "deep", target_is_directory=True)
    real_root = os.path.realpath(workspace)
    set_display_workspace_root(real_root)
    requested = "link/../config"
    shown = display_path(requested)
    actual = os.path.realpath(os.path.join(real_root, requested))
    # Whatever is shown must name the file the tool writes when read against the root.
    assert os.path.realpath(os.path.join(real_root, shown)) == actual
    assert actual == os.path.join(real_root, "sub", "config")


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr("austere.tui.layout.paths.os.sep", "\\")
    monkeypatch.setattr("austere.tui.layout.paths.os.altsep", "/")
    set_display_workspace_root(r"C:\repo")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (r"\\server\share\config.toml", "//server/share/config.toml"),
        ("//server/share/dir/../config.toml", "//server/share/dir/../config.toml"),
        (r"\\server\share\..\x", "//server/share/x"),
        (r"C:\repo\src\a.py", "src/a.py"),
        (r"C:\other\a.py", "C:/other/a.py"),
        (r"C:foo\bar.txt", "C:foo/bar.txt"),
        (r"\rooted\x.txt", "/rooted/x.txt"),
    ],
    ids=["unc", "unc-dotdot-literal", "unc-dotdot-at-share", "in-root", "other-drive", "drive-relative", "rooted"],
)
def test_windows_anchors_survive(windows, value, expected):
    assert display_path(value) == expected


def test_a_unc_workspace_root_relativizes_and_keeps_its_share(monkeypatch, windows):
    set_display_workspace_root(r"\\server\share\repo")
    assert display_path(r"\\server\share\repo\src\a.py") == "src/a.py"
    assert display_path(r"..\..\x") == "//server/share/x"


def test_render_context_displays_paths_by_the_rule(root):
    ctx = ToolRenderContext(name="read_file", arguments={"file_path": "/ws/proj/src/a.py", "offset": 3})
    assert ctx.arguments_for_display == {"file_path": "src/a.py", "offset": 3}
    mapped = ToolRenderContext(
        name="read_file",
        arguments={"file_path": "/runs/r1/out.txt"},
        display_arguments={"file_path": "austere://tool-output/out.txt"},
    )
    assert mapped.arguments_for_display == {"file_path": "austere://tool-output/out.txt"}
    # The persisted payload is not touched; only its display is.
    assert ctx.arguments["file_path"] == "/ws/proj/src/a.py"


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        # Not filesystem paths: a JSON key path, an MCP route, a repo-relative pathspec.
        ("json_parse", {"text": "{}", "path": "/ws/proj"}, {"text": "{}", "path": "/ws/proj"}),
        ("mcp_lookup", {"path": "/api//users"}, {"path": "/api//users"}),
        (
            "git_diff",
            {"repo_path": "/ws/proj", "path": "/ws/proj/a.py"},
            {"repo_path": ".", "path": "/ws/proj/a.py"},
        ),
        # Declared filesystem paths.
        ("list_directory", {"path": "/ws/proj/src"}, {"path": "src"}),
        ("rg", {"path": "/ws/proj", "pattern": "x"}, {"path": ".", "pattern": "x"}),
        ("write_file", {"file_path": "/ws/proj/a.py", "content": "c"}, {"file_path": "a.py", "content": "c"}),
    ],
)
def test_only_tools_that_declare_path_arguments_are_rewritten(root, name, arguments, expected):
    assert ToolRenderContext(name=name, arguments=arguments).arguments_for_display == expected
