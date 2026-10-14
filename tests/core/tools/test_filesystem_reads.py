from __future__ import annotations

import json

import pytest

from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.filesystem.reads import file_info, list_directory, read_file
from austere.core.tools.implementations.filesystem.state import configure


def _use_host_workspace(tmp_path, *, vision_capability=None) -> None:
    configure(mode="host", workspace=[str(tmp_path)], vision_capability=vision_capability)


def _png_bytes(width: int = 2, height: int = 3, payload: bytes = b"") -> bytes:
    ihdr = width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x06\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0d" + b"IHDR" + ihdr + payload


def _gif_bytes(width: int = 4, height: int = 5) -> bytes:
    return b"GIF89a" + width.to_bytes(2, "little") + height.to_bytes(2, "little") + b"\x00\x00\x00"


def _jpeg_bytes(width: int = 6, height: int = 7) -> bytes:
    sof = b"\xff\xc0" + (11).to_bytes(2, "big") + b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big")
    return b"\xff\xd8" + sof + b"\x03\x00\x00\x00"


def _jpeg_bytes_with_fill_padding(width: int = 6, height: int = 7) -> bytes:
    # Any number of 0xFF fill bytes may pad a marker (T.81 B.1.1.2): FF FF C0
    # must parse as fill + SOF0, not derail the scan past the marker.
    sof = b"\xff\xff\xc0" + (11).to_bytes(2, "big") + b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big")
    return b"\xff\xd8" + sof + b"\x03\x00\x00\x00"


