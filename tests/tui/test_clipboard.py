"""Platform-dispatched clipboard reading (tui/clipboard.py), subprocess mocked."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from austere.tui import clipboard as clip

PNG_BYTES = b"\x89PNG\r\n\x1a\nfake"
PNG_HEX = PNG_BYTES.hex().upper()


class _FakeRun:
    """subprocess.run stub keyed by the executable + salient args."""

    def __init__(self, responses):
        # responses: list of (predicate(args) -> bool, returncode, stdout|Exception)
        self.responses = responses
        self.calls: list[list[str]] = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        for predicate, returncode, stdout in self.responses:
            if predicate(args):
                if isinstance(stdout, Exception):
                    raise stdout
                return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=b"")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")


def _patch_run(monkeypatch, fake: _FakeRun) -> None:
    monkeypatch.setattr(clip.subprocess, "run", fake)


# ── macOS ────────────────────────────────────────────────────────────────────


def test_macos_reads_png_bitmap(monkeypatch):
    fake = _FakeRun([(lambda a: "PNGf" in a[-1], 0, f"«data PNGf{PNG_HEX}»".encode())])
    _patch_run(monkeypatch, fake)

    content = clip._read_macos()

    assert content.kind == "image"
    assert content.data == PNG_BYTES
    assert content.mime_type == "image/png"


def test_macos_falls_back_to_file_url(monkeypatch, tmp_path):
    shot = tmp_path / "shot.png"
    shot.write_bytes(PNG_BYTES)
    fake = _FakeRun(
        [
            (lambda a: "PNGf" in a[-1], 1, b""),
            (lambda a: "furl" in a[-1], 0, f"{shot}\n".encode()),
        ]
    )
    _patch_run(monkeypatch, fake)

    content = clip._read_macos()

    assert content.kind == "file"
    assert content.path == str(shot)


def test_macos_text_coerced_to_bogus_furl_stays_text(monkeypatch):
    # AppleScript coerces a plain-text clipboard to «class furl», yielding a
    # path that does not exist — that must fall through to the text branch.
    fake = _FakeRun(
        [
            (lambda a: "PNGf" in a[-1], 1, b""),
            (lambda a: "furl" in a[-1], 0, b"/ments()\n"),
            (lambda a: a[0] == "pbpaste", 0, b"ingest_user_attachments()"),
        ]
    )
    _patch_run(monkeypatch, fake)

    content = clip._read_macos()

    assert content.kind == "text"
    assert content.text == "ingest_user_attachments()"


def test_macos_falls_back_to_text(monkeypatch):
    fake = _FakeRun(
        [
            (lambda a: "PNGf" in a[-1], 1, b""),
            (lambda a: "furl" in a[-1], 1, b""),
            (lambda a: a[0] == "pbpaste", 0, "剪贴板文字".encode()),
        ]
    )
    _patch_run(monkeypatch, fake)

    content = clip._read_macos()

    assert content.kind == "text"
    assert content.text == "剪贴板文字"


def test_macos_empty_clipboard(monkeypatch):
    fake = _FakeRun([])
    _patch_run(monkeypatch, fake)

    assert clip._read_macos().kind == "empty"


def test_parse_applescript_hex_data_rejects_garbage():
    assert clip._parse_applescript_hex_data("not data") is None
    assert clip._parse_applescript_hex_data("«data PNGf»") is None
    assert clip._parse_applescript_hex_data("«data PNGfZZZZ»") is None


# ── Linux ────────────────────────────────────────────────────────────────────


def test_wayland_reads_png_when_type_advertised(monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    fake = _FakeRun(
        [
            (lambda a: a[:2] == ["wl-paste", "--list-types"], 0, b"image/png\ntext/plain\n"),
            (lambda a: a == ["wl-paste", "--type", "image/png"], 0, PNG_BYTES),
        ]
    )
    _patch_run(monkeypatch, fake)

    content = clip._read_linux()

    assert content.kind == "image"
    assert content.data == PNG_BYTES


def test_wayland_uri_list_becomes_file(monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    fake = _FakeRun(
        [
            (lambda a: a[:2] == ["wl-paste", "--list-types"], 0, b"text/uri-list\n"),
            (
                lambda a: a == ["wl-paste", "--type", "text/uri-list"],
                0,
                b"# comment\nfile:///home/user/My%20Shot.png\n",
            ),
        ]
    )
    _patch_run(monkeypatch, fake)

    content = clip._read_linux()

    assert content.kind == "file"
    assert content.path == "/home/user/My Shot.png"


def test_x11_reads_png_via_xclip(monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    fake = _FakeRun(
        [
            (lambda a: "TARGETS" in a, 0, b"image/png\nUTF8_STRING\n"),
            (lambda a: "image/png" in a and "-o" in a, 0, PNG_BYTES),
        ]
    )
    _patch_run(monkeypatch, fake)

    content = clip._read_linux()

    assert content.kind == "image"
    assert content.data == PNG_BYTES


def test_x11_falls_back_to_text(monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    fake = _FakeRun(
        [
            (lambda a: "TARGETS" in a, 0, b"UTF8_STRING\n"),
            (lambda a: a == ["xclip", "-selection", "clipboard", "-o"], 0, b"plain text"),
        ]
    )
    _patch_run(monkeypatch, fake)

    content = clip._read_linux()

    assert content.kind == "text"
    assert content.text == "plain text"


def test_linux_missing_utilities_is_empty(monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    fake = _FakeRun([(lambda a: True, 0, FileNotFoundError("xclip not installed"))])
    _patch_run(monkeypatch, fake)

    assert clip._read_linux().kind == "empty"


# ── Windows ──────────────────────────────────────────────────────────────────


def test_windows_image_roundtrips_through_temp_file(monkeypatch):
    def fake_run(args, **kwargs):
        Path(kwargs["env"]["AUSTERE_CLIP_OUT"]).write_bytes(PNG_BYTES)
        return SimpleNamespace(returncode=0, stdout=b"IMAGE\n", stderr=b"")

    monkeypatch.setattr(clip.subprocess, "run", fake_run)

    content = clip._read_windows()

    assert content.kind == "image"
    assert content.data == PNG_BYTES
    assert content.mime_type == "image/png"


def test_windows_file_drop_list(monkeypatch):
    monkeypatch.setattr(
        clip.subprocess,
        "run",
        lambda args, **kwargs: SimpleNamespace(returncode=0, stdout=b"FILE:C:\\shots\\img.png\n", stderr=b""),
    )

    content = clip._read_windows()

    assert content.kind == "file"
    assert content.path == "C:\\shots\\img.png"


def test_windows_script_forces_utf8_stdout():
    # Windows PowerShell redirects stdout in the OEM codepage by default; the
    # script must force UTF-8 or non-ASCII paths/text arrive garbled.
    assert "[Console]::OutputEncoding" in clip._WINDOWS_SCRIPT
    assert "UTF8" in clip._WINDOWS_SCRIPT
    # The encoding preamble must run before strict error mode.
    assert clip._WINDOWS_SCRIPT.strip().startswith("try { [Console]::OutputEncoding")


def test_windows_non_ascii_file_path_survives(monkeypatch):
    stdout = "FILE:C:\\Users\\张三\\截图.png\n".encode()
    monkeypatch.setattr(
        clip.subprocess,
        "run",
        lambda args, **kwargs: SimpleNamespace(returncode=0, stdout=stdout, stderr=b""),
    )

    content = clip._read_windows()

    assert content.kind == "file"
    assert content.path == "C:\\Users\\张三\\截图.png"


def test_windows_text(monkeypatch):
    monkeypatch.setattr(
        clip.subprocess,
        "run",
        lambda args, **kwargs: SimpleNamespace(returncode=0, stdout="TEXT:你好".encode(), stderr=b""),
    )

    content = clip._read_windows()

    assert content.kind == "text"
    assert content.text == "你好"


# ── dispatch / hardening ─────────────────────────────────────────────────────


def test_read_clipboard_never_raises(monkeypatch):
    def explode(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="osascript", timeout=5)

    monkeypatch.setattr(clip.subprocess, "run", explode)

    assert clip.read_clipboard().kind == "empty"


def test_read_clipboard_unknown_platform_is_empty(monkeypatch):
    monkeypatch.setattr(clip.sys, "platform", "sunos5")

    assert clip.read_clipboard().kind == "empty"
