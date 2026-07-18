"""OS clipboard reading for the TUI input box (Ctrl+V image attachments).

Synchronous, zero-dependency, platform-dispatched. Callers wrap
``read_clipboard()`` in ``asyncio.to_thread`` — every backend shells out to an
OS utility (osascript / wl-paste / xclip / powershell) with a short timeout and
degrades to an empty result on any failure; this module never raises.

Priority is uniform across platforms: image bitmap > file reference > text.
Bitmaps are always requested as PNG, so ``ClipboardContent.mime_type`` is
``image/png`` whenever ``kind == "image"``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlparse

_SUBPROCESS_TIMEOUT_SECONDS = 5.0

ClipboardKind = Literal["image", "file", "text", "empty"]

EMPTY_CLIPBOARD_HINT = "clipboard has no image, file, or text"


@dataclass(frozen=True)
class ClipboardContent:
    kind: ClipboardKind
    data: bytes | None = None  # kind == "image"
    mime_type: str = ""  # image/png for bitmaps
    path: str = ""  # kind == "file"
    text: str = ""  # kind == "text"


_EMPTY = ClipboardContent(kind="empty")


def read_clipboard() -> ClipboardContent:
    """Read the OS clipboard, preferring an image, then a file, then text."""
    try:
        if sys.platform == "darwin":
            return _read_macos()
        if sys.platform.startswith("linux"):
            return _read_linux()
        if sys.platform in ("win32", "cygwin"):
            return _read_windows()
    except Exception:
        pass
    return _EMPTY


def _run(args: list[str]) -> bytes | None:
    """Run a clipboard utility; None on any failure (missing binary, timeout, rc≠0)."""
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


# ── macOS ────────────────────────────────────────────────────────────────────


def _read_macos() -> ClipboardContent:
    image = _macos_png_data()
    if image is not None:
        return ClipboardContent(kind="image", data=image, mime_type="image/png")
    path = _macos_file_url_path()
    # AppleScript happily coerces a plain-text clipboard to «class furl»,
    # producing a bogus path — only trust it when the file actually exists.
    if path and Path(path).is_file():
        return ClipboardContent(kind="file", path=path)
    text = _run(["pbpaste"])
    if text:
        decoded = text.decode("utf-8", errors="replace")
        if decoded:
            return ClipboardContent(kind="text", text=decoded)
    return _EMPTY


def _macos_png_data() -> bytes | None:
    out = _run(["osascript", "-e", "the clipboard as «class PNGf»"])
    if out is None:
        return None
    return _parse_applescript_hex_data(out.decode("utf-8", errors="replace"))


def _parse_applescript_hex_data(raw: str) -> bytes | None:
    # osascript prints binary clipboard data as `«data PNGf89504E47...»`.
    raw = raw.strip()
    start = raw.find("«data ")
    if start < 0:
        return None
    end = raw.find("»", start)
    if end < 0:
        return None
    payload = raw[start + len("«data ") : end].strip()
    # Drop the 4-char type code (PNGf) before the hex body.
    hex_body = payload[4:] if len(payload) > 4 else ""
    if not hex_body:
        return None
    try:
        return bytes.fromhex(hex_body)
    except ValueError:
        return None


def _macos_file_url_path() -> str:
    out = _run(["osascript", "-e", "POSIX path of (the clipboard as «class furl»)"])
    if out is None:
        return ""
    return out.decode("utf-8", errors="replace").strip()


# ── Linux ────────────────────────────────────────────────────────────────────


def _read_linux() -> ClipboardContent:
    if os.environ.get("WAYLAND_DISPLAY"):
        content = _read_wayland()
        if content.kind != "empty":
            return content
    return _read_x11()


def _read_wayland() -> ClipboardContent:
    types_out = _run(["wl-paste", "--list-types"])
    if types_out is None:
        return _EMPTY
    types = types_out.decode("utf-8", errors="replace").split()
    if "image/png" in types:
        data = _run(["wl-paste", "--type", "image/png"])
        if data:
            return ClipboardContent(kind="image", data=data, mime_type="image/png")
    if "text/uri-list" in types:
        uris = _run(["wl-paste", "--type", "text/uri-list"])
        path = _first_file_uri_path(uris)
        if path:
            return ClipboardContent(kind="file", path=path)
    text = _run(["wl-paste", "--no-newline", "--type", "text/plain"])
    if text:
        decoded = text.decode("utf-8", errors="replace")
        if decoded:
            return ClipboardContent(kind="text", text=decoded)
    return _EMPTY


def _read_x11() -> ClipboardContent:
    targets_out = _run(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"])
    if targets_out is None:
        return _EMPTY
    targets = targets_out.decode("utf-8", errors="replace").split()
    if "image/png" in targets:
        data = _run(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"])
        if data:
            return ClipboardContent(kind="image", data=data, mime_type="image/png")
    if "text/uri-list" in targets:
        uris = _run(["xclip", "-selection", "clipboard", "-t", "text/uri-list", "-o"])
        path = _first_file_uri_path(uris)
        if path:
            return ClipboardContent(kind="file", path=path)
    text = _run(["xclip", "-selection", "clipboard", "-o"])
    if text:
        decoded = text.decode("utf-8", errors="replace")
        if decoded:
            return ClipboardContent(kind="text", text=decoded)
    return _EMPTY


def _first_file_uri_path(uris: bytes | None) -> str:
    if not uris:
        return ""
    for line in uris.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("file://"):
            parsed = urlparse(line)
            return unquote(parsed.path)
        return line
    return ""


# ── Windows ──────────────────────────────────────────────────────────────────

# One roundtrip: save a bitmap to the given temp path (prints IMAGE), else print
# the first dropped file (FILE:<path>), else print text (TEXT:<text>).
# Windows PowerShell redirects stdout in the system OEM codepage (e.g. cp936 on
# Chinese Windows) by default — force UTF-8 so non-ASCII paths/text survive the
# UTF-8 decode on the Python side. Best-effort: consoleless hosts may reject the
# setter, and a garbled fallback beats a crashed read.
_WINDOWS_SCRIPT = """
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms | Out-Null
$img = [System.Windows.Forms.Clipboard]::GetImage()
if ($img -ne $null) {
    $img.Save($env:AUSTERE_CLIP_OUT, [System.Drawing.Imaging.ImageFormat]::Png)
    Write-Output 'IMAGE'
    exit 0
}
$files = [System.Windows.Forms.Clipboard]::GetFileDropList()
if ($files -ne $null -and $files.Count -gt 0) {
    Write-Output ('FILE:' + $files[0])
    exit 0
}
$text = [System.Windows.Forms.Clipboard]::GetText()
if ($text) {
    Write-Output ('TEXT:' + $text)
    exit 0
}
Write-Output 'EMPTY'
"""


def _read_windows() -> ClipboardContent:
    # The temp PNG is internal to this call: written by PowerShell, read and
    # deleted before returning — it never enters the attachment lifecycle.
    fd, temp_path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        try:
            completed = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", _WINDOWS_SCRIPT],
                capture_output=True,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
                env={**os.environ, "AUSTERE_CLIP_OUT": temp_path},
            )
        except Exception:
            return _EMPTY
        if completed.returncode != 0:
            return _EMPTY
        out = completed.stdout.decode("utf-8", errors="replace").strip()
        if out == "IMAGE":
            try:
                data = Path(temp_path).read_bytes()
            except OSError:
                return _EMPTY
            if data:
                return ClipboardContent(kind="image", data=data, mime_type="image/png")
            return _EMPTY
        if out.startswith("FILE:"):
            path = out[len("FILE:") :].strip()
            if path:
                return ClipboardContent(kind="file", path=path)
        if out.startswith("TEXT:"):
            text = out[len("TEXT:") :]
            if text:
                return ClipboardContent(kind="text", text=text)
        return _EMPTY
    finally:
        _unlink_quietly(temp_path)


def _unlink_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