def _webp_bytes(width: int = 8, height: int = 9) -> bytes:
    body = b"WEBPVP8X" + (10).to_bytes(4, "little")
    body += b"\x00\x00\x00\x00" + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def test_read_file_returns_numbered_lines_with_offset_and_limit(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")

    assert read_file(str(target), offset=2, limit=1) == "2\ttwo"


def test_read_file_resolves_relative_plain_paths_against_workspace(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello", encoding="utf-8")

    assert read_file("note.txt") == "1\thello"


def test_read_file_reports_decode_failure(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "data.bin"
    target.write_bytes(b"\xff")

    result = read_file(str(target))

    assert "cannot decode" in result
    assert "UTF-8" in result


def test_read_file_image_with_open_gate_returns_image_tool_result(tmp_path):
    _use_host_workspace(tmp_path, vision_capability=lambda: True)
    data = _png_bytes(width=1024, height=768)
    target = tmp_path / "shot.png"
    target.write_bytes(data)

    result = read_file(str(target))

    assert isinstance(result, ToolResult)
    assert result.status == "ok"
    assert "image/png" in result.text
    assert "1024x768" in result.text
    [artifact] = result.artifacts
    assert artifact.kind == "image"
    assert artifact.mime_type == "image/png"
    assert artifact.content == data
    assert artifact.metadata["source"] == "read_file"
    assert artifact.metadata["local_path"] == str(target)
    assert artifact.metadata["size_bytes"] == len(data)
    assert artifact.metadata["width"] == 1024
    assert artifact.metadata["height"] == 768
    assert result.display_metadata["image"] == {
        "mime_type": "image/png",
        "size_bytes": len(data),
        "width": 1024,
        "height": 768,
    }


def test_read_file_image_without_gate_returns_runtime_metadata_text(tmp_path):
    # Structurally unwired (subagent runtimes, embedder opt-out): the text
    # must NOT suggest setting.json — no configuration can open this gate,
    # and an explorer would relay the false advice to the parent and user.
    _use_host_workspace(tmp_path)
    target = tmp_path / "shot.png"
    target.write_bytes(_png_bytes(width=2, height=3))

    result = read_file(str(target))

    assert isinstance(result, str)
    assert "not available in this runtime" in result
    assert "image/png" in result
    assert "2x3" in result
    assert "setting.json" not in result


def test_read_file_image_with_closed_gate_hints_at_settings(tmp_path):
    # Wired but reporting no vision (e.g. DeepSeek's unset capability): the
    # setting.json hint is actionable here and stays — but phrased as
    # something to RELAY, never as an instruction the model should execute
    # against an out-of-workspace file.
    _use_host_workspace(tmp_path, vision_capability=lambda: False)
    target = tmp_path / "shot.png"
    target.write_bytes(_png_bytes(width=2, height=3))

    result = read_file(str(target))

    assert isinstance(result, str)
    assert "vision disabled" in result
    assert "settings file" in result
    assert "tell the user" in result


def test_read_file_image_gate_failure_fails_closed(tmp_path, caplog, monkeypatch):
    import austere.core.tools.implementations.filesystem.reads as reads_module

    def broken_gate() -> bool:
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(reads_module, "_WARNED_PROBE_FAILURE", False)
    _use_host_workspace(tmp_path, vision_capability=broken_gate)
    target = tmp_path / "shot.png"
    target.write_bytes(_png_bytes())

    with caplog.at_level("WARNING", logger="austere.core.tools.implementations.filesystem.reads"):
        result = read_file(str(target))
        repeat = read_file(str(target))

    assert isinstance(result, str)
    assert "vision disabled" in result
    assert "vision disabled" in repeat
    # Fail-closed but never silent — and never flooding: a persistently
    # broken probe fails on every image read, so the first failure warns and
    # repeats drop to debug.
    warnings = [record for record in caplog.records if "vision capability probe failed" in record.message]
    assert len(warnings) == 1


def test_read_file_image_over_attachment_limit_errors(tmp_path, monkeypatch):
    import austere.core.llm.attachment_limits as attachment_limits

    monkeypatch.setattr(attachment_limits, "MAX_IMAGE_ATTACHMENT_BYTES", 16)
    _use_host_workspace(tmp_path, vision_capability=lambda: True)
    target = tmp_path / "big.png"
    target.write_bytes(_png_bytes(payload=b"\x00" * 64))

    result = read_file(str(target))

    assert isinstance(result, str)
    assert result.startswith("Error: image file exceeds")


def test_read_file_sniffs_content_not_extension(tmp_path):
    _use_host_workspace(tmp_path, vision_capability=lambda: True)
    disguised_image = tmp_path / "notes.txt"
    disguised_image.write_bytes(_png_bytes())
    disguised_text = tmp_path / "fake.png"
    disguised_text.write_text("just text\n", encoding="utf-8")

    assert isinstance(read_file(str(disguised_image)), ToolResult)
    assert read_file(str(disguised_text)) == "1\tjust text"


def test_read_file_image_ignores_offset_and_limit_with_note(tmp_path):
    _use_host_workspace(tmp_path, vision_capability=lambda: True)
    target = tmp_path / "shot.png"
    target.write_bytes(_png_bytes())

    result = read_file(str(target), offset=5, limit=10)

    assert isinstance(result, ToolResult)
    assert "offset/limit do not apply to image content" in result.text

    plain = read_file(str(target))
    assert isinstance(plain, ToolResult)
    assert "offset/limit" not in plain.text


@pytest.mark.parametrize(
    ("build", "mime", "dims"),
    [
        (_png_bytes, "image/png", "2x3"),
        (_gif_bytes, "image/gif", "4x5"),
        (_jpeg_bytes, "image/jpeg", "6x7"),
        (_jpeg_bytes_with_fill_padding, "image/jpeg", "6x7"),
        (_webp_bytes, "image/webp", "8x9"),
    ],
)
def test_read_file_image_formats_and_dimensions(tmp_path, build, mime, dims):
    _use_host_workspace(tmp_path, vision_capability=lambda: True)
    target = tmp_path / "img.bin"
    target.write_bytes(build())

    result = read_file(str(target))

    assert isinstance(result, ToolResult)
    assert mime in result.text
    assert dims in result.text
    assert result.artifacts[0].mime_type == mime


def test_list_directory_depth_does_not_follow_symlink_outside_workspace(tmp_path):
    _use_host_workspace(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}_outside"
    outside.mkdir()
    try:
        (outside / "outside_secret.txt").write_text("secret", encoding="utf-8")
        (tmp_path / "inside.txt").write_text("ok", encoding="utf-8")
        try:
            (tmp_path / "link_out").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows symlink creation requires Developer Mode or elevated privileges")
            raise

        result = list_directory(".", depth=3)

        assert result.startswith(str(tmp_path))
        assert "inside.txt" in result
        assert "link_out@" in result
        assert "outside_secret.txt" not in result
    finally:
        for child in outside.iterdir():
            child.unlink()
        outside.rmdir()


def test_list_directory_depth_includes_nested_paths(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / ".git" / "gk").mkdir(parents=True)
    (tmp_path / ".git" / "gk" / "config").write_text("nested", encoding="utf-8")
    (tmp_path / "config").write_text("root", encoding="utf-8")

    result = list_directory(".", depth=3)

    assert result.startswith(str(tmp_path))
    assert "|-- .git/" in result
    assert "|   `-- gk/" in result
    assert "|       `-- config" in result
    assert "`-- config" in result


def test_list_directory_returns_compact_tree(tmp_path):
    _use_host_workspace(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "README.md").write_text("hello", encoding="utf-8")

    result = list_directory(".")

    lines = result.splitlines()
    assert lines[0] == str(tmp_path)
    assert lines[1] == "|-- src/"
    assert lines[2] == "`-- README.md"


def test_list_directory_rejects_depth_outside_allowed_range(tmp_path):
    _use_host_workspace(tmp_path)

    assert list_directory(".", depth=0) == "Error: depth must be between 1 and 3"
    assert list_directory(".", depth=4) == "Error: depth must be between 1 and 3"


def test_file_info_returns_metadata_json(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello", encoding="utf-8")

    info = json.loads(file_info(str(target)))

    assert info["path"] == str(target)
    assert info["exists"] is True
    assert info["type"] == "file"
    assert info["size"] == 5
    assert "modified" in info
    assert "accessed" in info


def test_read_file_ascii_image_magic_in_utf8_text_stays_on_text_path(tmp_path):
    # "GIF89a" and "RIFF....WEBP" are pure ASCII and can legitimately start a
    # text document; the sniff requires binary corroboration for them, so a
    # clean-UTF-8 file keeps its numbered text output even with the gate open.
    _use_host_workspace(tmp_path, vision_capability=lambda: True)
    gif_doc = tmp_path / "gif-notes.md"
    gif_doc.write_text("GIF89a is a legacy image format.\nStill common.\n", encoding="utf-8")
    webp_doc = tmp_path / "webp-notes.md"
    webp_doc.write_text("RIFFxxxxWEBP header explained here.\n", encoding="utf-8")

    assert read_file(str(gif_doc)) == "1\tGIF89a is a legacy image format.\n2\tStill common."
    assert read_file(str(webp_doc)) == "1\tRIFFxxxxWEBP header explained here."
