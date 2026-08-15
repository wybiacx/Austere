"""Platform-dispatched clipboard reading (tui/clipboard.py), subprocess mocked."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from austere.tui import clipboard as clip
from austere.tui.clipboard import ClipboardContent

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


def _out_path_from_script(args) -> str:
    # The output path is baked into the script as `$out = '<path>'`.
    script = args[-1]
    match = re.search(r"\$out = '(.*?)'\n", script)
    assert match, script
    return match.group(1).replace("''", "'")


def test_windows_image_roundtrips_through_temp_file(monkeypatch):
    def fake_run(args, **kwargs):
        Path(_out_path_from_script(args)).write_bytes(PNG_BYTES)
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
    script = clip._powershell_script("C:\\out.png")
    assert "[Console]::OutputEncoding" in script
    assert "UTF8" in script
    # The output path is baked in, then the encoding preamble runs before strict
    # error mode.
    assert script.startswith("$out = 'C:\\out.png'\n")
    assert "$ErrorActionPreference" in script
    assert script.index("[Console]::OutputEncoding") < script.index("$ErrorActionPreference")


def test_windows_script_prefers_raw_png_then_bitmap_fallbacks():
    script = clip._powershell_script("C:\\out.png")

    raw_png = script.index("GetDataPresent('PNG')")
    drawing_bitmap = script.index("'System.Drawing.Bitmap'")
    winforms_image = script.index("[System.Windows.Forms.Clipboard]::GetImage()")
    wpf_image = script.index("if (Save-ClipboardWpfImage)")
    files = script.index("[System.Windows.Forms.Clipboard]::GetFileDropList()")
    text = script.index("[System.Windows.Forms.Clipboard]::GetText()")

    assert raw_png < drawing_bitmap < winforms_image < wpf_image < files < text
    assert "[System.IO.File]::WriteAllBytes" in script
    assert "PngBitmapEncoder" in script
    assert "Test-ClipboardImageFile" in script
    assert "Length -gt 0" in script


def test_windows_script_keeps_trying_after_one_image_format_fails():
    script = clip._powershell_script("C:\\out.png")

    assert "function Save-ClipboardPngBytes" in script
    assert "function Save-ClipboardDrawingImage" in script
    assert "function Save-ClipboardWpfImage" in script
    # Conversion helpers catch their own format-specific failures instead of the
    # top-level strict error mode aborting file/text fallback.
    assert script.count("Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue") == 3
    assert script.count("return $false") >= 6


def _replace_script(script: str, old: str, new: str) -> str:
    assert old in script
    return script.replace(old, new, 1)


def _run_powershell_script(script: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", script],
        capture_output=True,
        timeout=15,
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell clipboard control-flow test")
@pytest.mark.parametrize(
    ("failing_read", "other_read"),
    [
        (
            "$dataObject = [System.Windows.Forms.Clipboard]::GetDataObject()",
            "$img = [System.Windows.Forms.Clipboard]::GetImage()",
        ),
        (
            "$img = [System.Windows.Forms.Clipboard]::GetImage()",
            "$dataObject = [System.Windows.Forms.Clipboard]::GetDataObject()",
        ),
    ],
)
def test_windows_winforms_image_read_failure_reaches_wpf_fallback(failing_read, other_read):
    script = clip._powershell_script("C:\\out.png")
    script = _replace_script(script, failing_read, "throw 'forced WinForms image read failure'")
    script = _replace_script(script, other_read, f"{other_read.split(' = ', 1)[0]} = $null")
    script = _replace_script(script, "if (Save-ClipboardWpfImage) {", "if ($true) {")

    completed = _run_powershell_script(script)

    assert completed.returncode == 0, completed.stderr.decode(errors="replace")
    assert completed.stdout.decode("utf-8-sig").strip() == "IMAGE"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell clipboard control-flow test")
def test_windows_file_read_failure_still_reaches_text_fallback():
    script = clip._powershell_script("C:\\out.png")
    script = _replace_script(
        script,
        "$dataObject = [System.Windows.Forms.Clipboard]::GetDataObject()",
        "$dataObject = $null",
    )
    script = _replace_script(script, "$img = [System.Windows.Forms.Clipboard]::GetImage()", "$img = $null")
    script = _replace_script(script, "if (Save-ClipboardWpfImage) {", "if ($false) {")
    script = _replace_script(
        script,
        "$files = [System.Windows.Forms.Clipboard]::GetFileDropList()",
        "throw 'forced file-list read failure'",
    )
    script = _replace_script(script, "$text = [System.Windows.Forms.Clipboard]::GetText()", "$text = 'fallback text'")

    completed = _run_powershell_script(script)

    assert completed.returncode == 0, completed.stderr.decode(errors="replace")
    assert completed.stdout.decode("utf-8-sig").strip() == "TEXT:fallback text"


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


# ── WSL (Windows interop) ────────────────────────────────────────────────────


def test_is_wsl_detects_env(monkeypatch):
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    assert clip._is_wsl() is True


def test_is_wsl_detects_proc_version(monkeypatch, tmp_path):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    proc = tmp_path / "version"
    proc.write_text("Linux version 5.15.0-microsoft-standard-WSL2")
    real_open = open
    monkeypatch.setattr(
        "builtins.open",
        lambda path, *a, **k: real_open(proc, *a, **k) if path == "/proc/version" else real_open(path, *a, **k),
    )
    assert clip._is_wsl() is True


def test_is_wsl_false_on_plain_linux(monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.delenv("WSL_INTEROP", raising=False)

    def boom(path, *a, **k):
        raise OSError("no /proc/version")

    monkeypatch.setattr("builtins.open", boom)
    assert clip._is_wsl() is False


def test_read_wsl_image_via_interop(monkeypatch):
    def fake_run(args, **kwargs):
        if args[0] == "wslpath" and args[1] == "-w":
            # Identity translation so the baked path == the Linux temp path the
            # fake PowerShell writes to (and Python later reads).
            return SimpleNamespace(returncode=0, stdout=(args[2] + "\n").encode(), stderr=b"")
        if args[0] == "powershell.exe":
            Path(_out_path_from_script(args)).write_bytes(PNG_BYTES)
            return SimpleNamespace(returncode=0, stdout=b"IMAGE\n", stderr=b"")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")

    monkeypatch.setattr(clip.subprocess, "run", fake_run)

    content = clip._read_wsl()

    assert content.kind == "image"
    assert content.data == PNG_BYTES


def test_read_wsl_file_translates_to_linux_path(monkeypatch):
    def fake_run(args, **kwargs):
        if args[0] == "wslpath" and args[1] == "-w":
            return SimpleNamespace(returncode=0, stdout=(args[2] + "\n").encode(), stderr=b"")
        if args[0] == "powershell.exe":
            return SimpleNamespace(returncode=0, stdout=b"FILE:C:\\shots\\img.png\n", stderr=b"")
        if args[0] == "wslpath" and args[1] == "-u":
            assert args[2] == "C:\\shots\\img.png"
            return SimpleNamespace(returncode=0, stdout=b"/mnt/c/shots/img.png\n", stderr=b"")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")

    monkeypatch.setattr(clip.subprocess, "run", fake_run)

    content = clip._read_wsl()

    assert content.kind == "file"
    assert content.path == "/mnt/c/shots/img.png"


def test_read_clipboard_routes_wsl_before_native_linux(monkeypatch):
    monkeypatch.setattr(clip.sys, "platform", "linux")
    monkeypatch.setattr(clip, "_is_wsl", lambda: True)
    monkeypatch.setattr(
        clip, "_read_wsl", lambda: ClipboardContent(kind="image", data=PNG_BYTES, mime_type="image/png")
    )

    def _fail_native() -> ClipboardContent:
        pytest.fail("native linux path must not run when WSL interop wins")

    monkeypatch.setattr(clip, "_read_linux", _fail_native)

    content = clip.read_clipboard()

    assert content.kind == "image"


def test_read_clipboard_wsl_empty_falls_back_to_native_linux(monkeypatch):
    monkeypatch.setattr(clip.sys, "platform", "linux")
    monkeypatch.setattr(clip, "_is_wsl", lambda: True)
    monkeypatch.setattr(clip, "_read_wsl", lambda: ClipboardContent(kind="empty"))
    monkeypatch.setattr(clip, "_read_linux", lambda: ClipboardContent(kind="text", text="wslg text"))

    content = clip.read_clipboard()

    assert content.kind == "text"
    assert content.text == "wslg text"


# ── dispatch / hardening ─────────────────────────────────────────────────────


def test_read_clipboard_never_raises(monkeypatch):
    def explode(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="osascript", timeout=5)

    monkeypatch.setattr(clip.subprocess, "run", explode)

    assert clip.read_clipboard().kind == "empty"


def test_read_clipboard_unknown_platform_is_empty(monkeypatch):
    monkeypatch.setattr(clip.sys, "platform", "sunos5")

    assert clip.read_clipboard().kind == "empty"
