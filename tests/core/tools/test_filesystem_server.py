from __future__ import annotations

from austere.core.tools.implementations.filesystem import toolset as filesystem_server


def test_toolset_module_keeps_public_facade_functions(tmp_path):
    filesystem_server.configure(mode="host", workspace=[str(tmp_path)])
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")

    assert filesystem_server.read_file(str(target)) == "1\thello"
    assert "note.txt" in filesystem_server.list_directory(".")
    assert "Successfully updated" in filesystem_server.update_file(str(target), "hello", "hi").text
    assert filesystem_server.read_file(str(target)) == "1\thi"


def test_filesystem_toolset_binds_per_provider_state(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "note.txt").write_text("first\n", encoding="utf-8")
    (second / "note.txt").write_text("second\n", encoding="utf-8")

    first_toolset = filesystem_server.FilesystemToolset(mode="host", workspace=[str(first)])
    second_toolset = filesystem_server.FilesystemToolset(mode="host", workspace=[str(second)])

    assert first_toolset.read_file(str(first / "note.txt")) == "1\tfirst"
    assert second_toolset.read_file(str(second / "note.txt")) == "1\tsecond"
    # Per-provider state binds each toolset's workspace root: a relative path
    # resolves against that toolset's own workspace. (Out-of-scope reads are now
    # allowed, so a cross-workspace absolute read no longer errors — step 2.)
    assert first_toolset.read_file("note.txt") == "1\tfirst"
    assert second_toolset.read_file("note.txt") == "1\tsecond"
